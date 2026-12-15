"""Execution guards for bulk collection / processing entry points.

A successful D: volume check alone is insufficient: effective write destinations
(including temps) must be within approved roots, or execution is refused.

Frozen protocol modules are not edited here. Guards wrap remediable entry
points and strengthen scheduler-side admission. Direct invocation of frozen
modules that hardcode C: destinations remains a documented residual risk.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from research.sports.core import REPO_ROOT

from .config import StorageConfig, load_config
from .intent import StorageIntent
from .resolve import StorageResolveError, isolation_diagnostics, resolve_write
from .roots import load_isolation_roots
from .volume import VolumeProbes, path_under_root, validate_bulk_destination, volume_identity


class BulkExecutionBlocked(RuntimeError):
    def __init__(self, reason: str, *, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


@dataclass
class DestinationAudit:
    ok: bool
    reason: str
    destinations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "destinations": list(self.destinations),
            "notes": list(self.notes),
        }


# Known hardcoded production write roots (repo-relative). Used for audits /
# refusal when remapping is not authorized — not a redirect table.
KNOWN_HARDCODED_BULK_DESTINATIONS = (
    "data/cache/sports/raw_capture_v2",
    "data/cache/sports/raw_capture_v3_cas",
    "data/cache/sports/evidence_blobs_v3_cas",
    "data/cache/sports/raw_settlement_v1",
    "data/cache/sports/raw_settlement_v3_cas",
    "data/sports/phase2/capture_v2",
    "data/sports/phase2/capture_v3_cas",
    "data/sports/phase2/capture_v2_scores",
    "data/sports/phase2/capture_v3_cas_scores",
    "data/cache/sports/raw",
    "data/cache/weather",
    "data/weather/phase7",
)


# Enforcement boundary documentation (static for diagnostics).
ENFORCEMENT_BOUNDARY = {
    "protected_by_admission_and_guard": [
        "research.storage.run admit (scheduler path)",
        "research.sports.ops.collector.main (v2 ops; remediable)",
        "research.storage isolation resolve_write / temp helpers",
    ],
    "frozen_not_edited_residual_direct_invoke": [
        "research.sports.ops.collector_v3 (pinned in sports_phase2_capture_v3_cas_ops)",
        "research.sports.live.capture (pinned)",
        "research.sports.live.config hardcoded CAPTURE_DIR/EVIDENCE_ROOT (pinned)",
        "research.storage.cas / write sibling staging (pinned)",
        "research.sports.core path constants (pinned)",
    ],
    "remediable_temp_sites": [
        "research.sports.ops.collector.scheduling_milestones",
        "research.weather.collector_ops._scratch_dir",
        "research.storage.measure_v3_layout",
        "research.sports.ops.backup restore work dir",
        "kalshi.historical inventory SQLite temp",
    ],
    "note": (
        "Resolver existence alone does not imply repository-wide write isolation. "
        "Production remapping remains off; bulk writes refuse unless explicitly authorized."
    ),
}


def audit_effective_destinations(
    destinations: Iterable[Path | str],
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
    require_approved_bulk_root: bool = True,
    probes: VolumeProbes | None = None,
) -> DestinationAudit:
    """Verify each effective write destination is acceptable under current policy."""
    cfg = cfg or load_config(root=repo_root)
    roots = load_isolation_roots(repo_root)
    probes = probes or VolumeProbes()
    notes: list[str] = []
    dest_list = [str(Path(d)) for d in destinations]

    if not cfg.bulk_writes_authorized and not cfg.test_bulk_writes_authorized:
        # Without authorization, any bulk dest under repo data/ on C: is refused.
        for d in destinations:
            p = Path(d)
            try:
                resolved = p.resolve()
            except OSError:
                resolved = p
            # Hardcoded legacy trees under repo data are unsafe for new bulk writes.
            for rel in KNOWN_HARDCODED_BULK_DESTINATIONS:
                legacy = (repo_root / rel).resolve()
                if path_under_root(resolved, legacy) or path_under_root(resolved, repo_root / "data"):
                    anchor = str(volume_identity(resolved).get("anchor") or "").upper()
                    if anchor.startswith("C") or path_under_root(resolved, repo_root / "data"):
                        return DestinationAudit(
                            False,
                            "unauthorized_legacy_or_c_bulk_destination",
                            dest_list,
                            notes
                            + [
                                "bulk_writes_authorized=false",
                                "disabled remapping does not authorize C: bulk writes",
                                f"path={resolved}",
                            ],
                        )

    if require_approved_bulk_root:
        approved = [
            p
            for p in (
                roots.bulk_data_root,
                roots.cache_write_root,
                roots.scratch_root,
                roots.temp_root,
                roots.warehouse_root,
                roots.archive_dir,
                roots.test_artifact_root,
            )
            if p is not None
        ]
        if not approved:
            return DestinationAudit(
                False,
                "no_approved_bulk_roots_configured",
                dest_list,
                notes + ["refuse rather than falling back to repo data/"],
            )
        from .resolve import expected_volume_from_config

        expected = expected_volume_from_config(cfg)
        for d in destinations:
            validation = validate_bulk_destination(
                Path(d),
                approved_roots=approved,
                expected=expected,
                require_exists=False,
                min_free_bytes=0,
                probes=probes,
            )
            if not validation.ok:
                return DestinationAudit(
                    False,
                    validation.reason,
                    dest_list,
                    notes + validation.notes,
                )

    return DestinationAudit(True, "ok", dest_list, notes)


def require_bulk_execution_authorized(
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
    destinations: Iterable[Path | str] | None = None,
    purpose: str = "bulk_execution",
    allow_test_override: bool = False,
    probes: VolumeProbes | None = None,
) -> dict[str, Any]:
    """Refuse integrated bulk execution unless authorized and destinations audit clean."""
    cfg = cfg or load_config(root=repo_root)
    authorized = bool(cfg.bulk_writes_authorized) or (
        allow_test_override and bool(cfg.test_bulk_writes_authorized)
    )
    if not authorized:
        raise BulkExecutionBlocked(
            "bulk_execution_not_authorized",
            details={
                "purpose": purpose,
                "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
                "bulk_writes_authorized": cfg.bulk_writes_authorized,
                "analytical_writes_authorized": cfg.analytical_writes_authorized,
                "note": (
                    "Safe default is refusal. Disabled production remapping is not "
                    "authorization to continue unsafe legacy C: bulk writes. "
                    "analytical_writes_authorized does not authorize collector execution."
                ),
                "enforcement_boundary": ENFORCEMENT_BOUNDARY,
            },
        )

    if not cfg.production_bulk_writes_enabled and not (
        allow_test_override and cfg.test_bulk_writes_authorized
    ):
        # Authorized non-production (explicit ops) still requires destinations.
        pass

    dests = list(destinations or [])
    if not dests:
        # If caller did not supply destinations, attempt to resolve scratch as minimum.
        try:
            resolved = resolve_write(
                StorageIntent.TEMPORARY_PROCESSING,
                roots=load_isolation_roots(repo_root),
                cfg=cfg,
                allow_test_override=allow_test_override,
                probes=probes,
            )
            dests = [resolved.path]
        except StorageResolveError as exc:
            raise BulkExecutionBlocked(
                exc.reason,
                details={"purpose": purpose, **exc.details},
            ) from exc

    audit = audit_effective_destinations(
        dests,
        repo_root=repo_root,
        cfg=cfg,
        require_approved_bulk_root=True,
        probes=probes,
    )
    if not audit.ok:
        raise BulkExecutionBlocked(
            audit.reason,
            details={"purpose": purpose, "audit": audit.to_dict()},
        )

    return {
        "allowed": True,
        "purpose": purpose,
        "audit": audit.to_dict(),
        "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
        "bulk_writes_authorized": cfg.bulk_writes_authorized,
    }


def evaluate_c_storage_band(free_bytes_c: int, cfg: StorageConfig | None = None) -> dict[str, Any]:
    """Policy band for C: free space. Does not by itself block safe reads or D: recovery."""
    cfg = cfg or load_config()
    band = "preferred"
    if free_bytes_c < cfg.c_emergency_bytes:
        band = "emergency"
    elif free_bytes_c < cfg.c_critical_containment_bytes:
        band = "critical_containment"
    elif free_bytes_c < cfg.c_intensive_bytes:
        band = "storage_intensive_restriction"
    elif free_bytes_c < cfg.c_warning_bytes:
        band = "warning"
    elif free_bytes_c < cfg.c_normal_min_bytes:
        band = "below_normal"
    elif free_bytes_c < cfg.c_preferred_bytes:
        band = "below_preferred"
    return {
        "band": band,
        "free_bytes_c": free_bytes_c,
        "preferred_bytes": cfg.c_preferred_bytes,
        "normal_min_bytes": cfg.c_normal_min_bytes,
        "note": "Low C: free space must not block safe bounded C: reads or exclusive D: recovery writes.",
    }


def guard_diagnostics(*, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    diag = isolation_diagnostics(repo_root=repo_root)
    diag["enforcement_boundary"] = ENFORCEMENT_BOUNDARY
    diag["known_hardcoded_bulk_destinations"] = list(KNOWN_HARDCODED_BULK_DESTINATIONS)
    return diag
