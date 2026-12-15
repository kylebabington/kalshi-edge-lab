"""One-shot physical storage comparison for legacy, v2 hardlink, and v3 CAS layouts.

Reads a small sample of existing v2 bodies, writes temporary copies, then deletes them.
Does not delete evidence and does not move captures.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT
from research.storage.cas import _allocated_bytes

EVIDENCE = REPO_ROOT / "data" / "cache" / "sports" / "raw_capture_v2"
OUT = REPO_ROOT / "data" / "logs" / "storage" / "v3_storage_comparison.json"


def _alloc(path: Path) -> int:
    return int(_allocated_bytes(path) or path.stat().st_size)


def recent_runs(limit: int = 8) -> list[dict]:
    if not EVIDENCE.is_dir():
        return []
    runs = sorted((p for p in EVIDENCE.iterdir() if p.is_dir()), key=lambda p: p.name)
    rows = []
    for run in runs[-limit:]:
        bodies = [p for p in run.rglob("*.body") if p.is_file()]
        inodes: dict[tuple, int] = {}
        logical = 0
        for path in bodies:
            st = path.stat()
            logical += st.st_size
            inodes.setdefault((st.st_dev, st.st_ino), _alloc(path))
        rows.append({
            "run": run.name,
            "body_files": len(bodies),
            "unique_inodes": len(inodes),
            "logical_bytes": logical,
            "physical_allocated_bytes": sum(inodes.values()),
            "hardlink_references": sum(p.stat().st_nlink for p in bodies),
        })
    return rows


def compare_sample(max_files: int = 8, max_bytes: int = 8_000_000) -> dict:
    bodies: list[Path] = []
    total = 0
    if EVIDENCE.is_dir():
        for run in sorted((p for p in EVIDENCE.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
            for path in run.rglob("*.body"):
                size = path.stat().st_size
                if size <= 0 or size > 1_500_000:
                    continue
                if total + size > max_bytes or len(bodies) >= max_files:
                    break
                bodies.append(path)
                total += size
            if len(bodies) >= max_files:
                break
    payloads = [p.read_bytes() for p in bodies]
    # Repeat the set so dedup and hardlinks have something to share.
    repeated = payloads + payloads
    from research.storage.temp import TEMP_ANALYTICAL, temporary_directory

    with temporary_directory(
        prefix="kel-v3-layout-",
        temp_class=TEMP_ANALYTICAL,
        estimated_bytes=max_bytes * 4,
    ) as tmp:
        legacy = tmp / "legacy"
        hard = tmp / "hardlink"
        cas = tmp / "cas"
        for i, body in enumerate(repeated):
            dest = legacy / f"{i}.body"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        identity = hard / "identity"
        identity.mkdir(parents=True, exist_ok=True)
        for index, body in enumerate(payloads):
            canonical = identity / f"{index}.bin"
            canonical.write_bytes(body)
            for copy in (0, 1):
                link = hard / f"run{copy}" / f"{index}.body"
                link.parent.mkdir(parents=True, exist_ok=True)
                os.link(canonical, link)
        cas.mkdir()
        for index, body in enumerate(payloads):
            blob = cas / f"{index}.gz"
            blob.write_bytes(gzip.compress(body, compresslevel=6, mtime=0))
        for i in range(len(repeated)):
            (cas / f"{i}.meta.json").write_text("{}\n", encoding="utf-8")

        def usage(root: Path) -> dict:
            files = [p for p in root.rglob("*") if p.is_file()]
            inodes: dict[tuple, int] = {}
            logical = 0
            for path in files:
                st = path.stat()
                logical += st.st_size
                inodes.setdefault((st.st_dev, st.st_ino), _alloc(path))
            return {
                "files": len(files),
                "logical_bytes": logical,
                "physical_allocated_bytes": sum(inodes.values()),
                "unique_inodes": len(inodes),
            }

        legacy_u = usage(legacy)
        hard_u = usage(hard)
        cas_u = usage(cas)
        unique_logical = sum(len(b) for b in payloads)
        return {
            "sample_payloads": len(payloads),
            "repeated_writes": len(repeated),
            "unique_logical_bytes": unique_logical,
            "legacy_full_copies": legacy_u,
            "v2_hardlink": hard_u,
            "v3_gzip_cas": cas_u,
            "dedup_savings_bytes": legacy_u["physical_allocated_bytes"] - hard_u["physical_allocated_bytes"],
            "compression_savings_bytes": hard_u["physical_allocated_bytes"] - cas_u["physical_allocated_bytes"],
        }


def main() -> None:
    c = shutil.disk_usage("C:/")
    d = shutil.disk_usage("D:/")
    report = {
        "measured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "c_free_bytes": c.free,
        "d_free_bytes": d.free,
        "recent_v2_runs": recent_runs(),
        "sample_comparison": compare_sample(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(OUT)


if __name__ == "__main__":
    main()
