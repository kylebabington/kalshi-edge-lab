"""Incremental NTFS compression for post-baseline (prospective) v2 evidence bodies.

Universe: data/logs/storage/p11_activation/post_baseline_run_ids.json
Dedupes by NTFS inode. Journals on D:. Skips already-compressed files.
Stops if C: free falls toward the compressor reserve (default 3 GiB).
Never deletes sources. RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT

FILE_ATTRIBUTE_COMPRESSED = 0x800
BUF = 8 * 1024 * 1024
BATCH = 200
DEFAULT_MIN_FREE = 3 * 1024**3  # compressor reserve (not the 2 GiB collector critical)
COHORT_REL = "data/logs/storage/p11_activation/post_baseline_run_ids.json"
CAPTURE_REL = "data/cache/sports/raw_capture_v2"
LOG_DIR = Path(r"D:\kalshi-inventory-preserve\logs")
JOURNAL = LOG_DIR / "ntfs_compress_prospective_journal.jsonl"
CHECKPOINT = LOG_DIR / "ntfs_compress_prospective_checkpoint.json"
SUMMARY = LOG_DIR / "ntfs_compress_prospective_summary.json"

kernel32 = ctypes.windll.kernel32


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def allocated_bytes(path: Path) -> int:
    hi = ctypes.c_ulong(0)
    lo = kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(hi))
    if lo == 0xFFFFFFFF and ctypes.GetLastError():
        return path.stat().st_size
    return (int(hi.value) << 32) + int(lo)


def is_compressed(path: Path) -> bool:
    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs == 0xFFFFFFFF:
        return False
    return bool(attrs & FILE_ATTRIBUTE_COMPRESSED)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(BUF)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def load_done() -> set[str]:
    done: set[str] = set()
    if JOURNAL.is_file():
        with JOURNAL.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("ok") and row.get("inode_key"):
                    done.add(row["inode_key"])
                if row.get("skipped_already_compressed") and row.get("inode_key"):
                    done.add(row["inode_key"])
    return done


def load_cohort(repo_root: Path) -> list[str]:
    path = repo_root / COHORT_REL
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("completed_post_baseline") or [])


def collect_targets(repo_root: Path, done: set[str]) -> list[tuple[str, Path, int, int]]:
    capture = repo_root / CAPTURE_REL
    targets: list[tuple[str, Path, int, int]] = []
    seen: set[str] = set()
    for run in load_cohort(repo_root):
        root = capture / run
        if not root.is_dir():
            continue
        for path in root.rglob("*.body"):
            try:
                st = path.stat()
            except OSError:
                continue
            key = f"{st.st_dev}:{st.st_ino}"
            if key in seen or key in done:
                continue
            seen.add(key)
            targets.append((key, path, st.st_size, st.st_nlink))
    return targets


def run_compress(
    *,
    repo_root: Path = REPO_ROOT,
    min_free_bytes: int = DEFAULT_MIN_FREE,
    batch_size: int = BATCH,
    dry_run: bool = False,
) -> dict:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    done = load_done()
    targets = collect_targets(repo_root, done)
    print(f"resume_done_inodes={len(done)} unique_inodes_to_compress={len(targets)} dry_run={dry_run}", flush=True)

    processed = saved = before_sum = after_sum = skipped = 0
    failures: list[dict] = []
    started = _iso_now()
    t0 = time.perf_counter()
    stopped_reason = None

    mode = "a" if JOURNAL.exists() else "w"
    with JOURNAL.open(mode, encoding="utf-8") as journal:
        for i, (key, path, logical, nlink) in enumerate(targets, 1):
            free = shutil.disk_usage("C:/").free
            if free < min_free_bytes:
                stopped_reason = f"compressor_reserve free_c={free} < {min_free_bytes}"
                print("STOP_RESERVE", stopped_reason, flush=True)
                break
            try:
                if is_compressed(path):
                    before_alloc = allocated_bytes(path)
                    row = {
                        "inode_key": key,
                        "path": str(path),
                        "logical": logical,
                        "nlink": nlink,
                        "before_allocated": before_alloc,
                        "after_allocated": before_alloc,
                        "saved": 0,
                        "skipped_already_compressed": True,
                        "ok": True,
                        "at": _iso_now(),
                    }
                    journal.write(json.dumps(row) + "\n")
                    skipped += 1
                    processed += 1
                    continue

                before_alloc = allocated_bytes(path)
                digest = sha256_file(path)
                if dry_run:
                    row = {
                        "inode_key": key,
                        "path": str(path),
                        "logical": logical,
                        "nlink": nlink,
                        "before_allocated": before_alloc,
                        "dry_run": True,
                        "sha256": digest,
                        "ok": True,
                        "at": _iso_now(),
                    }
                    journal.write(json.dumps(row) + "\n")
                    processed += 1
                    before_sum += before_alloc
                    if i % batch_size == 0:
                        journal.flush()
                        print("dry_batch", processed, "before_gib", round(before_sum / 1024**3, 3), flush=True)
                    continue

                proc = subprocess.run(
                    ["compact", "/C", str(path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                after_alloc = allocated_bytes(path)
                after_digest = sha256_file(path)
                st = path.stat()
                ok = (
                    proc.returncode == 0
                    and after_digest == digest
                    and st.st_size == logical
                    and path.exists()
                )
                delta = before_alloc - after_alloc
                if after_alloc > before_alloc:
                    # unexpected growth — treat as stop condition after journaling
                    stopped_reason = f"allocation_grew path={path}"
                row = {
                    "inode_key": key,
                    "path": str(path),
                    "logical": logical,
                    "nlink": nlink,
                    "before_allocated": before_alloc,
                    "after_allocated": after_alloc,
                    "saved": delta,
                    "sha256": digest,
                    "ok": ok,
                    "exit_code": proc.returncode,
                    "at": _iso_now(),
                }
                if not ok:
                    failures.append(row)
                    journal.write(json.dumps(row) + "\n")
                    journal.flush()
                    print("INTEGRITY_FAIL", path, flush=True)
                    stopped_reason = "integrity_fail"
                    break
                journal.write(json.dumps(row) + "\n")
                if i % 50 == 0:
                    journal.flush()
                processed += 1
                before_sum += before_alloc
                after_sum += after_alloc
                saved += delta
                if i % batch_size == 0:
                    journal.flush()
                    free = shutil.disk_usage("C:/").free
                    cp = {
                        "processed": processed,
                        "skipped_already_compressed": skipped,
                        "saved_allocated_bytes": saved,
                        "before_allocated_bytes": before_sum,
                        "after_allocated_bytes": after_sum,
                        "failures": len(failures),
                        "c_free": free,
                        "updated_at": _iso_now(),
                    }
                    CHECKPOINT.write_text(json.dumps(cp, indent=1) + "\n", encoding="utf-8")
                    print(
                        "batch",
                        processed,
                        "saved_gib",
                        round(saved / 1024**3, 3),
                        "ratio",
                        round(after_sum / before_sum, 4) if before_sum else None,
                        "C_free_gib",
                        round(free / 1024**3, 3),
                        flush=True,
                    )
                if stopped_reason:
                    print("STOP", stopped_reason, flush=True)
                    break
            except Exception as exc:
                failures.append({"path": str(path), "reason": str(exc)})
                print("EXC", path, exc, flush=True)
                stopped_reason = "exception"
                break

    summary = {
        "schema": "kel_ntfs_compress_prospective_summary_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": started,
        "finished_at": _iso_now(),
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "cohort_rel": COHORT_REL,
        "unique_inodes_targeted": len(targets),
        "processed": processed,
        "skipped_already_compressed": skipped,
        "saved_allocated_bytes": saved,
        "saved_gib": round(saved / 1024**3, 4),
        "before_allocated_bytes": before_sum,
        "after_allocated_bytes": after_sum,
        "ratio": round(after_sum / before_sum, 6) if before_sum else None,
        "failures": failures[:20],
        "failure_count": len(failures),
        "c_free": shutil.disk_usage("C:/").free,
        "c_free_gib": round(shutil.disk_usage("C:/").free / 1024**3, 3),
        "min_free_bytes": min_free_bytes,
        "dry_run": dry_run,
        "stopped_reason": stopped_reason,
        "stopped_early": bool(stopped_reason) or (not dry_run and processed < len(targets)),
    }
    SUMMARY.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    CHECKPOINT.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    print("SUMMARY", json.dumps({
        k: summary[k] for k in (
            "processed", "saved_gib", "ratio", "failure_count", "c_free_gib",
            "stopped_early", "stopped_reason", "skipped_already_compressed",
        )
    }, indent=1), flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="research.storage.ntfs_compress_prospective")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--min-free-gib", type=float, default=3.0,
                    help="compressor reserve on C: (default 3.0 GiB)")
    ap.add_argument("--batch-size", type=int, default=BATCH)
    args = ap.parse_args(argv)
    summary = run_compress(
        min_free_bytes=int(args.min_free_gib * 1024**3),
        batch_size=args.batch_size,
        dry_run=args.dry_run,
    )
    if summary.get("failure_count"):
        return 2
    if summary.get("stopped_reason") == "integrity_fail":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
