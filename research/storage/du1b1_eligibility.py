"""DU-1B.1 eligibility assessment CLI.

RESEARCH_ONLY / NO_BET. No deletion, relocation, or source modification.
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT
from research.storage.analytical.measure import free_bytes, tree_bytes
from research.storage.analytical_auth import PILOT_TOKEN
from research.storage.config import load_config
from research.storage.du1b1.batches import build_batches
from research.storage.du1b1.census import run_census
from research.storage.du1b1.classify import classify_bodies
from research.storage.du1b1.digest_catalog import load_cas_manifest_into_db
from research.storage.du1b1.roots import (
    ARCHIVE_CAS_MANIFEST,
    MAX_COMBINED_BYTES,
    MAX_INDEX_BYTES,
    MAX_SCRATCH_BYTES,
    build_roots,
    ensure_dirs,
    open_analytical_session,
    verify_d_volume,
)
from research.storage.du1b1.verify_pass import run_verification_pass
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.retirement import assess_independent_backup


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_du1b1(
    *,
    authorize_token: str,
    time_budget_s: float = 1800.0,
    max_runs: int | None = None,
    max_verifications: int = 400,
    resume_root: Path | None = None,
) -> dict:
    before_c = free_bytes("C")
    before_d = free_bytes("D")
    report: dict = {
        "schema": "kel_du1b1_eligibility_report_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "before_free": {"c_free_bytes": before_c, "d_free_bytes": before_d},
        "overall": "BLOCKED",
        "source_mutation_confirmation": (
            "No source files were deleted, moved, renamed, rewritten, or otherwise retired."
        ),
        "deletion_authorized": False,
    }

    cfg = load_config()
    try:
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b1_precheck")
        report["collector_guard"] = {"ok": False, "detail": "unexpected allow"}
    except BulkExecutionBlocked as e:
        report["collector_guard"] = {"ok": True, "reason": e.reason}

    report["policy_flags"] = {
        "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
        "bulk_writes_authorized": cfg.bulk_writes_authorized,
        "analytical_writes_authorized": cfg.analytical_writes_authorized,
        "authorized_to_delete_bodies_now": False,
    }
    report["independent_backup"] = assess_independent_backup()
    report["reuse_assessment"] = {
        "cas_manifest": str(ARCHIVE_CAS_MANIFEST),
        "cas_manifest_exists": ARCHIVE_CAS_MANIFEST.is_file(),
        "historical_inventory": str(
            Path(r"D:\kalshi-archive\manifests\historical_evidence_inventory_v1.jsonl")
        ),
        "prospective_verify_846": str(
            REPO_ROOT / "data/logs/storage/p13_activation/prospective_archive_verify_full.json"
        ),
        "source_retirement_proposal": str(
            REPO_ROOT / "data/logs/storage/source_retirement_proposal.json"
        ),
        "note": (
            "Reuse CAS JSONL as digest catalog; O(1) blob_paths for presence; "
            "846-run verify is historical certification not live readability proof for every object"
        ),
    }

    if resume_root:
        # Resume into existing namespace
        roots = build_roots(run_id=Path(resume_root).name)
        # If path differs, use provided
        if Path(resume_root).exists():
            from research.storage.du1b1.roots import Du1b1Roots

            roots = Du1b1Roots(
                run_id=Path(resume_root).name,
                root=Path(resume_root),
                indexes=Path(resume_root) / "indexes",
                scratch=Path(resume_root) / "scratch",
                reports=Path(resume_root) / "reports",
                batches=Path(resume_root) / "batches",
                census_db=Path(resume_root) / "indexes" / "raw_body_census.sqlite",
                digest_db=Path(resume_root) / "indexes" / "surviving_digests.sqlite",
            )
    else:
        roots = build_roots()

    try:
        with open_analytical_session(authorize_token=authorize_token, roots=roots) as session:
            report["volume"] = session.volume_identity
            report["roots"] = roots.to_dict()

            # 1) Load digest catalog
            digest_load = load_cas_manifest_into_db(roots.digest_db)
            _write(roots.reports / "digest_catalog_load.json", digest_load)
            report["digest_catalog"] = digest_load
            if not digest_load.get("ok"):
                report["overall"] = "BLOCKED"
                report["error"] = "digest_catalog_failed"
                return report

            idx_bytes = tree_bytes(roots.indexes)
            if idx_bytes > MAX_INDEX_BYTES:
                report["overall"] = "PARTIAL"
                report["error"] = "index_budget_exceeded"
                report["index_bytes"] = idx_bytes
                return report

            # 2) Census
            census = run_census(
                roots,
                time_budget_s=time_budget_s,
                max_runs=max_runs,
                recompute_every_n=40,
                recompute_max_per_run=4,
                verify_reconstruction_max_per_run=2,
            )
            _write(roots.reports / "census.json", census)
            report["census"] = {
                "completeness": census["aggregate"]["completeness"],
                "aggregate": census["aggregate"],
                "stopped_reason": census.get("stopped_reason"),
                "runs_processed_session": len(census.get("processed_this_session") or []),
            }

            # 3) Extra verification pass
            vpass = run_verification_pass(roots, max_verifications=max_verifications)
            _write(roots.reports / "verify_pass.json", vpass)
            report["verify_pass"] = vpass

            # 4) Classify
            classification = classify_bodies(roots)
            _write(roots.reports / "classification.json", classification)
            report["classification"] = {
                "flag_counts": classification["flag_counts"],
                "flag_allocated_bytes": classification["flag_allocated_bytes"],
                "technical_blocker_counts": classification["technical_blocker_counts"],
                "policy_blocker_counts": classification["policy_blocker_counts"],
                "retirement_simulation": {
                    k: classification["retirement_simulation"][k]
                    for k in (
                        "sample_size",
                        "can_resolve_without_source",
                        "all_sampled_ok",
                        "method",
                    )
                },
            }

            # 5) Batches + pathway
            after_c = free_bytes("C")
            batches = build_batches(roots, c_free_bytes=after_c)
            _write(roots.reports / "retirement_batches.json", batches)
            # Don't embed every batch path listing in summary — rollup + pathway
            report["queue_rollup"] = batches["queue_rollup"]
            report["pathway_to_100gib_free_c"] = batches["pathway_to_100gib_free_c"]
            report["batch_count"] = len(batches["batches"])
            report["batches_dir"] = str(roots.batches)

            after_d = free_bytes("D")
            report["after_free"] = {"c_free_bytes": after_c, "d_free_bytes": after_d}
            report["storage_footprint"] = {
                "indexes_bytes": tree_bytes(roots.indexes),
                "scratch_bytes": tree_bytes(roots.scratch),
                "reports_bytes": tree_bytes(roots.reports),
                "batches_bytes": tree_bytes(roots.batches),
                "total_milestone_bytes": tree_bytes(roots.root),
                "ceilings": {
                    "max_index_bytes": MAX_INDEX_BYTES,
                    "max_scratch_bytes": MAX_SCRATCH_BYTES,
                    "max_combined_bytes": MAX_COMBINED_BYTES,
                },
            }

            # Overall
            agg = census["aggregate"]
            if agg["completeness"] == "complete" and agg["body_rows"] > 0:
                report["overall"] = "PASS"
            elif agg["body_rows"] > 0:
                report["overall"] = "PARTIAL"
            else:
                report["overall"] = "BLOCKED"

            report["finished_at"] = _iso()
            _write(roots.reports / "eligibility_summary.json", report)
            # Slim public copy of batch pathway
            _write(
                roots.reports / "pathway.json",
                batches["pathway_to_100gib_free_c"],
            )
            return report
    except Exception as e:
        report["overall"] = "BLOCKED"
        report["error"] = str(e)
        report["finished_at"] = _iso()
        return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DU-1B.1 raw evidence eligibility")
    p.add_argument("--authorize-analytical-pilot", required=True)
    p.add_argument("--time-budget-s", type=float, default=1800.0)
    p.add_argument("--max-runs", type=int, default=None)
    p.add_argument("--max-verifications", type=int, default=400)
    p.add_argument("--resume", type=Path, default=None)
    args = p.parse_args(argv)
    report = run_du1b1(
        authorize_token=args.authorize_analytical_pilot,
        time_budget_s=args.time_budget_s,
        max_runs=args.max_runs,
        max_verifications=args.max_verifications,
        resume_root=args.resume,
    )
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report.get("overall") in ("PASS", "PARTIAL") else 1


if __name__ == "__main__":
    raise SystemExit(main())
