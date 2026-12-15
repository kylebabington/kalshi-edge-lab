"""CLI for storage policy, disk health, and safe cleanup.

RESEARCH_ONLY / NO_BET.

    python -m research.storage.run policy
    python -m research.storage.run health
    python -m research.storage.run admit               # sports capture free-space gate
    python -m research.storage.run cleanup              # dry-run (default)
    python -m research.storage.run cleanup --execute --confirm DELETE
    python -m research.storage.run report
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from research.sports.core import REPO_ROOT

from .admission import (
    append_skip_record,
    clear_storage_safety_pause,
    evaluate_sports_capture_admission,
    set_storage_safety_pause,
    write_admission_status,
)
from .cleanup import run_cleanup
from .config import CONFIRM_TOKEN, config_as_dict, load_config
from .growth import summarize_growth
from .health import assess_disk, class_summary, write_health_status
from .policy import CLASS_LABELS
from .roots import archive_status, load_roots


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def cmd_policy(root: Path) -> int:
    cfg = load_config(root=root)
    _print({**config_as_dict(cfg), "classes": CLASS_LABELS})
    return 0


def cmd_health(root: Path, *, write: bool, quick: bool) -> int:
    health = assess_disk(root=root, include_dir_sizes=not quick)
    if write:
        write_health_status(health, root=root)
    _print(health.to_dict())
    return 0 if health.level != "critical" else 2


def cmd_admit(root: Path, args: argparse.Namespace) -> int:
    """Sports capture admission: exit 0 allow, 20 refuse reserve, 21 pause flag, 4 critical."""
    decision = evaluate_sports_capture_admission(repo_root=root)
    write_admission_status(decision, repo_root=root)
    if args.set_pause and not decision.allowed:
        set_storage_safety_pause(
            reason=decision.reason,
            repo_root=root,
            free_gb_c=decision.free_gb_c,
        )
        decision.pause_flag_present = True
        write_admission_status(decision, repo_root=root)
    if args.clear_pause:
        clear_storage_safety_pause(repo_root=root)
        decision = evaluate_sports_capture_admission(repo_root=root)
        write_admission_status(decision, repo_root=root)
    if args.record_skip and not decision.allowed:
        append_skip_record(decision, repo_root=root, purpose=args.purpose)
    _print(decision.to_dict())
    if decision.allowed:
        return 0
    if decision.reason == "disk_critical":
        return 4
    if decision.reason == "storage_safety_pause_flag":
        return 21
    if decision.reason == "bulk_writes_not_authorized":
        return 22
    return 20


def cmd_cleanup(root: Path, args: argparse.Namespace) -> int:
    dry_run = not args.execute
    plan = run_cleanup(
        root=root,
        dry_run=dry_run,
        confirm=args.confirm,
        include_http_cache=not args.temp_only,
        include_temp=not args.cache_only,
        strict_refs=args.strict_refs,
    )
    _print(plan.to_dict())
    if plan.refused and not dry_run:
        return 1
    return 0


def cmd_roots(root: Path) -> int:
    roots = load_roots(root)
    st = archive_status(roots)
    _print({
        "schema": "kel_storage_roots_v1",
        "repo_root": str(roots.repo_root),
        "data_dir": str(roots.data_dir),
        "cache_dir": str(roots.cache_dir),
        "archive_dir": None if roots.archive_dir is None else str(roots.archive_dir),
        "legacy_read_roots": [str(p) for p in roots.legacy_read_roots],
        "bulk_data_root": None if roots.bulk_data_root is None else str(roots.bulk_data_root),
        "scratch_root": None if roots.scratch_root is None else str(roots.scratch_root),
        "temp_root": None if roots.temp_root is None else str(roots.temp_root),
        "warehouse_root": None if roots.warehouse_root is None else str(roots.warehouse_root),
        "ops_state_root": None if roots.ops_state_root is None else str(roots.ops_state_root),
        "archive": {
            "configured": st.configured,
            "available": st.available,
            "path": st.path,
            "free_bytes": st.free_bytes,
            "reason": st.reason,
        },
        "env": [
            "KALSHI_DATA_DIR",
            "KALSHI_CACHE_DIR",
            "KALSHI_ARCHIVE_DIR",
            "KALSHI_BULK_DATA_DIR",
            "KALSHI_SCRATCH_DIR",
            "KALSHI_TEMP_DIR",
            "KALSHI_WAREHOUSE_DIR",
            "KALSHI_STORAGE_MAX_CACHE_GB",
            "KALSHI_STORAGE_CACHE_RETENTION_DAYS",
        ],
    })
    return 0


def cmd_isolation_status(root: Path) -> int:
    """Bounded DU-1A isolation diagnostics (no recursive C: scans)."""
    from .guard import guard_diagnostics
    from .workspace import list_reservations

    payload = guard_diagnostics(repo_root=root)
    payload["active_reservations"] = [
        r for r in list_reservations(repo_root=root) if not r.get("released")
    ]
    _print(payload)
    return 0


def cmd_p0_tmp(root: Path, out: Path | None) -> int:
    """Re-run P0 inventory orphan-.tmp audit (never deletes)."""
    from research.storage._p0_tmp_audit import main as p0_main
    # Script writes under repo data/logs/storage; honor --root via env not needed —
    # audit module uses REPO_ROOT. Prefer importing helpers if root differs.
    if root.resolve() != REPO_ROOT.resolve():
        _print({"error": "p0-tmp currently audits the live REPO_ROOT inventory only",
                "root": str(root), "repo_root": str(REPO_ROOT)})
        return 2
    code = p0_main()
    if out:
        src = REPO_ROOT / "data" / "logs" / "storage" / "p0_inventory_tmp_candidates.json"
        if src.is_file() and out.resolve() != src.resolve():
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"copied {out}")
    return code


def cmd_report(root: Path, out: Path | None) -> int:
    """Emit a machine-readable storage report (also suitable for docs refresh)."""
    cfg = load_config(root=root)
    health = assess_disk(root=root, include_dir_sizes=False, record_sample=True)
    write_health_status(health, root=root)
    plan = run_cleanup(root=root, dry_run=True, include_http_cache=False, include_temp=True)
    report = {
        "schema": "kel_storage_report_v1",
        "research_only": True,
        "no_bet": True,
        "classes": class_summary(),
        "policy": config_as_dict(cfg),
        "health": health.to_dict(),
        "cleanup_dry_run": {
            "candidates": len(plan.candidates),
            "bytes_eligible": plan.bytes_eligible,
            "skipped_protected": plan.skipped_protected,
            "skipped_referenced": plan.skipped_referenced,
            "sample": plan.candidates[:25],
        },
        "recovery": {
            "sports_capture_evidence": "data/cache/sports/raw_capture_v2 (immutable; restore from ~/.kel/sports-state-backup-v2)",
            "sports_settlement_evidence": "data/cache/sports/raw_settlement_v1 (immutable)",
            "never_fabricate": True,
            "cleanup_default": "dry-run; destructive requires --execute --confirm DELETE",
        },
    }
    text = json.dumps(report, indent=2, sort_keys=True, default=str) + "\n"
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text, end="")
    return 0


def cmd_migrate_evidence(root: Path, args: argparse.Namespace) -> int:
    from .inventory import freeze_baseline_runs, load_baseline_runs
    from .migrate_evidence import migrate_batch, migrate_until_done, retirement_report

    if args.retirement_report:
        rep = retirement_report(repo_root=root, archive_dir=args.archive_dir)
        _print(rep)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
            print(f"wrote {args.out}")
        return 0
    if args.until_done:
        summary = migrate_until_done(
            repo_root=root,
            archive_dir=args.archive_dir,
            batch_size=args.batch_size,
            dry_run=not args.execute,
            checkpoint_path=args.checkpoint,
            update_meta=not args.skip_meta_update,
            max_batches=args.max_batches,
        )
        _print(summary)
        return 0 if summary.get("stopped_reason") in ("complete", "dry_run_single_batch") else 1
    freeze_baseline_runs(repo_root=root)
    baseline = load_baseline_runs(root)
    result = migrate_batch(
        repo_root=root,
        archive_dir=args.archive_dir,
        batch_size=args.batch_size,
        dry_run=not args.execute,
        checkpoint_path=args.checkpoint,
        update_meta=not args.skip_meta_update,
        baseline_run_ids=baseline,
    )
    _print(result.to_dict())
    return 1 if result.refused and args.execute else 0


def cmd_build_inventory(root: Path, args: argparse.Namespace) -> int:
    from .inventory import build_inventory, freeze_baseline_runs

    baseline = freeze_baseline_runs(repo_root=root)
    meta = build_inventory(
        repo_root=root,
        archive_dir=args.archive_dir,
        run_ids=list(baseline.get("run_ids") or []),
    )
    _print({**meta, "baseline_runs": baseline.get("count")})
    return 0 if meta.get("missing_sha256_rows", 0) == 0 else 1


def cmd_verify_archive(root: Path, args: argparse.Namespace) -> int:
    from .verify_archive import verify_archive, write_integrity_report

    report = verify_archive(
        repo_root=root,
        archive_dir=args.archive_dir,
        mode=args.mode,
        sample_limit=args.sample_limit,
    )
    path = write_integrity_report(report, repo_root=root)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    _print(report)
    print(f"wrote {path}", file=sys.stderr)
    return 0 if report.get("retirement_eligible") else 1


def cmd_configure_archive(root: Path, args: argparse.Namespace) -> int:
    from .roots import write_persistent_archive_dir, load_roots, archive_status

    path = write_persistent_archive_dir(args.path, repo_root=root)
    roots = load_roots(root)
    st = archive_status(roots)
    _print({
        "wrote": str(path),
        "archive_dir": str(roots.archive_dir) if roots.archive_dir else None,
        "available": st.available,
        "reason": st.reason,
        "free_bytes": st.free_bytes,
    })
    return 0 if st.available else 1


def cmd_retirement_proposal(root: Path, args: argparse.Namespace) -> int:
    from .retirement import build_retirement_proposal, write_reliability_assessment

    write_reliability_assessment(repo_root=root)
    prop = build_retirement_proposal(repo_root=root, archive_dir=args.archive_dir)
    _print(prop)
    return 0


def cmd_cas_stats(root: Path, args: argparse.Namespace) -> int:
    from .cas_stats import measure_cas_effectiveness, write_cas_stats

    report = measure_cas_effectiveness(repo_root=root, sample_runs=args.sample_runs)
    path = write_cas_stats(report, repo_root=root)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        _print(report)
    print(f"wrote {path}", file=sys.stderr)
    return 0


def cmd_backup_create(root: Path, args: argparse.Namespace) -> int:
    from .portable_backup import BackupError, assess_independent_backup, create_backup
    from .roots import load_roots

    roots = load_roots(root, archive_dir_override=args.archive_dir)
    try:
        kwargs = {}
        if args.package_bytes:
            kwargs["package_target_bytes"] = args.package_bytes
        manifest = create_backup(
            repo_root=root,
            archive_dir=args.archive_dir or roots.archive_dir,
            dest=args.dest,
            **kwargs,
        )
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    arch = args.archive_dir or roots.archive_dir
    status = assess_independent_backup(backup_dest=args.dest, archive_dir=Path(arch))
    status_path = root / "data" / "logs" / "storage" / "independent_backup_status.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print({"manifest_packages": len(manifest.get("packages") or []), "independent": status})
    return 0


def cmd_backup_restore(root: Path, args: argparse.Namespace) -> int:
    from .portable_backup import BackupError, restore_backup

    try:
        report = restore_backup(
            packages_dir=args.packages,
            dest=args.dest,
            approve_overwrite=args.approve_overwrite,
        )
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _print(report)
    return 0


def cmd_backup_status(root: Path, args: argparse.Namespace) -> int:
    from .portable_backup import BackupError, assess_independent_backup, verify_packages
    from .roots import load_roots

    try:
        checked = verify_packages(args.dest)
    except BackupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    roots = load_roots(root, archive_dir_override=args.archive_dir)
    arch = args.archive_dir or roots.archive_dir
    status = assess_independent_backup(backup_dest=args.dest, archive_dir=Path(arch)) if arch else {}
    _print({"packages_ok": checked["ok"], "problems": checked["problems"], "independent": status})
    return 0 if checked["ok"] else 1


def cmd_savings(root: Path, out: Path | None) -> int:
    """P5 combined savings report (actual vs estimated clearly labeled)."""
    import shutil
    from .cas_stats import measure_cas_effectiveness
    from .migrate_evidence import retirement_report

    p0_path = root / "data" / "logs" / "storage" / "p0_tmp_delete_result.json"
    p0 = json.loads(p0_path.read_text(encoding="utf-8")) if p0_path.is_file() else None
    cas = measure_cas_effectiveness(repo_root=root, sample_runs=20)
    retire = retirement_report(repo_root=root)
    c_free = shutil.disk_usage(str(root)).free
    d_free = None
    try:
        d_free = shutil.disk_usage("D:/").free
    except OSError:
        pass
    arch = archive_status(load_roots(root))
    report = {
        "schema": "kel_storage_savings_v1",
        "research_only": True,
        "no_bet": True,
        "c_free_gb_actual": round(c_free / 1024**3, 3),
        "d_free_gb_actual": None if d_free is None else round(d_free / 1024**3, 3),
        "p0_cleanup_actual": p0,
        "cas_effectiveness": cas,
        "migration_retirement_report": retire,
        "archive": {
            "configured": arch.configured,
            "available": arch.available,
            "path": arch.path,
            "reason": arch.reason,
        },
        "next_approval_required": (
            "Historical source retirement of migrated raw_capture_v2 .body files "
            "(NOT executed; see migration_retirement_report)"
        ),
    }
    text = json.dumps(report, indent=2, sort_keys=True, default=str) + "\n"
    dest = out or (root / "data" / "logs" / "storage" / "savings_report.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    print(f"wrote {dest}")
    _print(report)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="research.storage.run", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (tests may override)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("policy", help="print storage classification and retention defaults")
    p_h = sub.add_parser("health", help="assess free space, largest caches, collector locks")
    p_h.add_argument("--write", action="store_true", help="persist data/logs/storage/disk_health.json")
    p_h.add_argument("--quick", action="store_true", help="free space + locks only (skip directory size walks)")

    p_ad = sub.add_parser(
        "admit",
        help="sports capture free-space admission (reserve + predicted growth; outside frozen ops hashes)",
    )
    p_ad.add_argument("--purpose", default="scheduled", help="skip-journal purpose label")
    p_ad.add_argument(
        "--record-skip",
        action="store_true",
        help="append a skip journal row when admission refuses",
    )
    p_ad.add_argument(
        "--set-pause",
        action="store_true",
        help="if refused, write sports_capture_storage_pause.json so scheduling cannot silently resume",
    )
    p_ad.add_argument(
        "--clear-pause",
        action="store_true",
        help="remove storage pause flag then re-evaluate admission",
    )

    p_g = sub.add_parser("growth", help="summarize capture storage growth telemetry (no tree walks)")
    p_g.add_argument("--lookback-hours", type=float, default=24.0)

    p_c = sub.add_parser("cleanup", help="list or delete eligible disposable files (dry-run default)")
    p_c.add_argument("--execute", action="store_true", help="actually delete (requires --confirm DELETE)")
    p_c.add_argument("--confirm", default=None, help=f"must be {CONFIRM_TOKEN} with --execute")
    p_c.add_argument("--temp-only", action="store_true", help="only temporary files")
    p_c.add_argument("--cache-only", action="store_true", help="only reconstructable HTTP caches")
    p_c.add_argument("--strict-refs", action="store_true",
                     help="also scan capture/score records for pinned evidence paths (slower)")

    p_r = sub.add_parser("report", help="JSON storage report (health + dry-run cleanup summary)")
    p_r.add_argument("--out", type=Path, default=None, help="optional output path")

    sub.add_parser("roots", help="print configured data/cache/archive roots and archive availability")

    p0 = sub.add_parser("p0-tmp", help="audit orphan inventory *.tmp candidates (never deletes)")
    p0.add_argument("--out", type=Path, default=None, help="optional copy of the candidate JSON")

    p_mp = sub.add_parser(
        "migrate-prospective",
        help="incremental archival of completed prospective runs (never deletes; dry-run default)",
    )
    p_mp.add_argument("--execute", action="store_true", help="perform archival copy (default dry-run)")
    p_mp.add_argument("--family", choices=["v2", "v3"], default="v2")
    p_mp.add_argument("--batch-size", type=int, default=4)
    p_mp.add_argument("--cooling-hours", type=float, default=48.0)
    p_mp.add_argument("--archive-dir", type=Path, default=None)

    p_nc = sub.add_parser(
        "ntfs-compress-prospective",
        help="NTFS-compress post-baseline v2 .body unique inodes (journals on D:; never deletes)",
    )
    p_nc.add_argument("--execute", action="store_true", help="perform compression (default dry-run)")
    p_nc.add_argument("--min-free-gib", type=float, default=3.0)
    p_nc.add_argument("--batch-size", type=int, default=200)

    p_m = sub.add_parser(
        "migrate-evidence",
        help="batch-migrate raw_capture_v2 bodies to archive CAS (never deletes sources)",
    )
    p_m.add_argument("--execute", action="store_true", help="perform migration (default is dry-run)")
    p_m.add_argument("--until-done", action="store_true",
                     help="loop batches until baseline complete (or hard stop)")
    p_m.add_argument("--batch-size", type=int, default=8, help="run_ids per batch (default 8)")
    p_m.add_argument("--max-batches", type=int, default=None, help="optional cap for until-done")
    p_m.add_argument("--archive-dir", type=Path, default=None, help="override archive dir")
    p_m.add_argument("--checkpoint", type=Path, default=None, help="checkpoint JSON path")
    p_m.add_argument("--skip-meta-update", action="store_true", help="do not rewrite local meta sidecars")
    p_m.add_argument("--retirement-report", action="store_true",
                     help="emit source-retirement size report only (no deletes)")
    p_m.add_argument("--out", type=Path, default=None, help="optional report output path")

    p_inv = sub.add_parser("build-inventory", help="permanent historical evidence inventory + checksum")
    p_inv.add_argument("--archive-dir", type=Path, default=None)

    p_va = sub.add_parser("verify-archive", help="Mode A/B archive integrity verification")
    p_va.add_argument("--mode", default="auto", choices=["auto", "a", "b", "source-to-archive", "archive-only"])
    p_va.add_argument("--archive-dir", type=Path, default=None)
    p_va.add_argument("--sample-limit", type=int, default=None, help="optional cap for quicker smoke checks")
    p_va.add_argument("--out", type=Path, default=None)

    p_cfg = sub.add_parser("configure-archive", help="persist archive_dir in storage_policy.local.json")
    p_cfg.add_argument("path", type=Path, help="archive root e.g. D:\\kalshi-archive")

    p_ret = sub.add_parser("retirement-proposal", help="non-executing source retirement proposal")
    p_ret.add_argument("--archive-dir", type=Path, default=None)

    p_cs = sub.add_parser("cas-stats", help="measure CAS vs legacy evidence storage (actual)")
    p_cs.add_argument("--sample-runs", type=int, default=30)
    p_cs.add_argument("--out", type=Path, default=None)

    p_s = sub.add_parser("savings", help="P5 combined savings report")
    p_s.add_argument("--out", type=Path, default=None)

    p_bc = sub.add_parser("backup-create", help="portable historical-evidence tar packages (staging)")
    p_bc.add_argument("--dest", type=Path, required=True, help="package directory, not the authoritative archive")
    p_bc.add_argument("--archive-dir", type=Path, default=None)
    p_bc.add_argument("--package-bytes", type=int, default=None, help="target volume size (tests)")

    p_br = sub.add_parser("backup-restore", help="restore packages into an empty archive directory")
    p_br.add_argument("--packages", type=Path, required=True)
    p_br.add_argument("--dest", type=Path, required=True)
    p_br.add_argument("--approve-overwrite", action="store_true")

    p_bs = sub.add_parser("backup-status", help="package checksums and independent-backup assessment")
    p_bs.add_argument("--dest", type=Path, required=True)
    p_bs.add_argument("--archive-dir", type=Path, default=None)

    sub.add_parser(
        "isolation-status",
        help="DU-1A isolation diagnostics (roots, authorization, reservations, enforcement boundary)",
    )

    args = ap.parse_args(argv)
    root = args.root
    if args.cmd == "policy":
        return cmd_policy(root)
    if args.cmd == "health":
        return cmd_health(root, write=args.write, quick=args.quick)
    if args.cmd == "admit":
        return cmd_admit(root, args)
    if args.cmd == "growth":
        _print(summarize_growth(repo_root=root, lookback_hours=args.lookback_hours))
        return 0
    if args.cmd == "cleanup":
        return cmd_cleanup(root, args)
    if args.cmd == "report":
        return cmd_report(root, args.out)
    if args.cmd == "roots":
        return cmd_roots(root)
    if args.cmd == "p0-tmp":
        return cmd_p0_tmp(root, args.out)
    if args.cmd == "migrate-prospective":
        from .migrate_prospective import migrate_prospective_batch
        rep = migrate_prospective_batch(
            repo_root=root,
            archive_dir=args.archive_dir,
            protocol_family=args.family,
            batch_size=args.batch_size,
            dry_run=not args.execute,
            cooling_hours=args.cooling_hours,
        )
        _print(rep)
        return 0 if not rep.get("refused") or not args.execute else 1
    if args.cmd == "ntfs-compress-prospective":
        from .ntfs_compress_prospective import run_compress
        summary = run_compress(
            repo_root=root,
            min_free_bytes=int(args.min_free_gib * 1024**3),
            batch_size=args.batch_size,
            dry_run=not args.execute,
        )
        _print(summary)
        if summary.get("failure_count"):
            return 2
        if summary.get("stopped_reason") == "integrity_fail":
            return 2
        return 0
    if args.cmd == "migrate-evidence":
        return cmd_migrate_evidence(root, args)
    if args.cmd == "build-inventory":
        return cmd_build_inventory(root, args)
    if args.cmd == "verify-archive":
        return cmd_verify_archive(root, args)
    if args.cmd == "configure-archive":
        return cmd_configure_archive(root, args)
    if args.cmd == "retirement-proposal":
        return cmd_retirement_proposal(root, args)
    if args.cmd == "cas-stats":
        return cmd_cas_stats(root, args)
    if args.cmd == "savings":
        return cmd_savings(root, args.out)
    if args.cmd == "backup-create":
        return cmd_backup_create(root, args)
    if args.cmd == "backup-restore":
        return cmd_backup_restore(root, args)
    if args.cmd == "backup-status":
        return cmd_backup_status(root, args)
    if args.cmd == "isolation-status":
        return cmd_isolation_status(root)
    raise SystemExit(f"unknown command {args.cmd}")


if __name__ == "__main__":
    sys.exit(main())
