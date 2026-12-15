"""DU-1B.2 readiness CLI — verify priority batches; no retirement.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT
from research.storage.analytical.measure import free_bytes, tree_bytes
from research.storage.analytical_auth import PILOT_TOKEN, AnalyticalAuthError
from research.storage.config import load_config
from research.storage.du1b1.census import run_census
from research.storage.du1b1.digest_catalog import load_cas_manifest_into_db
from research.storage.du1b1.roots import (
    MAX_COMBINED_BYTES,
    build_roots as build_du1b1_roots,
    ensure_dirs as ensure_du1b1_dirs,
)
from research.storage.du1b2.accounting import build_accounting
from research.storage.du1b2.decision import build_decision_matrix
from research.storage.du1b2.manifests import write_priority_manifests
from research.storage.du1b2.procedure import design_first_retirement_procedure
from research.storage.du1b2.refs import analyze_evidence_consumers, simulate_resolution_class
from research.storage.du1b2.select import select_priority_cohort
from research.storage.du1b2.verify import attach_source_eligibility, verify_unique_digests
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.retirement import assess_independent_backup
from research.storage.volume import volume_identity

DU1B1_ROOT = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b1_eligibility\20261215T173544Z")
WAREHOUSE = Path(r"D:\kalshi-edge-lab-data\warehouse")
NAMESPACE = "du1b2_readiness"
C_PREFERRED = 100 * 1024**3
MAX_EXTRA = 1 * 1024**3


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_du1b2(
    *,
    authorize_token: str,
    resume_census_s: float = 0.0,
    target_min_gib: float = 20.0,
    target_max_gib: float = 25.0,
    seed_max_gib: float = 1.0,
) -> dict:
    before_c = free_bytes("C")
    before_d = free_bytes("D")
    need = None if before_c is None else max(0, C_PREFERRED - before_c)

    report: dict = {
        "schema": "kel_du1b2_readiness_report_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "before_free": {"c_free_bytes": before_c, "d_free_bytes": before_d},
        "bytes_needed_for_100gib_free": need,
        "overall": "BLOCKED",
        "source_mutation_confirmation": (
            "No pre-existing source was deleted, moved, renamed, rewritten, compacted, or retired."
        ),
        "deletion_authorized": False,
    }

    if authorize_token != PILOT_TOKEN:
        report["error"] = "analytical_token_rejected"
        return report

    cfg = load_config()
    try:
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b2")
        report["collector_guard"] = {"ok": False}
    except BulkExecutionBlocked as e:
        report["collector_guard"] = {"ok": True, "reason": e.reason}

    ident = volume_identity(Path("D:/"))
    if int(ident.get("volume_serial") or 0) != 2755209020:
        report["error"] = "volume_serial_mismatch"
        report["volume"] = ident
        return report
    report["volume"] = ident

    census_db = DU1B1_ROOT / "indexes" / "raw_body_census.sqlite"
    digest_db = DU1B1_ROOT / "indexes" / "surviving_digests.sqlite"
    if not census_db.is_file():
        report["error"] = "du1b1_census_missing"
        return report

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = WAREHOUSE / NAMESPACE / run_id
    reports = root / "reports"
    manifests = root / "manifests"
    scratch = root / "scratch"
    indexes = root / "indexes"
    for p in (reports, manifests, scratch, indexes):
        p.mkdir(parents=True, exist_ok=True)
    report["roots"] = {
        "du1b1_census_db": str(census_db),
        "du1b2_root": str(root),
    }

    # Ensure digest catalog available (reuse)
    dig_load = load_cas_manifest_into_db(digest_db)
    report["digest_catalog"] = {
        "ok": dig_load.get("ok"),
        "unique_digests": dig_load.get("unique_digests"),
        "skipped": dig_load.get("skipped"),
    }

    # Select priority cohort
    selection = select_priority_cohort(
        census_db,
        target_min_bytes=int(target_min_gib * 1024**3),
        target_max_bytes=int(target_max_gib * 1024**3),
        seed_max_bytes=int(seed_max_gib * 1024**3),
    )
    _write(reports / "selection.json", selection.to_dict())
    report["selection"] = selection.to_dict()

    if selection.body_count == 0:
        report["overall"] = "BLOCKED"
        report["error"] = "empty_selection"
        return report

    # Verify unique digests
    digest_verify = verify_unique_digests(
        selection.digests,
        progress_db=indexes / "digest_verify.sqlite",
    )
    # Don't embed every digest result in summary — write full file
    _write(reports / "digest_verify.json", digest_verify)
    report["digest_verify_summary"] = {
        k: digest_verify[k]
        for k in (
            "unique_digests_attempted",
            "ok",
            "fail",
            "unique_cas_stored_allocated_bytes",
            "unique_cas_stored_logical_bytes",
            "elapsed_s",
        )
    }

    eligibility = attach_source_eligibility(
        selection, digest_verify, recompute_source_sample=50
    )
    # Strip bulky sources from summary copy
    elig_summary = {k: v for k, v in eligibility.items() if k != "sources"}
    _write(reports / "source_eligibility.json", eligibility)
    _write(reports / "source_eligibility_summary.json", elig_summary)
    report["eligibility_summary"] = elig_summary

    # Reference compatibility
    refs = analyze_evidence_consumers()
    # Sample a few seed digests for CAS-without-body simulation
    sims = []
    for row in selection.seed_rows[:15]:
        from pathlib import Path as P

        meta = P(str(row["source_path"])[: -len(".body")] + ".meta.json")
        sims.append(
            simulate_resolution_class(
                digest=str(row["recorded_sha256"]),
                meta_path=meta if meta.exists() else None,
            )
        )
    refs["seed_simulations"] = {
        "n": len(sims),
        "cas_ok": sum(1 for s in sims if s["cas_resolves_without_body"]),
        "meta_present": sum(1 for s in sims if s["meta_present"]),
        "samples": sims,
    }
    _write(reports / "reference_compatibility.json", refs)
    report["reference_compatibility"] = {
        "reference_blocked": refs.get("reference_blocked"),
        "fetcher_cached_uses_cas_fallback": refs.get("fetcher_cached_uses_cas_fallback"),
        "seed_simulations": refs["seed_simulations"],
        "limitations": refs.get("limitations"),
    }

    backup = assess_independent_backup()
    report["independent_backup"] = backup

    accounting = build_accounting(
        source_allocated_c=selection.allocated_bytes,
        source_logical=selection.logical_bytes,
        unique_digests=len(selection.digests),
        unique_cas_stored_allocated_d=int(
            digest_verify.get("unique_cas_stored_allocated_bytes") or 0
        ),
        unique_cas_stored_logical_d=int(
            digest_verify.get("unique_cas_stored_logical_bytes") or 0
        ),
        body_count=selection.body_count,
        independent_backup_extra_bytes=int(
            digest_verify.get("unique_cas_stored_allocated_bytes") or 0
        ),
        technically_verified_allocated_c=int(
            eligibility.get("technically_verified_allocated_bytes") or 0
        ),
    )
    _write(reports / "accounting.json", accounting)
    report["accounting"] = accounting

    # Manifests
    seed_paths = {r["source_path"] for r in selection.seed_rows}
    man = write_priority_manifests(manifests, eligibility, seed_paths=seed_paths)
    _write(reports / "manifests_index.json", man)
    report["manifests"] = {
        "seed": {
            k: man["seed"][k]
            for k in (
                "batch_id",
                "file_count",
                "total_potential_allocated_recovery_bytes",
                "retirement_eligibility_status",
                "eligible_under_current_policy",
                "manifest_file_sha256",
                "manifest_jsonl_path",
            )
            if k in man["seed"]
        },
        "priority_target": {
            k: man["priority_target"][k]
            for k in (
                "batch_id",
                "file_count",
                "total_potential_allocated_recovery_bytes",
                "retirement_eligibility_status",
                "eligible_under_current_policy",
                "manifest_file_sha256",
                "manifest_jsonl_path",
            )
            if k in man["priority_target"]
        },
    }

    procedure = design_first_retirement_procedure(seed_manifest_meta=man["seed"])
    _write(reports / "first_retirement_procedure.json", procedure)
    report["first_retirement_procedure"] = {
        "status": procedure["status"],
        "target_batch_id": procedure["target_batch_id"],
        "required_manifest_checksum": procedure["required_manifest_checksum"],
        "executed": False,
    }

    decision = build_decision_matrix(
        verified_c_allocated=int(eligibility.get("technically_verified_allocated_bytes") or 0),
        unique_cas_allocated=int(digest_verify.get("unique_cas_stored_allocated_bytes") or 0),
        need_bytes_for_100gib=need,
    )
    _write(reports / "decision_matrix.json", decision)
    report["decision_matrix_recommendation"] = decision.get("recommendation_for_operator_review_only")

    # Optional census resume (secondary)
    census_resume = None
    if resume_census_s and resume_census_s > 0:
        du1b1 = build_du1b1_roots(run_id="20261215T173544Z")
        # Point to existing root
        from research.storage.du1b1.roots import Du1b1Roots

        du1b1 = Du1b1Roots(
            run_id="20261215T173544Z",
            root=DU1B1_ROOT,
            indexes=DU1B1_ROOT / "indexes",
            scratch=scratch / "census_scratch",
            reports=reports,
            batches=DU1B1_ROOT / "batches",
            census_db=census_db,
            digest_db=digest_db,
        )
        (scratch / "census_scratch").mkdir(parents=True, exist_ok=True)
        census_resume = run_census(
            du1b1,
            time_budget_s=float(resume_census_s),
            recompute_every_n=80,
            recompute_max_per_run=2,
            verify_reconstruction_max_per_run=1,
        )
        _write(reports / "census_resume.json", census_resume)
    report["census_resume"] = None if census_resume is None else {
        "completeness": census_resume.get("aggregate", {}).get("completeness"),
        "body_rows": census_resume.get("aggregate", {}).get("body_rows"),
        "allocated_bytes": census_resume.get("aggregate", {}).get("allocated_bytes"),
        "stopped_reason": census_resume.get("stopped_reason"),
    }

    after_c = free_bytes("C")
    after_d = free_bytes("D")
    report["after_free"] = {"c_free_bytes": after_c, "d_free_bytes": after_d}
    report["storage_footprint"] = {
        "du1b2_root_bytes": tree_bytes(root),
        "du1b1_indexes_not_duplicated": True,
        "ceiling_bytes": MAX_EXTRA,
    }

    verified = int(eligibility.get("technically_verified_allocated_bytes") or 0)
    if verified >= int(0.9 * selection.allocated_bytes) and digest_verify.get("fail", 1) == 0:
        report["overall"] = "PASS"
    elif verified > 0:
        report["overall"] = "PARTIAL"
    else:
        report["overall"] = "BLOCKED"

    # Pathway note
    report["path_to_100gib"] = {
        "need_bytes": need if after_c is None else max(0, C_PREFERRED - int(after_c)),
        "technically_verified_bytes": verified,
        "covers_need_technically": (
            False if need is None else verified >= (need if after_c is None else max(0, C_PREFERRED - int(after_c)))
        ),
        "eligible_under_current_policy_bytes": 0,
        "status": STATUS_NOTE(),
    }

    report["finished_at"] = _iso()
    _write(reports / "readiness_summary.json", report)
    return report


def STATUS_NOTE() -> str:
    return (
        "TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION — "
        "not eligible under current policy while BACKUP_BLOCKED"
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DU-1B.2 retirement readiness")
    p.add_argument("--authorize-analytical-pilot", required=True)
    p.add_argument("--resume-census-s", type=float, default=600.0)
    p.add_argument("--target-min-gib", type=float, default=20.0)
    p.add_argument("--target-max-gib", type=float, default=25.0)
    p.add_argument("--seed-max-gib", type=float, default=1.0)
    args = p.parse_args(argv)
    report = run_du1b2(
        authorize_token=args.authorize_analytical_pilot,
        resume_census_s=args.resume_census_s,
        target_min_gib=args.target_min_gib,
        target_max_gib=args.target_max_gib,
        seed_max_gib=args.seed_max_gib,
    )
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0 if report.get("overall") in ("PASS", "PARTIAL") else 1


if __name__ == "__main__":
    raise SystemExit(main())
