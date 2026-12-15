"""Central storage path resolution (legacy-read vs active-write).

Disabled production remapping does NOT restore legacy C: bulk writes.
Bulk writes require an explicitly configured and authorized destination.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT

from .config import StorageConfig, load_config
from .intent import (
    StorageIntent,
    is_analytical_authorized_intent,
    is_bulk_write_intent,
    is_write_intent,
)
from .roots import StorageRoots, load_isolation_roots
from .volume import (
    ExpectedVolume,
    VolumeProbes,
    VolumeValidation,
    path_under_root,
    validate_bulk_destination,
)


class StorageResolveError(RuntimeError):
    """Raised when a path cannot be resolved under isolation policy."""

    def __init__(self, reason: str, *, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


class LegacyConflictError(StorageResolveError):
    """Multiple legacy roots contain the same relative path with differing content."""


@dataclass(frozen=True)
class ResolveResult:
    intent: StorageIntent
    path: Path
    root: Path | None
    reason: str
    read_only: bool
    candidates: tuple[Path, ...] = ()
    validation: VolumeValidation | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent.value,
            "path": str(self.path),
            "root": None if self.root is None else str(self.root),
            "reason": self.reason,
            "read_only": self.read_only,
            "candidates": [str(c) for c in self.candidates],
            "validation": None if self.validation is None else self.validation.to_dict(),
        }


def _file_fingerprint(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def expected_volume_from_config(cfg: StorageConfig) -> ExpectedVolume | None:
    if cfg.bulk_volume_serial is None and not cfg.bulk_volume_unique_id:
        return None
    return ExpectedVolume(
        drive_letter=cfg.bulk_volume_drive_letter,
        volume_serial=cfg.bulk_volume_serial,
        filesystem=cfg.bulk_volume_filesystem,
        unique_id=cfg.bulk_volume_unique_id,
    )


def resolve_legacy_read(
    rel: str | Path,
    *,
    roots: StorageRoots | None = None,
    allow_missing: bool = True,
) -> ResolveResult:
    """Search legacy roots for a relative path. Detect conflicting duplicates."""
    roots = roots or load_isolation_roots()
    rel_path = Path(rel)
    if rel_path.is_absolute():
        # Absolute legacy reads are permitted for existing paths only.
        if rel_path.exists():
            return ResolveResult(
                StorageIntent.LEGACY_READ,
                rel_path,
                None,
                "absolute_legacy_path",
                True,
                (rel_path,),
            )
        if allow_missing:
            return ResolveResult(
                StorageIntent.LEGACY_READ,
                rel_path,
                None,
                "absolute_legacy_missing",
                True,
                (),
            )
        raise StorageResolveError("legacy_path_missing", details={"path": str(rel_path)})

    search_roots = list(roots.legacy_read_roots)
    found: list[Path] = []
    for root in search_roots:
        candidate = (root / rel_path).resolve() if (root / rel_path).exists() else root / rel_path
        if candidate.exists():
            found.append(candidate)

    if not found:
        # Prefer primary data_dir location for missing (read callers create nothing).
        primary = roots.data_dir / rel_path
        if allow_missing:
            return ResolveResult(
                StorageIntent.LEGACY_READ,
                primary,
                roots.data_dir,
                "legacy_missing",
                True,
                (),
            )
        raise StorageResolveError("legacy_path_missing", details={"rel": str(rel_path)})

    if len(found) == 1:
        return ResolveResult(
            StorageIntent.LEGACY_READ,
            found[0],
            next((r for r in search_roots if path_under_root(found[0], r)), None),
            "legacy_unique",
            True,
            tuple(found),
        )

    # Multiple hits: if all files and fingerprints match, return first; else conflict.
    files = [p for p in found if p.is_file()]
    if len(files) >= 2:
        digests = {_file_fingerprint(p) for p in files}
        if len(digests) > 1:
            raise LegacyConflictError(
                "conflicting_legacy_copies",
                details={"paths": [str(p) for p in files], "digests": sorted(digests)},
            )
    return ResolveResult(
        StorageIntent.LEGACY_READ,
        found[0],
        next((r for r in search_roots if path_under_root(found[0], r)), None),
        "legacy_duplicate_identical",
        True,
        tuple(found),
    )


def resolve_write(
    intent: StorageIntent,
    rel: str | Path = "",
    *,
    roots: StorageRoots | None = None,
    cfg: StorageConfig | None = None,
    estimated_bytes: int = 0,
    allow_test_override: bool = False,
    probes: VolumeProbes | None = None,
) -> ResolveResult:
    """Resolve a write destination. Bulk writes fail closed; no silent C: fallback."""
    if not is_write_intent(intent):
        raise StorageResolveError("intent_is_not_write", details={"intent": intent.value})

    roots = roots or load_isolation_roots()
    cfg = cfg or load_config(root=roots.repo_root)
    rel_path = Path(rel) if rel else Path()

    if intent == StorageIntent.SMALL_OPERATIONAL_WRITE:
        # Bounded ops root (default under repo data/logs/storage).
        base = roots.ops_state_root or (roots.repo_root / "data" / "logs" / "storage")
        dest = (base / rel_path) if rel else base
        # Soft size discipline: callers must keep small; enforcement is documented.
        if estimated_bytes > int(cfg.small_operational_max_bytes):
            raise StorageResolveError(
                "small_operational_write_exceeds_limit",
                details={
                    "estimated_bytes": estimated_bytes,
                    "limit": cfg.small_operational_max_bytes,
                },
            )
        return ResolveResult(
            intent, dest, base, "small_operational", False, (dest,)
        )

    if not is_bulk_write_intent(intent):
        raise StorageResolveError("unsupported_write_intent", details={"intent": intent.value})

    # Authorization axes (fail-closed; distinct privileges):
    # - collector/bulk: bulk_writes_authorized (+ production remapping separately)
    # - fixtures: test_bulk_writes_authorized with allow_test_override
    # - analytical pilot: analytical_writes_authorized → ANALYTICAL_WRITE +
    #   TEMPORARY_PROCESSING under warehouse/scratch only (never BULK_DATA_WRITE)
    collector_or_test = bool(cfg.bulk_writes_authorized) or (
        allow_test_override and bool(cfg.test_bulk_writes_authorized)
    )
    analytical_only = bool(cfg.analytical_writes_authorized) and is_analytical_authorized_intent(
        intent
    )
    if not collector_or_test and not analytical_only:
        raise StorageResolveError(
            "bulk_writes_not_authorized",
            details={
                "intent": intent.value,
                "analytical_writes_authorized": cfg.analytical_writes_authorized,
                "note": (
                    "Disabled production remapping does not authorize legacy C: bulk writes. "
                    "Configure and authorize a validated bulk destination explicitly, "
                    "use test_bulk_writes_authorized for isolated fixtures, or "
                    "analytical_writes_authorized for warehouse-only pilot writes."
                ),
            },
        )
    if (
        bool(cfg.analytical_writes_authorized)
        and not collector_or_test
        and not is_analytical_authorized_intent(intent)
    ):
        raise StorageResolveError(
            "analytical_auth_does_not_authorize_intent",
            details={
                "intent": intent.value,
                "note": (
                    "analytical_writes_authorized unlocks ANALYTICAL_WRITE and "
                    "TEMPORARY_PROCESSING under pilot roots only; not collectors, "
                    "CAS, archive, or BULK_DATA_WRITE."
                ),
            },
        )

    if intent == StorageIntent.ARCHIVE_WRITE:
        base = roots.archive_dir
        if base is None:
            raise StorageResolveError("archive_dir_not_configured")
    elif intent == StorageIntent.ANALYTICAL_WRITE:
        base = roots.warehouse_root
    elif intent == StorageIntent.TEMPORARY_PROCESSING:
        base = roots.temp_root or roots.scratch_root
        # Analytical-only sessions may not spill into collector bulk roots.
        if analytical_only and not collector_or_test:
            warehouse = roots.warehouse_root
            if base is None:
                raise StorageResolveError("bulk_destination_root_unconfigured")
            if warehouse is not None:
                try:
                    under_wh = path_under_root(Path(base).resolve(), Path(warehouse).resolve())
                except OSError:
                    under_wh = False
                if not under_wh and Path(base).resolve() != Path(warehouse).resolve():
                    # Allow scratch_root when it is the configured analytical scratch
                    # (explicitly set on roots for the session) even if sibling to warehouse.
                    if roots.scratch_root is None or Path(base).resolve() != Path(
                        roots.scratch_root
                    ).resolve():
                        if roots.temp_root is None or Path(base).resolve() != Path(
                            roots.temp_root
                        ).resolve():
                            raise StorageResolveError(
                                "analytical_temp_outside_pilot_roots",
                                details={
                                    "base": str(base),
                                    "warehouse_root": str(warehouse),
                                    "scratch_root": (
                                        None
                                        if roots.scratch_root is None
                                        else str(roots.scratch_root)
                                    ),
                                },
                            )
    elif intent == StorageIntent.TEST_ARTIFACT_WRITE:
        base = roots.test_artifact_root or roots.scratch_root
    elif intent == StorageIntent.RECOVERY_WRITE:
        base = roots.bulk_data_root or roots.scratch_root
    else:  # BULK_DATA_WRITE
        base = roots.bulk_data_root or roots.cache_write_root

    if base is None:
        raise StorageResolveError(
            "bulk_destination_root_unconfigured",
            details={
                "intent": intent.value,
                "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
                "note": "No silent fallback to repository-relative data/ or Windows TEMP.",
            },
        )

    dest = (base / rel_path) if rel else base
    expected = expected_volume_from_config(cfg)
    min_free = int(cfg.d_reserve_bytes) + max(0, int(estimated_bytes))
    approved = [base]
    # Also accept configured sibling approved roots for containment checks.
    for extra in (
        roots.bulk_data_root,
        roots.cache_write_root,
        roots.scratch_root,
        roots.temp_root,
        roots.warehouse_root,
        roots.archive_dir,
        roots.test_artifact_root,
    ):
        if extra is not None and extra not in approved:
            approved.append(extra)

    validation = validate_bulk_destination(
        dest,
        approved_roots=approved,
        expected=expected,
        require_exists=False,
        min_free_bytes=min_free,
        allow_create_under_validated_root=True,
        probes=probes,
    )
    if not validation.ok:
        raise StorageResolveError(
            validation.reason,
            details=validation.to_dict(),
        )

    # Extra hard refuse: never allow bulk dest on C: when expected drive is not C.
    drive = (cfg.bulk_volume_drive_letter or "D").rstrip(":").upper()
    if drive != "C":
        anchor = str((validation.identity or {}).get("anchor") or "").upper()
        if anchor.startswith("C"):
            raise StorageResolveError(
                "bulk_write_to_c_refused",
                details=validation.to_dict(),
            )

    # Production remapping activation is separate: even when authorized for
    # explicit fixture/test roots, production_bulk_writes_enabled may be false.
    reason = "bulk_write_ok"
    if analytical_only and not collector_or_test:
        reason = "analytical_write_ok_invocation_scoped"
    elif not cfg.production_bulk_writes_enabled:
        reason = "bulk_write_ok_nonproduction_authorized"

    return ResolveResult(
        intent,
        Path(validation.resolved_path or dest),
        base,
        reason,
        False,
        (dest,),
        validation,
    )


def isolation_diagnostics(
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
) -> dict[str, Any]:
    roots = load_isolation_roots(repo_root)
    cfg = cfg or load_config(root=repo_root)
    pause = repo_root / "data" / "logs" / "storage" / "sports_capture_storage_pause.json"
    return {
        "schema": "kel_storage_isolation_diagnostics_v1",
        "research_only": True,
        "no_bet": True,
        "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
        "bulk_writes_authorized": cfg.bulk_writes_authorized,
        "test_bulk_writes_authorized": cfg.test_bulk_writes_authorized,
        "analytical_writes_authorized": cfg.analytical_writes_authorized,
        "roots": {
            "repo_root": str(roots.repo_root),
            "data_dir": str(roots.data_dir),
            "cache_dir": str(roots.cache_dir),
            "archive_dir": None if roots.archive_dir is None else str(roots.archive_dir),
            "legacy_read_roots": [str(p) for p in roots.legacy_read_roots],
            "bulk_data_root": None if roots.bulk_data_root is None else str(roots.bulk_data_root),
            "cache_write_root": None if roots.cache_write_root is None else str(roots.cache_write_root),
            "scratch_root": None if roots.scratch_root is None else str(roots.scratch_root),
            "temp_root": None if roots.temp_root is None else str(roots.temp_root),
            "warehouse_root": None if roots.warehouse_root is None else str(roots.warehouse_root),
            "ops_state_root": None if roots.ops_state_root is None else str(roots.ops_state_root),
            "test_artifact_root": (
                None if roots.test_artifact_root is None else str(roots.test_artifact_root)
            ),
        },
        "expected_volume": {
            "drive_letter": cfg.bulk_volume_drive_letter,
            "volume_serial": cfg.bulk_volume_serial,
            "filesystem": cfg.bulk_volume_filesystem,
            "unique_id": cfg.bulk_volume_unique_id,
            "note": "label alone is never sufficient",
        },
        "reserves": {
            "c_preferred_bytes": cfg.c_preferred_bytes,
            "c_normal_min_bytes": cfg.c_normal_min_bytes,
            "c_warning_bytes": cfg.c_warning_bytes,
            "c_intensive_bytes": cfg.c_intensive_bytes,
            "c_critical_containment_bytes": cfg.c_critical_containment_bytes,
            "c_emergency_bytes": cfg.c_emergency_bytes,
            "d_reserve_bytes": cfg.d_reserve_bytes,
            "capture_admission_reserve_bytes": cfg.capture_admission_reserve_bytes,
            "small_operational_max_bytes": cfg.small_operational_max_bytes,
        },
        "pause_flag_present": pause.is_file(),
        "pause_flag_path": str(pause),
        "env": [
            "KALSHI_DATA_DIR",
            "KALSHI_CACHE_DIR",
            "KALSHI_ARCHIVE_DIR",
            "KALSHI_BULK_DATA_DIR",
            "KALSHI_SCRATCH_DIR",
            "KALSHI_TEMP_DIR",
            "KALSHI_WAREHOUSE_DIR",
            "KALSHI_TEST_ARTIFACT_DIR",
        ],
    }
