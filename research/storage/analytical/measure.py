"""Physical/logical storage measurement helpers for DU-1B.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Iterable

from research.storage.watcher import allocated_file_bytes_64


def free_bytes(letter: str) -> int | None:
    try:
        return int(shutil.disk_usage(f"{letter}:/").free)
    except OSError:
        return None


def allocated_bytes(path: Path) -> int | None:
    if not path.is_file():
        return None
    return allocated_file_bytes_64(path)


def ntfs_compressed(path: Path) -> bool | None:
    """Return True if FILE_ATTRIBUTE_COMPRESSED is set (Windows)."""
    if os.name != "nt" or not path.exists():
        return None
    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs == 0xFFFFFFFF:
            return None
        return bool(attrs & 0x800)  # FILE_ATTRIBUTE_COMPRESSED
    except Exception:
        return None


def file_sizes(path: Path) -> dict[str, Any]:
    st = path.stat()
    logical = int(st.st_size)
    alloc = allocated_bytes(path)
    return {
        "path": str(path),
        "logical_bytes": logical,
        "allocated_bytes": alloc,
        "effective_physical_bytes": alloc if alloc is not None else logical,
        "ntfs_compressed": ntfs_compressed(path),
    }


def dir_footprint(
    root: Path,
    *,
    max_files: int | None = None,
    extensions: Iterable[str] | None = None,
    skip_junctions: bool = True,
    time_budget_s: float | None = None,
) -> dict[str, Any]:
    """Bounded directory walk with logical + allocated totals.

    Skips reparse points (junctions) when skip_junctions is True so
    evidence_blobs_v1 is not attributed to C:.
    """
    import time

    t0 = time.monotonic()
    root = Path(root)
    if not root.exists():
        return {
            "root": str(root),
            "exists": False,
            "file_count": 0,
            "logical_bytes": 0,
            "allocated_bytes": 0,
            "effective_physical_bytes": 0,
            "partial": False,
            "stopped_reason": "missing",
            "ntfs_compressed_files": 0,
        }

    ext_set = {e.lower() for e in extensions} if extensions else None
    file_count = 0
    logical = 0
    allocated = 0
    alloc_known = 0
    compressed_files = 0
    partial = False
    stopped = None

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if time_budget_s is not None and (time.monotonic() - t0) > time_budget_s:
            partial = True
            stopped = "time_budget"
            break
        if skip_junctions:
            # Drop junction/reparse subdirs before descending.
            keep = []
            for d in dirnames:
                p = Path(dirpath) / d
                try:
                    if p.is_symlink() or bool(p.stat().st_file_attributes & 0x400):  # type: ignore[attr-defined]
                        continue
                except (AttributeError, OSError):
                    # st_file_attributes may be missing; try GetFileAttributes
                    try:
                        import ctypes

                        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
                        if attrs != 0xFFFFFFFF and attrs & 0x400:  # REPARSE_POINT
                            continue
                    except Exception:
                        pass
                keep.append(d)
            dirnames[:] = keep

        for name in filenames:
            if time_budget_s is not None and (time.monotonic() - t0) > time_budget_s:
                partial = True
                stopped = "time_budget"
                break
            if max_files is not None and file_count >= max_files:
                partial = True
                stopped = "max_files"
                break
            if ext_set is not None:
                suf = Path(name).suffix.lower()
                if suf not in ext_set and not any(name.lower().endswith(e) for e in ext_set):
                    continue
            fp = Path(dirpath) / name
            try:
                st = fp.stat()
            except OSError:
                continue
            logical += int(st.st_size)
            alloc = allocated_bytes(fp)
            if alloc is not None:
                allocated += alloc
                alloc_known += 1
            else:
                allocated += int(st.st_size)
            if ntfs_compressed(fp):
                compressed_files += 1
            file_count += 1
        if stopped:
            break

    return {
        "root": str(root),
        "exists": True,
        "file_count": file_count,
        "logical_bytes": logical,
        "allocated_bytes": allocated,
        "effective_physical_bytes": allocated,
        "allocated_measured_files": alloc_known,
        "ntfs_compressed_files": compressed_files,
        "partial": partial,
        "stopped_reason": stopped,
        "elapsed_s": round(time.monotonic() - t0, 3),
    }


def tree_bytes(path: Path) -> int:
    """Sum effective physical bytes under path (best-effort, no time budget)."""
    if not path.exists():
        return 0
    if path.is_file():
        info = file_sizes(path)
        return int(info["effective_physical_bytes"])
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                info = file_sizes(p)
                total += int(info["effective_physical_bytes"])
            except OSError:
                continue
    return total
