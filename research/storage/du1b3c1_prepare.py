"""DU-1B.3C.1 CLI — prepare sealed unreferenced retirement manifests (non-destructive).

Optionally executes the existing non-destructive DU-1B.3C preflight against the
newly sealed ``du1b3c1_unreferenced_seed`` manifest. Never deletes or authorizes
deletion of any production source file.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from research.storage.du1b3 import (
    DU1B2_ARTIFACT_ROOT,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
)
from research.storage.du1b3.retire import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_PACKAGE_ROOT,
    RETIRE_AUTH_TOKEN,
    execute_seed_retirement,
)
from research.storage.du1b3.unreferenced import (
    DEFAULT_READINESS_ROOT,
    UNREF_PRIORITY_BATCH_ID,
    UNREF_PRIORITY_REMAINING_BATCH_ID,
    UNREF_SEED_BATCH_ID,
    RETAINED_BATCH_ID,
    prepare_unreferenced_readiness,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="DU-1B.3C.1 unreferenced evidence retirement readiness (non-destructive)"
    )
    parser.add_argument("--artifact-root", default=DU1B2_ARTIFACT_ROOT)
    parser.add_argument("--package-root", default=str(DEFAULT_PACKAGE_ROOT))
    parser.add_argument("--archive-dir", default=str(DEFAULT_ARCHIVE_DIR))
    parser.add_argument("--output-dir", default=None, help=f"Default under {DEFAULT_READINESS_ROOT}")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--priority-sample-size", type=int, default=100)
    parser.add_argument("--skip-tar-checksums", action="store_true")
    parser.add_argument("--run-seed-preflight", action="store_true")
    args = parser.parse_args(argv)

    report = prepare_unreferenced_readiness(
        output_dir=Path(args.output_dir) if args.output_dir else None,
        artifact_root=Path(args.artifact_root),
        package_root=Path(args.package_root),
        archive_dir=Path(args.archive_dir),
        verify_tar_checksums=not args.skip_tar_checksums,
        priority_live_sample_size=args.priority_sample_size,
        run_id=args.run_id,
        on_progress=lambda m: print(f"[du1b3c1] {m}", flush=True),
    )

    preflight_summary = None
    if args.run_seed_preflight:
        seed_meta = report["derived_manifests"][UNREF_SEED_BATCH_ID]
        pf_dir = Path(report["output_dir"]) / "seed_preflight"
        print("[du1b3c1] running full non-destructive preflight on du1b3c1_unreferenced_seed", flush=True)
        pf = execute_seed_retirement(
            authorize_token=RETIRE_AUTH_TOKEN,
            confirm=None,
            execute=False,
            batch_id=UNREF_SEED_BATCH_ID,
            expected_batch_id=UNREF_SEED_BATCH_ID,
            manifest_sha256=seed_meta["manifest_file_sha256"],
            expected_manifest_sha256=seed_meta["manifest_file_sha256"],
            package_seed_manifest_sha256=EXPECTED_SEED_MANIFEST_SHA256,
            package_priority_manifest_sha256=EXPECTED_PRIORITY_MANIFEST_SHA256,
            manifest_path=Path(seed_meta["manifest_jsonl_path"]),
            expected_count=int(seed_meta["included_source_count"]),
            artifact_root=Path(args.artifact_root),
            package_root=Path(args.package_root),
            archive_dir=Path(args.archive_dir),
            output_dir=pf_dir,
            run_recovery_demo=True,
            on_progress=lambda ev: print(json.dumps(ev, default=str), flush=True),
        )
        preflight_summary = {
            k: pf.get(k)
            for k in (
                "overall",
                "preflight_decision",
                "classification",
                "blockers",
                "manifest_id",
                "manifest_sha256",
                "authorized_count",
                "retired_count",
                "unattempted_count",
                "output_dir",
                "preflight_report_path",
            )
        }

    out = {
        "output_dir": report["output_dir"],
        "readiness_report_path": report["readiness_report_path"],
        "production_files_deleted": 0,
        "deletion_authorized": False,
        "c_free_bytes": report["c_free_bytes"],
        "d_free_bytes": report["d_free_bytes"],
        "c_storage_band": report["c_storage_band"]["band"],
        "manifests": {
            bid: {
                "path": report["derived_manifests"][bid]["manifest_jsonl_path"],
                "sha256": report["derived_manifests"][bid]["manifest_file_sha256"],
                "count": report["derived_manifests"][bid]["included_source_count"],
                "allocated_bytes": report["derived_manifests"][bid]["included_allocated_bytes"],
                "excluded_count": report["derived_manifests"][bid]["excluded_source_count"],
                "excluded_allocated_bytes": report["derived_manifests"][bid]["excluded_allocated_bytes"],
            }
            for bid in (
                UNREF_SEED_BATCH_ID,
                UNREF_PRIORITY_BATCH_ID,
                UNREF_PRIORITY_REMAINING_BATCH_ID,
                RETAINED_BATCH_ID,
            )
        },
        "protected_reference_index": report["protected_reference_index"],
        "overlap_accounting": report["overlap_accounting"],
        "priority_remaining_live_sample": {
            k: report["priority_remaining_live_sample"][k]
            for k in ("checked", "source_ok", "cas_ok", "ok")
        },
        "resource_limits": report["resource_limits"],
        "seed_preflight": preflight_summary,
    }
    print(json.dumps(out, indent=2, default=str), flush=True)
    if preflight_summary is not None and preflight_summary.get("overall") != "PREFLIGHT_PASS_NO_EXECUTE":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
