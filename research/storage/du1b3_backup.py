"""DU-1B.3 CLI — bounded independent recovery package on C:.

Does not retire sources. Does not enable collectors.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from research.storage.du1b3 import (
    AUTH_TOKEN,
    DEFAULT_RECOVERY_ROOT,
    DU1B2_ARTIFACT_ROOT,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
)
from research.storage.du1b3.auth import Du1b3AuthError, authorize_bounded_recovery
from research.storage.du1b3.package import (
    Du1b3PackageError,
    create_bounded_recovery_package,
    free_bytes,
    preflight_package,
    tree_allocated_bytes,
)
from research.storage.du1b3.physical import (
    PhysicalIndependenceError,
    assess_physical_independence,
)
from research.storage.du1b3.readiness import (
    assess_priority_cohort_readiness,
    assess_seed_readiness,
)
from research.storage.du1b3.verify import (
    IndependentVerifyError,
    demonstrate_sample_restoration,
    mark_recovery_validation_complete,
    verify_logical_from_backup_only,
)
from research.storage.config import load_config
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.portable_backup import create_backup as historical_create_backup


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def run_du1b3(
    *,
    authorize_token: str,
    recovery_root: Path = Path(DEFAULT_RECOVERY_ROOT),
    artifact_root: Path = Path(DU1B2_ARTIFACT_ROOT),
    skip_create: bool = False,
    package_root: Path | None = None,
) -> dict:
    before_c = free_bytes("C:/")
    before_d = free_bytes("D:/")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report: dict = {
        "schema": "kel_du1b3_independent_backup_report_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "before_free": {"c_free_bytes": before_c, "d_free_bytes": before_d},
        "overall": "BLOCKED",
        "deletion_authorized": False,
        "retirement_authorization": False,
        "source_mutation_confirmation": (
            "No source body was deleted, moved, renamed, rewritten, or compacted. "
            "No CAS or archive object was modified. No collector was restarted. "
            "No retirement authorization was enabled. No source retirement was executed."
        ),
    }

    # Collector must remain blocked
    try:
        require_bulk_execution_authorized(purpose="du1b3_backup")
        report["collector_guard"] = {"ok": False, "reason": "unexpectedly_authorized"}
        report["overall"] = "BLOCKED"
        return report
    except BulkExecutionBlocked as exc:
        report["collector_guard"] = {"ok": True, "reason": exc.reason}

    cfg = load_config()
    report["config_flags"] = {
        "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
        "bulk_writes_authorized": cfg.bulk_writes_authorized,
        "analytical_writes_authorized": cfg.analytical_writes_authorized,
        "test_bulk_writes_authorized": cfg.test_bulk_writes_authorized,
    }

    physical = assess_physical_independence()
    report["physical_independence"] = physical.to_dict()
    if not physical.ok:
        report["overall"] = "BLOCKED"
        report["block_reason"] = physical.reason
        return report

    try:
        if package_root is not None:
            pkg = Path(package_root)
            auth = authorize_bounded_recovery(
                token=authorize_token,
                recovery_root=pkg.parent,
                package_run_id=pkg.name,
                cohort_manifest_sha256=EXPECTED_PRIORITY_MANIFEST_SHA256,
                seed_manifest_sha256=EXPECTED_SEED_MANIFEST_SHA256,
                physical=physical,
                cfg=cfg,
            )
        else:
            auth = authorize_bounded_recovery(
                token=authorize_token,
                recovery_root=recovery_root,
                package_run_id=run_id,
                cohort_manifest_sha256=EXPECTED_PRIORITY_MANIFEST_SHA256,
                seed_manifest_sha256=EXPECTED_SEED_MANIFEST_SHA256,
                physical=physical,
                cfg=cfg,
            )
    except (Du1b3AuthError, PhysicalIndependenceError) as exc:
        report["overall"] = "BLOCKED"
        report["block_reason"] = str(exc)
        return report

    report["authorization"] = auth.to_dict()
    dest = auth.package_root
    warehouse_reports = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b3_backup") / auth.package_root.name
    warehouse_reports.mkdir(parents=True, exist_ok=True)
    scratch = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b3_backup") / auth.package_root.name / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)

    try:
        pre = preflight_package(artifact_root=artifact_root, auth=auth)
        report["preflight"] = pre
        _write(warehouse_reports / "preflight.json", pre)
        if not pre["ok"]:
            report["overall"] = "BLOCKED"
            report["block_reason"] = "preflight: " + "; ".join(pre["problems"])
            return report

        if not skip_create:
            # Prove historical backup still refuses C: staging
            try:
                historical_create_backup(
                    dest=Path(r"C:\KalshiRecovery\_should_refuse_historical"),
                    archive_dir=Path(r"D:\kalshi-archive"),
                )
                report["historical_c_safeguard"] = {"ok": False, "reason": "did_not_refuse"}
            except Exception as exc:  # noqa: BLE001
                report["historical_c_safeguard"] = {
                    "ok": "refusing to stage backup packages on C:" in str(exc),
                    "reason": str(exc)[:300],
                }

            print(json.dumps({"event": "du1b3_create_start", "dest": str(dest)}), flush=True)
            manifest = create_bounded_recovery_package(auth=auth, artifact_root=artifact_root)
            report["package_manifest"] = {
                k: manifest.get(k)
                for k in (
                    "schema",
                    "dest",
                    "unique_digests",
                    "source_bodies",
                    "final_allocated_bytes",
                    "peak_c_allocated_bytes",
                    "manifest_sha256",
                    "package_sha256",
                    "complete",
                    "recovery_validation_completed",
                )
            }
            _write(warehouse_reports / "package_manifest_summary.json", report["package_manifest"])
        else:
            manifest = json.loads((dest / "backup_manifest_v1.json").read_text(encoding="utf-8"))
            report["package_manifest"] = manifest

        print(json.dumps({"event": "du1b3_verify_start", "dest": str(dest)}), flush=True)

        def _prog(p: dict) -> None:
            print(json.dumps({"event": "du1b3_verify_progress", **p}), flush=True)

        verify_report = verify_logical_from_backup_only(dest, on_progress=_prog)
        report["independent_verify"] = verify_report
        _write(warehouse_reports / "independent_verify.json", verify_report)

        sample = demonstrate_sample_restoration(dest, scratch_dir=scratch)
        report["sample_restoration"] = sample
        _write(warehouse_reports / "sample_restoration.json", sample)

        if verify_report.get("ok") and sample.get("ok"):
            completed = mark_recovery_validation_complete(dest, verify_report)
            report["package_manifest"]["complete"] = completed.get("complete")
            report["package_manifest"]["recovery_validation_completed"] = completed.get(
                "recovery_validation_completed"
            )
            report["package_manifest"]["manifest_sha256"] = completed.get("manifest_sha256")

        seed = assess_seed_readiness(
            package_root=dest,
            artifact_root=artifact_root,
            verify_report=verify_report,
            physical_status=physical.status,
        )
        priority = assess_priority_cohort_readiness(
            package_root=dest,
            artifact_root=artifact_root,
            verify_report=verify_report,
            physical_status=physical.status,
            backup_allocated_bytes=int(
                tree_allocated_bytes(dest)
                if dest.exists()
                else (manifest.get("final_allocated_bytes") or 0)
            ),
        )
        report["seed_readiness"] = seed
        report["priority_cohort_readiness"] = priority
        _write(warehouse_reports / "seed_readiness.json", seed)
        _write(warehouse_reports / "priority_cohort_readiness.json", priority)

        after_c = free_bytes("C:/")
        after_d = free_bytes("D:/")
        final_alloc = tree_allocated_bytes(dest)
        report["after_free"] = {"c_free_bytes": after_c, "d_free_bytes": after_d}
        report["actual_backup_allocated_bytes"] = final_alloc
        report["actual_peak_c_allocated_bytes"] = manifest.get("peak_c_allocated_bytes") or final_alloc
        report["package_root"] = str(dest)
        report["warehouse_reports"] = str(warehouse_reports)

        # Storage projections (use post-backup free; do not subtract backup twice)
        seed_alloc = 537_540_715
        cohort_alloc = 24_165_365_309
        report["storage_projections"] = {
            "c_free_before_backup": before_c,
            "c_free_after_backup": after_c,
            "d_free_before": before_d,
            "d_free_after": after_d,
            "actual_final_c_backup_allocated_bytes": final_alloc,
            "gross_potential_c_recovery_seed_bytes": seed_alloc,
            "gross_potential_c_recovery_full_priority_bytes": cohort_alloc,
            "net_potential_c_recovery_after_backup_seed_bytes": seed_alloc,  # backup already on C
            "net_potential_c_recovery_after_backup_full_bytes": cohort_alloc,
            "projected_c_free_after_seed_retirement": after_c + seed_alloc,
            "projected_c_free_after_full_priority_retirement": after_c + cohort_alloc,
            "remaining_margin_above_100gib_after_full": (after_c + cohort_alloc) - 100 * 1024**3,
            "permanent_recovery_package_footprint_bytes": final_alloc,
            "combined_physical_reduction_if_full_retire_bytes": cohort_alloc,  # C: freed; backup already counted in after_c
        }

        if (
            verify_report.get("ok")
            and sample.get("ok")
            and physical.status == "VERIFIED"
            and final_alloc <= 3 * 1024**3
        ):
            report["overall"] = "PASS"
        elif dest.exists() and (dest / "backup_manifest_v1.json").is_file():
            report["overall"] = "PARTIAL"
        else:
            report["overall"] = "BLOCKED"

    except (Du1b3PackageError, IndependentVerifyError, Du1b3AuthError) as exc:
        report["overall"] = "BLOCKED"
        report["block_reason"] = str(exc)
    finally:
        # Ensure analytical/bulk remain off
        cfg_end = load_config()
        report["config_flags_after"] = {
            "production_bulk_writes_enabled": cfg_end.production_bulk_writes_enabled,
            "bulk_writes_authorized": cfg_end.bulk_writes_authorized,
            "analytical_writes_authorized": cfg_end.analytical_writes_authorized,
        }
        report["finished_at"] = _iso()
        if "after_free" not in report:
            report["after_free"] = {
                "c_free_bytes": free_bytes("C:/"),
                "d_free_bytes": free_bytes("D:/"),
            }
        out = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b3_backup")
        if "package_root" in report:
            out = Path(report.get("warehouse_reports") or out)
        out.mkdir(parents=True, exist_ok=True)
        _write(out / "du1b3_report.json", report)

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DU-1B.3 bounded independent recovery backup")
    parser.add_argument(
        "--authorize",
        required=True,
        help=f"Must be {AUTH_TOKEN}",
    )
    parser.add_argument("--recovery-root", default=DEFAULT_RECOVERY_ROOT)
    parser.add_argument("--artifact-root", default=DU1B2_ARTIFACT_ROOT)
    parser.add_argument("--package-root", default=None, help="Resume/verify existing package root")
    parser.add_argument("--skip-create", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_only:
        if not args.package_root:
            print("verify-only requires --package-root", flush=True)
            return 2
        report = verify_logical_from_backup_only(Path(args.package_root))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("ok") else 1

    report = run_du1b3(
        authorize_token=args.authorize,
        recovery_root=Path(args.recovery_root),
        artifact_root=Path(args.artifact_root),
        skip_create=args.skip_create or bool(args.package_root and args.skip_create),
        package_root=Path(args.package_root) if args.package_root else None,
    )
    print(json.dumps({k: report.get(k) for k in ("overall", "package_root", "block_reason", "before_free", "after_free", "actual_backup_allocated_bytes", "seed_readiness", "priority_cohort_readiness")}, indent=2, default=str))
    return 0 if report.get("overall") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
