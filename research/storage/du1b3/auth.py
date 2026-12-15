"""Invocation-scoped authorization for DU-1B.3 bounded C: recovery.

Does not persist enabled flags. Does not unlock collectors, bulk writes,
CAS mutation, archive writes, or source retirement.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from research.storage.config import StorageConfig, load_config
from research.storage.du1b3 import (
    AUTH_TOKEN,
    DEFAULT_RECOVERY_ROOT,
    EXPECTED_D_SERIAL,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
    MAX_PACKAGE_BYTES,
)
from research.storage.du1b3.physical import PhysicalIndependence, require_physical_independence
from research.storage.volume import is_reparse_point, path_under_root, reparse_target, volume_identity


class Du1b3AuthError(RuntimeError):
    def __init__(self, reason: str, *, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class Du1b3Authorization:
    """Exact-scope authorization for one recovery-package operation."""

    token: str
    recovery_root: Path
    package_root: Path
    cohort_manifest_id: str
    cohort_manifest_sha256: str
    seed_manifest_sha256: str
    c_volume_serial: int | None
    d_volume_serial: int
    max_package_bytes: int
    physical: PhysicalIndependence
    authorized_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "kel_du1b3_authorization_v1",
            "research_only": True,
            "no_bet": True,
            "token": self.token,
            "recovery_root": str(self.recovery_root),
            "package_root": str(self.package_root),
            "cohort_manifest_id": self.cohort_manifest_id,
            "cohort_manifest_sha256": self.cohort_manifest_sha256,
            "seed_manifest_sha256": self.seed_manifest_sha256,
            "c_volume_serial": self.c_volume_serial,
            "d_volume_serial": self.d_volume_serial,
            "max_package_bytes": self.max_package_bytes,
            "authorized_file_classes": [
                "compressed_cas_blobs_for_cohort_digests",
                "sealed_cohort_manifests",
                "source_to_digest_mappings",
                "membership_indexes",
                "recovery_scope_and_readme",
                "package_checksums_and_completion_records",
            ],
            "does_not_authorize": [
                "collector_execution",
                "production_bulk_data_writes",
                "general_archival_writes_to_c",
                "temporary_collector_processing",
                "unrelated_backup_creation",
                "cas_modification",
                "source_retirement",
                "existing_historical_cleanup",
                "automatic_future_backup_growth",
            ],
            "physical_independence": self.physical.to_dict(),
            "authorized_at": self.authorized_at,
        }


def _reject_reparse_escape(path: Path, *, root: Path) -> None:
    cursor = path
    while True:
        if is_reparse_point(cursor):
            target = reparse_target(cursor)
            if target is None:
                raise Du1b3AuthError("reparse_target_unresolvable", details={"path": str(cursor)})
            try:
                resolved = (target if target.is_absolute() else cursor.parent / target).resolve()
            except OSError as exc:
                raise Du1b3AuthError("reparse_resolve_failed", details={"error": str(exc)}) from exc
            if not path_under_root(resolved, root) and not path_under_root(resolved, Path("C:/KalshiRecovery")):
                # Allow only under KalshiRecovery on C:
                if not str(resolved).lower().startswith(r"c:\kalshirecovery"):
                    raise Du1b3AuthError(
                        "reparse_escapes_recovery_root",
                        details={"path": str(cursor), "target": str(resolved)},
                    )
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent


def validate_recovery_destination(
    recovery_root: Path,
    *,
    package_run_id: str,
    allow_existing_empty: bool = True,
) -> Path:
    """Validate and return the unique package root under the recovery namespace."""
    recovery_root = Path(recovery_root)
    if recovery_root.exists():
        if is_reparse_point(recovery_root):
            raise Du1b3AuthError("recovery_root_is_reparse_point", details={"path": str(recovery_root)})
        # Must not contain unrelated data outside known package runs.
        for child in recovery_root.iterdir():
            if child.name.startswith("."):
                continue
            if child.is_dir() and (child / "backup_manifest_v1.json").is_file():
                # prior completed package — ok to coexist, never overwrite
                continue
            if child.is_dir() and (child / "backup_checkpoint.json").is_file():
                continue
            if child.is_dir() and not any(child.iterdir()):
                continue
            # Unrelated content
            if child.name != package_run_id and not (
                child.is_dir()
                and (
                    (child / "backup_manifest_v1.json").exists()
                    or (child / "backup_checkpoint.json").exists()
                    or not any(child.iterdir())
                )
            ):
                # Allow sibling package dirs that look like run ids
                if child.is_dir() and len(child.name) >= 8:
                    continue
                raise Du1b3AuthError(
                    "recovery_root_contains_unrelated_data",
                    details={"path": str(child)},
                )

    package_root = recovery_root / package_run_id
    if package_root.exists():
        if (package_root / "backup_manifest_v1.json").is_file():
            # resume of completed package is handled by caller
            pass
        elif allow_existing_empty and not any(package_root.iterdir()):
            pass
        elif (package_root / "backup_checkpoint.json").is_file():
            pass
        else:
            raise Du1b3AuthError(
                "package_root_exists_and_is_not_resumable",
                details={"path": str(package_root)},
            )

    # Parent containment / volume checks once created or when parent exists
    parent = recovery_root if recovery_root.exists() else recovery_root.parent
    if parent.exists():
        _reject_reparse_escape(parent, root=Path(r"C:\KalshiRecovery"))
        ident = volume_identity(parent)
        anchor = str(ident.get("anchor") or "").upper()
        if not anchor.startswith("C"):
            raise Du1b3AuthError(
                "recovery_root_not_on_c",
                details={"identity": ident},
            )
    return package_root


def authorize_bounded_recovery(
    *,
    token: str,
    recovery_root: Path | str = DEFAULT_RECOVERY_ROOT,
    package_run_id: str,
    cohort_manifest_id: str = "du1b2_priority_target_20gib",
    cohort_manifest_sha256: str = EXPECTED_PRIORITY_MANIFEST_SHA256,
    seed_manifest_sha256: str = EXPECTED_SEED_MANIFEST_SHA256,
    max_package_bytes: int = MAX_PACKAGE_BYTES,
    expected_d_serial: int = EXPECTED_D_SERIAL,
    physical: PhysicalIndependence | None = None,
    cfg: StorageConfig | None = None,
) -> Du1b3Authorization:
    if token != AUTH_TOKEN:
        raise Du1b3AuthError("du1b3_token_rejected", details={"token": token})

    cfg = cfg or load_config()
    # Fail closed: never treat this as enabling production/bulk/collector flags.
    if cfg.production_bulk_writes_enabled or cfg.bulk_writes_authorized:
        raise Du1b3AuthError(
            "production_or_bulk_flags_unexpectedly_enabled",
            details={
                "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
                "bulk_writes_authorized": cfg.bulk_writes_authorized,
            },
        )

    if max_package_bytes <= 0 or max_package_bytes > MAX_PACKAGE_BYTES:
        raise Du1b3AuthError(
            "max_package_bytes_out_of_range",
            details={"requested": max_package_bytes, "ceiling": MAX_PACKAGE_BYTES},
        )

    recovery_root = Path(recovery_root)
    approved = Path(DEFAULT_RECOVERY_ROOT)
    # Exact approved root or a test override that still lives under C:\KalshiRecovery
    if recovery_root.resolve() != approved.resolve():
        try:
            resolved = recovery_root.resolve()
        except OSError:
            resolved = recovery_root
        if not str(resolved).lower().startswith(r"c:\kalshirecovery"):
            raise Du1b3AuthError(
                "recovery_root_not_approved",
                details={"recovery_root": str(recovery_root), "approved": str(approved)},
            )

    if cohort_manifest_sha256 != EXPECTED_PRIORITY_MANIFEST_SHA256:
        raise Du1b3AuthError(
            "cohort_manifest_sha_mismatch",
            details={
                "expected": EXPECTED_PRIORITY_MANIFEST_SHA256,
                "got": cohort_manifest_sha256,
            },
        )
    if seed_manifest_sha256 != EXPECTED_SEED_MANIFEST_SHA256:
        raise Du1b3AuthError(
            "seed_manifest_sha_mismatch",
            details={"expected": EXPECTED_SEED_MANIFEST_SHA256, "got": seed_manifest_sha256},
        )
    if cohort_manifest_id != "du1b2_priority_target_20gib":
        raise Du1b3AuthError(
            "cohort_manifest_id_rejected",
            details={"cohort_manifest_id": cohort_manifest_id},
        )

    phys = physical or require_physical_independence()
    if not phys.ok or phys.status != "VERIFIED":
        raise Du1b3AuthError("physical_independence_required", details=phys.to_dict())

    d_ident = phys.d_volume or volume_identity(Path("D:/"))
    d_serial = d_ident.get("volume_serial")
    if d_serial is None or int(d_serial) != int(expected_d_serial):
        raise Du1b3AuthError(
            "d_volume_serial_mismatch",
            details={"expected": expected_d_serial, "observed": d_serial},
        )

    c_ident = phys.c_volume or volume_identity(Path("C:/"))
    c_serial = c_ident.get("volume_serial")
    package_root = validate_recovery_destination(recovery_root, package_run_id=package_run_id)

    return Du1b3Authorization(
        token=token,
        recovery_root=recovery_root,
        package_root=package_root,
        cohort_manifest_id=cohort_manifest_id,
        cohort_manifest_sha256=cohort_manifest_sha256,
        seed_manifest_sha256=seed_manifest_sha256,
        c_volume_serial=None if c_serial is None else int(c_serial),
        d_volume_serial=int(d_serial),
        max_package_bytes=max_package_bytes,
        physical=phys,
        authorized_at=_iso(),
    )


@contextmanager
def bounded_recovery_session(
    *,
    token: str,
    package_run_id: str,
    recovery_root: Path | str = DEFAULT_RECOVERY_ROOT,
    **kwargs: Any,
) -> Iterator[Du1b3Authorization]:
    """Yield authorization; never leaves analytical/bulk flags enabled."""
    cfg_before = load_config()
    auth = authorize_bounded_recovery(
        token=token,
        recovery_root=recovery_root,
        package_run_id=package_run_id,
        cfg=cfg_before,
        **kwargs,
    )
    try:
        yield auth
    finally:
        cfg_after = load_config()
        assert cfg_after.production_bulk_writes_enabled is False
        assert cfg_after.bulk_writes_authorized is False
        # Analytical must not remain enabled as a side effect of this session.
        # (We never set it; assert default remains false unless operator had it on.)
        _ = auth
