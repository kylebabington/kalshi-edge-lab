"""Scheduler-side sports capture free-space admission control.

Enforces a configurable C: reserve (default 20 GiB) plus a predicted-growth
safety margin before starting a new sports capture. The existing 2 GiB
critical threshold remains the final in-process safety net.

This module is intentionally outside the frozen v3 ops dependency closure so
admission policy can change without silently altering accepted protocol hashes.

RESEARCH_ONLY / NO_BET. Does not delete evidence. Does not affect weather.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT

from .config import StorageConfig, load_config
from .growth import disk_advisories, summarize_growth

ADMISSION_STATUS_REL = "data/logs/storage/sports_capture_admission.json"
PAUSE_FLAG_REL = "data/logs/storage/sports_capture_storage_pause.json"
SKIP_JOURNAL_REL = "data/logs/storage/sports_capture_admission_skips.jsonl"


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class AdmissionDecision:
    schema: str = "kel_sports_capture_admission_v1"
    research_only: bool = True
    no_bet: bool = True
    assessed_at: str = ""
    allowed: bool = False
    reason: str = ""
    free_bytes_c: int = 0
    free_gb_c: float = 0.0
    reserve_bytes: int = 0
    reserve_gb: float = 0.0
    predicted_growth_bytes: int = 0
    predicted_growth_gb: float = 0.0
    margin_bytes: int = 0
    margin_gb: float = 0.0
    required_free_bytes: int = 0
    required_free_gb: float = 0.0
    critical_bytes: int = 0
    disk_level: str = "unknown"
    advisories: list[str] = field(default_factory=list)
    pause_flag_present: bool = False
    pause_flag_path: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _predicted_capture_growth_bytes(repo_root: Path, cfg: StorageConfig) -> int:
    """Estimate physical bytes one upcoming capture may consume.

    Uses recent capture-growth journal when available; falls back to configured
    default. Prefer measured physical growth, never invents optimistic zeros
    when history is empty.
    """
    lookback = max(6.0, float(cfg.growth_lookback_hours))
    summary = summarize_growth(repo_root=repo_root, lookback_hours=lookback)
    per = summary.get("per_capture_approx_physical_bytes")
    if isinstance(per, (int, float)) and per > 0:
        # Safety: assume up to 2 overlapping-scale captures worth of growth
        # (long cycles + settlement deferred into capture windows).
        return int(per * float(cfg.capture_admission_growth_multiplier))
    # Fallback when journal is empty / cold start.
    return int(cfg.capture_admission_default_predicted_growth_bytes)


def evaluate_sports_capture_admission(
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
    free_bytes: int | None = None,
) -> AdmissionDecision:
    cfg = cfg or load_config(root=repo_root)
    pause_path = Path(repo_root) / PAUSE_FLAG_REL
    pause_present = pause_path.is_file()

    if free_bytes is None:
        usage = shutil.disk_usage(str(repo_root))
        free_bytes = int(usage.free)

    level, advisories = disk_advisories(free_bytes, cfg)
    predicted = _predicted_capture_growth_bytes(repo_root, cfg)
    reserve = int(cfg.capture_admission_reserve_bytes)
    margin = int(predicted)
    required = reserve + margin
    critical = int(cfg.free_critical_bytes)

    notes: list[str] = [
        "Scheduler-side reserve enforcement; 2 GiB critical remains final in-process net.",
        "Does not interrupt in-progress evidence writes.",
        "Weather and v2 settlement are out of scope for this gate.",
    ]

    decision = AdmissionDecision(
        assessed_at=_iso_now(),
        free_bytes_c=free_bytes,
        free_gb_c=round(free_bytes / 1024**3, 3),
        reserve_bytes=reserve,
        reserve_gb=round(reserve / 1024**3, 3),
        predicted_growth_bytes=predicted,
        predicted_growth_gb=round(predicted / 1024**3, 3),
        margin_bytes=margin,
        margin_gb=round(margin / 1024**3, 3),
        required_free_bytes=required,
        required_free_gb=round(required / 1024**3, 3),
        critical_bytes=critical,
        disk_level=level,
        advisories=list(advisories),
        pause_flag_present=pause_present,
        pause_flag_path=str(pause_path),
        notes=notes,
    )

    if pause_present:
        decision.allowed = False
        decision.reason = "storage_safety_pause_flag"
        decision.notes.append(
            "Pause flag present; clear only after health checks and explicit operator resume."
        )
        return decision

    if free_bytes <= critical:
        decision.allowed = False
        decision.reason = "disk_critical"
        return decision

    if free_bytes < required:
        decision.allowed = False
        decision.reason = "insufficient_reserve"
        decision.notes.append(
            f"Need free>={decision.required_free_gb} GiB "
            f"(reserve {decision.reserve_gb} + predicted growth {decision.predicted_growth_gb}); "
            f"have {decision.free_gb_c} GiB."
        )
        return decision

    # DU-1A: disabled production remapping must not authorize legacy C: bulk capture.
    # Scheduler-integrated capture requires explicit bulk authorization + validated roots.
    if not cfg.bulk_writes_authorized or not cfg.production_bulk_writes_enabled:
        decision.allowed = False
        decision.reason = "bulk_writes_not_authorized"
        decision.notes.append(
            "DU-1A isolation: production_bulk_writes_enabled and bulk_writes_authorized "
            "default false. Disabled remapping does not restore legacy C: capture writes. "
            "Direct invocation of frozen collector modules may bypass this gate — see "
            "research.storage.guard.ENFORCEMENT_BOUNDARY."
        )
        return decision

    decision.allowed = True
    decision.reason = "ok"
    return decision


def write_admission_status(decision: AdmissionDecision, repo_root: Path = REPO_ROOT) -> Path:
    path = Path(repo_root) / ADMISSION_STATUS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(decision.to_dict(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def append_skip_record(
    decision: AdmissionDecision,
    *,
    repo_root: Path = REPO_ROOT,
    purpose: str = "scheduled",
) -> Path:
    path = Path(repo_root) / SKIP_JOURNAL_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "schema": "kel_sports_capture_admission_skip_v1",
        "research_only": True,
        "no_bet": True,
        "recorded_at": _iso_now(),
        "purpose": purpose,
        "reason": decision.reason,
        "free_gb_c": decision.free_gb_c,
        "required_free_gb": decision.required_free_gb,
        "disk_level": decision.disk_level,
        "note": "Capture window skipped by admission control; not a successful capture.",
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    return path


def set_storage_safety_pause(
    *,
    reason: str,
    repo_root: Path = REPO_ROOT,
    free_gb_c: float | None = None,
) -> Path:
    path = Path(repo_root) / PAUSE_FLAG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "kel_sports_capture_storage_pause_v1",
        "research_only": True,
        "no_bet": True,
        "paused_at": _iso_now(),
        "reason": reason,
        "free_gb_c": free_gb_c,
        "clear_requires": [
            "C: free above capture_admission_reserve plus predicted growth margin",
            "python -m research.storage.run admit reports allowed=true",
            "explicit operator Enable-ScheduledTask after clearing this flag",
        ],
        "note": "Future sports capture scheduling must not restart while this file exists.",
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def clear_storage_safety_pause(*, repo_root: Path = REPO_ROOT) -> bool:
    path = Path(repo_root) / PAUSE_FLAG_REL
    if not path.is_file():
        return False
    path.unlink()
    return True
