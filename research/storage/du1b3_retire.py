"""DU-1B.3C CLI — controlled manifest-scoped seed evidence retirement.

Default mode is strictly non-destructive (preflight only). Deletion requires
``--execute --confirm DELETE --authorize AUTHORIZE_DU1B3_SEED_RETIREMENT`` plus
the exact sealed manifest SHA-256 and a PASS preflight.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from research.storage.du1b3 import (
    DU1B2_ARTIFACT_ROOT,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
)
from research.storage.du1b3 import retire as _retire_mod
from research.storage.du1b3.retire import (
    AUTHORIZED_EXECUTION_MANIFESTS,
    COMPLETED_EXECUTION_MANIFESTS,
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_MAX_SUB_BATCH,
    DEFAULT_PACKAGE_ROOT,
    DEFAULT_RETIREMENT_ROOT,
    RETIRE_AUTH_TOKEN,
    RETIRE_BATCH_ID,
    RETIRE_EXPECTED_COUNT,
    execute_seed_retirement,
)
from research.storage.retire_bodies import RetirementRefused


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DU-1B.3C controlled seed evidence retirement")
    parser.add_argument("--authorize", required=True, help=f"Invocation token ({RETIRE_AUTH_TOKEN})")
    parser.add_argument("--batch-id", default=RETIRE_BATCH_ID)
    parser.add_argument("--manifest-sha256", required=True, help="Exact sealed manifest SHA-256")
    parser.add_argument("--manifest-path", default=None, help="Explicit sealed derived manifest JSONL path (preflight-only unless authorized)")
    parser.add_argument("--expected-count", type=int, default=RETIRE_EXPECTED_COUNT)
    parser.add_argument("--artifact-root", default=DU1B2_ARTIFACT_ROOT)
    parser.add_argument("--package-root", default=str(DEFAULT_PACKAGE_ROOT))
    parser.add_argument("--archive-dir", default=str(DEFAULT_ARCHIVE_DIR))
    parser.add_argument("--output-dir", default=None, help=f"Default under {DEFAULT_RETIREMENT_ROOT}")
    parser.add_argument("--resume-ledger", default=None, help="Existing durable retirement ledger")
    parser.add_argument("--max-sub-batch", type=int, default=DEFAULT_MAX_SUB_BATCH)
    parser.add_argument("--execute", action="store_true", help="Perform unlink after PASS preflight")
    parser.add_argument("--confirm", default=None, help="Must be DELETE when --execute is set")
    parser.add_argument("--no-recovery-demo", action="store_true")
    args = parser.parse_args(argv)

    derived_mode = args.manifest_path is not None
    if not derived_mode and args.expected_count != RETIRE_EXPECTED_COUNT:
        print(
            json.dumps(
                {
                    "overall": "REFUSED",
                    "reason": f"expected_count_ceiling_mismatch: got={args.expected_count} required={RETIRE_EXPECTED_COUNT}",
                }
            ),
            file=sys.stderr,
            flush=True,
        )
        return 2

    if derived_mode and args.expected_count <= 0:
        print(
            json.dumps({"overall": "REFUSED", "reason": f"invalid_expected_count: {args.expected_count}"}),
            file=sys.stderr,
            flush=True,
        )
        return 2

    if args.execute:
        key = (args.batch_id, str(args.manifest_sha256).lower(), int(args.expected_count))
        if key not in AUTHORIZED_EXECUTION_MANIFESTS or key not in _retire_mod.AUTHORIZED_EXECUTION_MANIFESTS:
            print(
                json.dumps(
                    {
                        "overall": "REFUSED",
                        "reason": f"manifest_not_authorized_for_execute: batch_id={args.batch_id!r}",
                    }
                ),
                file=sys.stderr,
                flush=True,
            )
            return 2
        if int(args.max_sub_batch) < 1 or int(args.max_sub_batch) > DEFAULT_MAX_SUB_BATCH:
            print(
                json.dumps(
                    {
                        "overall": "REFUSED",
                        "reason": f"max_sub_batch_out_of_range: got={args.max_sub_batch} allowed=1..{DEFAULT_MAX_SUB_BATCH}",
                    }
                ),
                file=sys.stderr,
                flush=True,
            )
            return 2

    try:
        report = execute_seed_retirement(
            authorize_token=args.authorize,
            confirm=args.confirm,
            execute=bool(args.execute),
            batch_id=args.batch_id,
            expected_batch_id=args.batch_id if derived_mode else RETIRE_BATCH_ID,
            manifest_sha256=args.manifest_sha256,
            expected_manifest_sha256=args.manifest_sha256 if derived_mode else EXPECTED_SEED_MANIFEST_SHA256,
            package_seed_manifest_sha256=EXPECTED_SEED_MANIFEST_SHA256,
            package_priority_manifest_sha256=EXPECTED_PRIORITY_MANIFEST_SHA256 if derived_mode else None,
            manifest_path=Path(args.manifest_path) if derived_mode else None,
            expected_count=int(args.expected_count) if derived_mode else RETIRE_EXPECTED_COUNT,
            artifact_root=Path(args.artifact_root),
            package_root=Path(args.package_root),
            archive_dir=Path(args.archive_dir),
            output_dir=Path(args.output_dir) if args.output_dir else None,
            prior_ledger_path=Path(args.resume_ledger) if args.resume_ledger else None,
            max_sub_batch=args.max_sub_batch,
            run_recovery_demo=not args.no_recovery_demo,
            on_progress=lambda ev: print(json.dumps(ev, default=str), flush=True),
        )
    except RetirementRefused as exc:
        print(json.dumps({"overall": "REFUSED", "reason": str(exc)}), file=sys.stderr, flush=True)
        return 2

    summary = {
        k: report.get(k)
        for k in (
            "overall",
            "preflight_decision",
            "classification",
            "blockers",
            "manifest_id",
            "manifest_sha256",
            "authorized_count",
            "retired_count",
            "retired_this_run",
            "failed_count",
            "unattempted_count",
            "logical_bytes_retired",
            "allocated_bytes_retired",
            "before_free",
            "before_execute_free",
            "after_execute_free",
            "after_free",
            "observed_execute_c_free_change_bytes",
            "observed_c_free_change_bytes",
            "output_dir",
            "preflight_report_path",
            "ledger_path",
        )
    }
    print(json.dumps(summary, indent=2, default=str), flush=True)
    return 0 if report.get("overall") in ("PASS", "PREFLIGHT_PASS_NO_EXECUTE") else 1


if __name__ == "__main__":
    raise SystemExit(main())
