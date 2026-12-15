"""Configurable retention and disk thresholds for disposable caches.

Optional local overrides live at ``data/logs/storage/storage_policy.local.json``.
Missing keys keep the defaults below. RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from research.sports.core import REPO_ROOT

CONFIG_DIR = REPO_ROOT / "data" / "logs" / "storage"
CONFIG_PATH = CONFIG_DIR / "storage_policy.local.json"
STATUS_PATH = CONFIG_DIR / "disk_health.json"
GROWTH_HISTORY_PATH = CONFIG_DIR / "disk_usage_history.jsonl"
CAPTURE_GROWTH_PATH = CONFIG_DIR / "capture_storage_growth.jsonl"

CONFIRM_TOKEN = "DELETE"


@dataclass
class CacheLimit:
    """Retention for one reconstructable HTTP-cache root (repo-relative POSIX prefix)."""

    prefix: str
    max_age_days: float = 14.0
    max_bytes: int = 20 * 1024 * 1024 * 1024  # 20 GiB soft cap per root


@dataclass
class StorageConfig:
    free_advisory_30_bytes: int = 30 * 1024 * 1024 * 1024  # 30 GiB advisory
    free_advisory_20_bytes: int = 20 * 1024 * 1024 * 1024  # 20 GiB advisory
    free_warning_bytes: int = 10 * 1024 * 1024 * 1024   # 10 GiB warning
    free_critical_bytes: int = 2 * 1024 * 1024 * 1024    # 2 GiB critical (blocks capture)
    # Scheduler-side sports capture admission (outside frozen v3 ops hashes).
    # New captures refuse when free < reserve + predicted growth margin.
    capture_admission_reserve_bytes: int = 20 * 1024 * 1024 * 1024  # 20 GiB hard reserve
    capture_admission_growth_multiplier: float = 2.0  # recent per-capture physical × multiplier
    capture_admission_default_predicted_growth_bytes: int = 64 * 1024 * 1024  # 64 MiB cold-start
    growth_lookback_hours: float = 24.0
    refuse_cleanup_when_collectors_busy: bool = True
    # Global regenerable-cache budget (immutable evidence excluded).
    max_cache_bytes: int = 10 * 1024 * 1024 * 1024  # 10 GiB
    default_cache_retention_days: float = 7.0
    cache_limits: list[CacheLimit] = field(default_factory=list)
    # --- DU-1A isolation (defaults fail-closed; not production-activated) ---
    # Production root remapping activation (separate from bulk-write authorization).
    production_bulk_writes_enabled: bool = False
    # Explicit authorization for bulk writes to a configured/validated destination.
    # Disabled remapping must NOT restore legacy C: bulk writes.
    bulk_writes_authorized: bool = False
    # Isolated fixtures / DU-1A demo only; never enables production collectors.
    test_bulk_writes_authorized: bool = False
    # Invocation-scoped analytical pilot writes to warehouse only (DU-1B).
    # Does NOT authorize collectors, raw capture, CAS mutation, archive retirement,
    # or BULK_DATA_WRITE. Prefer setting this on an in-memory config for a single
    # pilot run rather than persisting it in local policy.
    analytical_writes_authorized: bool = False
    # Expected D: identity (serial required for bulk writes; label alone insufficient).
    bulk_volume_drive_letter: str = "D"
    bulk_volume_serial: int | None = None
    bulk_volume_filesystem: str | None = None
    bulk_volume_unique_id: str | None = None
    # Proposed C: free-space bands (monitoring / policy decisions; do not weaken capture reserve).
    c_preferred_bytes: int = 100 * 1024 * 1024 * 1024
    c_normal_min_bytes: int = 75 * 1024 * 1024 * 1024
    c_warning_bytes: int = 50 * 1024 * 1024 * 1024
    c_intensive_bytes: int = 30 * 1024 * 1024 * 1024
    c_critical_containment_bytes: int = 30 * 1024 * 1024 * 1024
    c_emergency_bytes: int = 20 * 1024 * 1024 * 1024
    # D: minimum reserve + op workspace (capture 20 GiB C: reserve unchanged).
    d_reserve_bytes: int = 50 * 1024 * 1024 * 1024
    # Bounded small-operational write ceiling (status/locks); not a bulk bypass.
    small_operational_max_bytes: int = 16 * 1024 * 1024  # 16 MiB
    # Workspace reservation ledger location (relative to ops_state_root when unset).
    workspace_reservation_rel: str = "workspace_reservations.json"
    workspace_lock_rel: str = "workspace_reservations.lock"

    def __post_init__(self) -> None:
        if not self.cache_limits:
            d = self.default_cache_retention_days
            # Soft per-root caps; cleanup also enforces max_cache_bytes globally.
            self.cache_limits = [
                CacheLimit("data/cache/sports/raw/", max_age_days=d, max_bytes=3 * 1024**3),
                CacheLimit("data/cache/sports/raw_capture_v2_dev/", max_age_days=d, max_bytes=1 * 1024**3),
                CacheLimit("data/cache/sports/kalshi_discovery/", max_age_days=d, max_bytes=512 * 1024**2),
                CacheLimit("data/cache/weather/", max_age_days=d, max_bytes=2 * 1024**3),
                CacheLimit("data/cache/inventory/", max_age_days=d, max_bytes=3 * 1024**3),
                CacheLimit("data/cache/events/", max_age_days=d, max_bytes=512 * 1024**2),
                CacheLimit("data/cache/series/", max_age_days=d, max_bytes=256 * 1024**2),
                CacheLimit("data/cache/candles/", max_age_days=d, max_bytes=1 * 1024**3),
                CacheLimit("data/cache/fees/", max_age_days=d, max_bytes=256 * 1024**2),
                CacheLimit("data/cache/logs/", max_age_days=d, max_bytes=256 * 1024**2),
            ]


def _limit_from_dict(d: dict) -> CacheLimit:
    return CacheLimit(
        prefix=str(d["prefix"]).replace("\\", "/"),
        max_age_days=float(d.get("max_age_days", 14.0)),
        max_bytes=int(d.get("max_bytes", 20 * 1024**3)),
    )


def load_config(path: Path | None = None, root: Path = REPO_ROOT) -> StorageConfig:
    cfg = StorageConfig()
    # Env overrides (GB → bytes for max cache). Applied before local JSON so the
    # file can still override when operators want a pinned local policy.
    if os.environ.get("KALSHI_STORAGE_MAX_CACHE_GB"):
        cfg.max_cache_bytes = int(float(os.environ["KALSHI_STORAGE_MAX_CACHE_GB"]) * 1024**3)
    if os.environ.get("KALSHI_STORAGE_CACHE_RETENTION_DAYS"):
        cfg.default_cache_retention_days = float(os.environ["KALSHI_STORAGE_CACHE_RETENTION_DAYS"])
        for lim in cfg.cache_limits:
            lim.max_age_days = cfg.default_cache_retention_days
    p = path or (root / "data" / "logs" / "storage" / "storage_policy.local.json")
    if not p.is_file():
        return cfg
    raw = json.loads(p.read_text(encoding="utf-8"))
    if "free_advisory_30_bytes" in raw:
        cfg.free_advisory_30_bytes = int(raw["free_advisory_30_bytes"])
    if "free_advisory_20_bytes" in raw:
        cfg.free_advisory_20_bytes = int(raw["free_advisory_20_bytes"])
    if "free_warning_bytes" in raw:
        cfg.free_warning_bytes = int(raw["free_warning_bytes"])
    if "free_critical_bytes" in raw:
        cfg.free_critical_bytes = int(raw["free_critical_bytes"])
    if "capture_admission_reserve_bytes" in raw:
        cfg.capture_admission_reserve_bytes = int(raw["capture_admission_reserve_bytes"])
    if "capture_admission_growth_multiplier" in raw:
        cfg.capture_admission_growth_multiplier = float(raw["capture_admission_growth_multiplier"])
    if "capture_admission_default_predicted_growth_bytes" in raw:
        cfg.capture_admission_default_predicted_growth_bytes = int(
            raw["capture_admission_default_predicted_growth_bytes"]
        )
    if "growth_lookback_hours" in raw:
        cfg.growth_lookback_hours = float(raw["growth_lookback_hours"])
    if "refuse_cleanup_when_collectors_busy" in raw:
        cfg.refuse_cleanup_when_collectors_busy = bool(raw["refuse_cleanup_when_collectors_busy"])
    if "max_cache_bytes" in raw:
        cfg.max_cache_bytes = int(raw["max_cache_bytes"])
    if "default_cache_retention_days" in raw:
        cfg.default_cache_retention_days = float(raw["default_cache_retention_days"])
    if "cache_limits" in raw:
        cfg.cache_limits = [_limit_from_dict(x) for x in raw["cache_limits"]]
    # DU-1A isolation keys (optional; missing keeps fail-closed defaults).
    for key in (
        "production_bulk_writes_enabled",
        "bulk_writes_authorized",
        "test_bulk_writes_authorized",
        "analytical_writes_authorized",
    ):
        if key in raw:
            setattr(cfg, key, bool(raw[key]))
    if "bulk_volume_drive_letter" in raw:
        cfg.bulk_volume_drive_letter = str(raw["bulk_volume_drive_letter"])
    if "bulk_volume_serial" in raw and raw["bulk_volume_serial"] is not None:
        cfg.bulk_volume_serial = int(raw["bulk_volume_serial"])
    if "bulk_volume_filesystem" in raw and raw["bulk_volume_filesystem"] is not None:
        cfg.bulk_volume_filesystem = str(raw["bulk_volume_filesystem"])
    if "bulk_volume_unique_id" in raw and raw["bulk_volume_unique_id"] is not None:
        cfg.bulk_volume_unique_id = str(raw["bulk_volume_unique_id"])
    for key in (
        "c_preferred_bytes",
        "c_normal_min_bytes",
        "c_warning_bytes",
        "c_intensive_bytes",
        "c_critical_containment_bytes",
        "c_emergency_bytes",
        "d_reserve_bytes",
        "small_operational_max_bytes",
    ):
        if key in raw:
            setattr(cfg, key, int(raw[key]))
    if "workspace_reservation_rel" in raw:
        cfg.workspace_reservation_rel = str(raw["workspace_reservation_rel"])
    if "workspace_lock_rel" in raw:
        cfg.workspace_lock_rel = str(raw["workspace_lock_rel"])
    return cfg


def config_as_dict(cfg: StorageConfig) -> dict:
    return {
        "schema": "kel_storage_policy_v1",
        "research_only": True,
        "no_bet": True,
        "free_advisory_30_bytes": cfg.free_advisory_30_bytes,
        "free_advisory_20_bytes": cfg.free_advisory_20_bytes,
        "free_warning_bytes": cfg.free_warning_bytes,
        "free_critical_bytes": cfg.free_critical_bytes,
        "capture_admission_reserve_bytes": cfg.capture_admission_reserve_bytes,
        "capture_admission_growth_multiplier": cfg.capture_admission_growth_multiplier,
        "capture_admission_default_predicted_growth_bytes": (
            cfg.capture_admission_default_predicted_growth_bytes
        ),
        "growth_lookback_hours": cfg.growth_lookback_hours,
        "refuse_cleanup_when_collectors_busy": cfg.refuse_cleanup_when_collectors_busy,
        "max_cache_bytes": cfg.max_cache_bytes,
        "default_cache_retention_days": cfg.default_cache_retention_days,
        "cache_limits": [asdict(x) for x in cfg.cache_limits],
        "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
        "bulk_writes_authorized": cfg.bulk_writes_authorized,
        "test_bulk_writes_authorized": cfg.test_bulk_writes_authorized,
        "analytical_writes_authorized": cfg.analytical_writes_authorized,
        "bulk_volume_drive_letter": cfg.bulk_volume_drive_letter,
        "bulk_volume_serial": cfg.bulk_volume_serial,
        "bulk_volume_filesystem": cfg.bulk_volume_filesystem,
        "bulk_volume_unique_id": cfg.bulk_volume_unique_id,
        "c_preferred_bytes": cfg.c_preferred_bytes,
        "c_normal_min_bytes": cfg.c_normal_min_bytes,
        "c_warning_bytes": cfg.c_warning_bytes,
        "c_intensive_bytes": cfg.c_intensive_bytes,
        "c_critical_containment_bytes": cfg.c_critical_containment_bytes,
        "c_emergency_bytes": cfg.c_emergency_bytes,
        "d_reserve_bytes": cfg.d_reserve_bytes,
        "small_operational_max_bytes": cfg.small_operational_max_bytes,
        "workspace_reservation_rel": cfg.workspace_reservation_rel,
        "workspace_lock_rel": cfg.workspace_lock_rel,
        "confirm_token": CONFIRM_TOKEN,
        "note": "Immutable evidence is never auto-deleted. Cleanup defaults to dry-run. "
                "max_cache_bytes applies only to regenerable caches. "
                "capture_admission_reserve_bytes is enforced by the sports scheduler wrapper "
                "before starting a new capture; free_critical_bytes remains the final net. "
                "DU-1A: production_bulk_writes_enabled and bulk_writes_authorized default false; "
                "disabled remapping does not authorize legacy C: bulk writes. "
                "DU-1B: analytical_writes_authorized authorizes warehouse writes only; "
                "prefer invocation-scoped use; does not enable collectors.",
    }
