"""Lightweight per-capture storage growth telemetry.

Records counters from known run trees and CAS receipts without recursive
million-file scans. Distinguishes measured allocated bytes from estimates.
Hardlinked payloads are counted once via unique (st_dev, st_ino).

RESEARCH_ONLY / NO_BET. Does not change prediction behavior.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from research.sports.core import REPO_ROOT

from .cas import _allocated_bytes
from .config import CAPTURE_GROWTH_PATH, StorageConfig, load_config


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class CaptureGrowthSample:
    schema: str = "kel_capture_storage_growth_v1"
    research_only: bool = True
    no_bet: bool = True
    recorded_at: str = ""
    protocol: str = ""
    run_id: str = ""
    capture_time: str = ""
    success: bool = False
    logical_payload_bytes: int = 0
    unique_payload_files: int = 0
    hardlink_refs: int = 0
    new_unique_cas_payload_bytes: int = 0
    compressed_bytes_written: int = 0
    metadata_bytes: int = 0
    journal_bytes: int = 0
    approximate_physical_growth_bytes: int = 0
    physical_growth_basis: str = "estimate"
    # measured = sum of unique allocated sizes on this volume; estimate falls back to logical/CAS counters
    free_bytes_c: int | None = None
    free_gb_c: float | None = None
    disk_level: str | None = None
    advisories: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def disk_advisories(free_bytes: int, cfg: StorageConfig | None = None) -> tuple[str, list[str]]:
    """Return (level, advisories). level is ok|advisory_30|advisory_20|warning|critical."""
    cfg = cfg or load_config()
    advisories: list[str] = []
    level = "ok"
    if free_bytes <= cfg.free_critical_bytes:
        level = "critical"
        advisories.append("critical: C: free at or below 2 GiB; capture must refuse new writes")
    elif free_bytes <= cfg.free_warning_bytes:
        level = "warning"
        advisories.append("warning: C: free below 10 GiB")
    elif free_bytes <= cfg.free_advisory_20_bytes:
        level = "advisory_20"
        advisories.append("advisory: C: free below 20 GiB")
    elif free_bytes <= cfg.free_advisory_30_bytes:
        level = "advisory_30"
        advisories.append("advisory: C: free below 30 GiB")
    if free_bytes <= cfg.free_advisory_30_bytes and level not in ("advisory_30",):
        # also surface 30/20 when already at a stricter level
        if free_bytes <= cfg.free_advisory_30_bytes and "advisory: C: free below 30 GiB" not in advisories:
            advisories.append("advisory: C: free below 30 GiB")
        if free_bytes <= cfg.free_advisory_20_bytes and "advisory: C: free below 20 GiB" not in advisories:
            if level in ("warning", "critical"):
                advisories.append("advisory: C: free below 20 GiB")
    # Ensure progressive advisories are listed when at warning/critical
    if level in ("warning", "critical"):
        if "advisory: C: free below 30 GiB" not in advisories:
            advisories.insert(0, "advisory: C: free below 30 GiB")
        if "advisory: C: free below 20 GiB" not in advisories:
            advisories.insert(1, "advisory: C: free below 20 GiB")
        if level == "critical" and "warning: C: free below 10 GiB" not in advisories:
            advisories.insert(2, "warning: C: free below 10 GiB")
    return level, advisories


def _inode_key(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (int(st.st_dev), int(st.st_ino))
    except OSError:
        return None


def measure_evidence_tree(evidence_root: Path) -> dict[str, Any]:
    """Measure one run evidence tree. Counts hardlinked payloads once."""
    evidence_root = Path(evidence_root)
    logical = 0
    unique_alloc = 0
    unique_logical = 0
    hardlink_refs = 0
    unique_files = 0
    meta_bytes = 0
    compressed_written = 0
    seen: set[tuple[int, int]] = set()
    notes: list[str] = []
    measured_alloc = True

    if not evidence_root.is_dir():
        return {
            "logical_payload_bytes": 0,
            "unique_payload_files": 0,
            "hardlink_refs": 0,
            "unique_allocated_bytes": 0,
            "metadata_bytes": 0,
            "compressed_bytes_written": 0,
            "physical_growth_basis": "estimate",
            "notes": ["evidence root missing"],
        }

    for dirpath, _dirs, files in os.walk(evidence_root):
        for name in files:
            if name.endswith(".tmp"):
                continue
            path = Path(dirpath) / name
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if name.endswith(".meta.json"):
                meta_bytes += size
                try:
                    meta = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                storage = meta.get("storage") or {}
                if storage.get("deduped"):
                    continue
                stored = storage.get("stored_bytes")
                if isinstance(stored, int):
                    compressed_written += stored
                continue
            # Per-run trees expose legacy .body; CAS-only runs may have only meta.
            if not name.endswith(".body"):
                continue
            hardlink_refs += 1
            key = _inode_key(path)
            if key is None:
                continue
            if key in seen:
                continue
            seen.add(key)
            unique_files += 1
            logical += size
            unique_logical += size
            alloc = _allocated_bytes(path)
            if alloc is None:
                measured_alloc = False
                unique_alloc += size
            else:
                unique_alloc += alloc

    basis = "measured_allocated" if measured_alloc else "estimate_logical_fallback"
    if not measured_alloc:
        notes.append("GetCompressedFileSizeW unavailable; used logical size for unique files")
    return {
        "logical_payload_bytes": logical,
        "unique_payload_files": unique_files,
        "hardlink_refs": hardlink_refs,
        "unique_allocated_bytes": unique_alloc,
        "metadata_bytes": meta_bytes,
        "compressed_bytes_written": compressed_written,
        "physical_growth_basis": basis,
        "notes": notes,
    }


def measure_paths_bytes(paths: Iterable[Path]) -> int:
    total = 0
    for path in paths:
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def record_capture_growth(
    *,
    protocol: str,
    run_id: str,
    capture_time: str | None,
    success: bool,
    evidence_root: Path | None = None,
    journal_paths: Iterable[Path] | None = None,
    new_unique_cas_payload_bytes: int | None = None,
    compressed_bytes_written: int | None = None,
    repo_root: Path = REPO_ROOT,
    growth_path: Path | None = None,
    cfg: StorageConfig | None = None,
) -> CaptureGrowthSample:
    """Append one growth sample. Safe no-op on I/O errors (returns sample anyway)."""
    cfg = cfg or load_config(root=repo_root)
    measured = measure_evidence_tree(evidence_root) if evidence_root is not None else {
        "logical_payload_bytes": 0,
        "unique_payload_files": 0,
        "hardlink_refs": 0,
        "unique_allocated_bytes": 0,
        "metadata_bytes": 0,
        "compressed_bytes_written": 0,
        "physical_growth_basis": "estimate",
        "notes": ["no evidence_root provided"],
    }
    journal_bytes = measure_paths_bytes(journal_paths or [])
    cas_new = new_unique_cas_payload_bytes
    if cas_new is None:
        cas_new = int(measured.get("unique_allocated_bytes") or 0)
    comp = compressed_bytes_written
    if comp is None:
        comp = int(measured.get("compressed_bytes_written") or 0)

    approx = int(measured.get("unique_allocated_bytes") or 0) + int(measured.get("metadata_bytes") or 0) + journal_bytes
    # Prefer CAS compressed new bytes when present and smaller (v3); avoid double-counting
    if comp and evidence_root is not None and not list(Path(evidence_root).rglob("*.body")):
        approx = comp + int(measured.get("metadata_bytes") or 0) + journal_bytes
        if cas_new and cas_new != comp:
            # cas_new is logical unique; physical growth for gzip CAS is compressed
            pass

    free_bytes = None
    free_gb = None
    level = None
    advisories: list[str] = []
    try:
        usage = shutil.disk_usage(str(repo_root))
        free_bytes = int(usage.free)
        free_gb = round(free_bytes / (1024 ** 3), 3)
        level, advisories = disk_advisories(free_bytes, cfg)
    except OSError as exc:
        measured.setdefault("notes", []).append(f"disk_usage failed: {exc}")

    sample = CaptureGrowthSample(
        recorded_at=_iso_now(),
        protocol=protocol,
        run_id=run_id,
        capture_time=capture_time or _iso_now(),
        success=bool(success),
        logical_payload_bytes=int(measured.get("logical_payload_bytes") or 0),
        unique_payload_files=int(measured.get("unique_payload_files") or 0),
        hardlink_refs=int(measured.get("hardlink_refs") or 0),
        new_unique_cas_payload_bytes=int(cas_new or 0),
        compressed_bytes_written=int(comp or 0),
        metadata_bytes=int(measured.get("metadata_bytes") or 0),
        journal_bytes=journal_bytes,
        approximate_physical_growth_bytes=approx,
        physical_growth_basis=str(measured.get("physical_growth_basis") or "estimate"),
        free_bytes_c=free_bytes,
        free_gb_c=free_gb,
        disk_level=level,
        advisories=advisories,
        notes=list(measured.get("notes") or []),
    )
    dest = growth_path or (Path(repo_root) / "data" / "logs" / "storage" / "capture_storage_growth.jsonl")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(sample.to_dict(), sort_keys=True) + "\n")
    except OSError as exc:
        sample.notes.append(f"append failed: {exc}")
    return sample


def summarize_growth(
    *,
    repo_root: Path = REPO_ROOT,
    growth_path: Path | None = None,
    lookback_hours: float = 24.0,
) -> dict:
    """Summarize capture growth journal + free-space history (no tree walks)."""
    growth_path = growth_path or (Path(repo_root) / "data" / "logs" / "storage" / "capture_storage_growth.jsonl")
    hist_path = Path(repo_root) / "data" / "logs" / "storage" / "disk_usage_history.jsonl"
    now = datetime.now(timezone.utc).timestamp()
    cutoff = now - lookback_hours * 3600
    samples = []
    if growth_path.is_file():
        for line in growth_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            # recorded_at is ISO; accept missing
            samples.append(row)
    recent = []
    for row in samples:
        ts = row.get("recorded_at")
        try:
            t = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            continue
        if t >= cutoff:
            recent.append(row)
    physical = sum(int(r.get("approximate_physical_growth_bytes") or 0) for r in recent)
    logical = sum(int(r.get("logical_payload_bytes") or 0) for r in recent)
    successes = sum(1 for r in recent if r.get("success"))
    failures = sum(1 for r in recent if not r.get("success"))

    hist_rows = []
    if hist_path.is_file():
        for line in hist_path.read_text(encoding="utf-8").splitlines():
            try:
                hist_rows.append(json.loads(line))
            except ValueError:
                continue
    hist_recent = [r for r in hist_rows if float(r.get("ts", 0)) >= cutoff]
    free_delta = None
    used_per_day = None
    if len(hist_recent) >= 2:
        a, b = hist_recent[0], hist_recent[-1]
        dt = float(b["ts"]) - float(a["ts"])
        if dt > 0:
            free_delta = int(b["free_bytes"]) - int(a["free_bytes"])
            used_per_day = (int(b["used_bytes"]) - int(a["used_bytes"])) * 86400.0 / dt

    try:
        usage = shutil.disk_usage(str(repo_root))
        free_bytes = usage.free
    except OSError:
        free_bytes = None
    level, advisories = disk_advisories(free_bytes, load_config(root=repo_root)) if free_bytes is not None else ("unknown", [])

    return {
        "schema": "kel_storage_growth_summary_v1",
        "research_only": True,
        "no_bet": True,
        "assessed_at": _iso_now(),
        "lookback_hours": lookback_hours,
        "capture_samples": len(recent),
        "capture_successes": successes,
        "capture_failures": failures,
        "sum_logical_payload_bytes": logical,
        "sum_approximate_physical_growth_bytes": physical,
        "per_capture_approx_physical_bytes": (round(physical / successes, 1) if successes else None),
        "projected_physical_bytes_per_day_from_captures": (
            round(physical / lookback_hours * 24, 1) if lookback_hours > 0 and recent else None
        ),
        "volume_used_bytes_per_day": None if used_per_day is None else round(used_per_day, 1),
        "volume_free_delta_bytes": free_delta,
        "free_bytes_c": free_bytes,
        "free_gb_c": None if free_bytes is None else round(free_bytes / (1024 ** 3), 3),
        "disk_level": level,
        "advisories": advisories,
        "note": "Capture journal avoids hardlink double-counting. Volume used/day includes all writers on C:.",
    }
