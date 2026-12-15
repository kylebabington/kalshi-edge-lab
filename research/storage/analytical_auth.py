"""Invocation-scoped analytical authorization for DU-1B.

Does not enable collectors, raw capture writes, CAS mutation, archive retirement,
or BULK_DATA_WRITE. Prefer this context over persisting analytical_writes_authorized
in storage_policy.local.json.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from research.sports.core import REPO_ROOT

from .config import StorageConfig, load_config
from .roots import StorageRoots, load_isolation_roots
from .volume import volume_identity

PILOT_TOKEN = "AUTHORIZE_ANALYTICAL_PILOT"
DEFAULT_WAREHOUSE = Path(r"D:\kalshi-edge-lab-data\warehouse")
PILOT_NAMESPACE = "du1b_pilot"
EXPECTED_D_SERIAL = 2755209020

# Resource ceilings (bytes)
MAX_OUTPUT_BYTES = 1 * 1024**3
MAX_SCRATCH_BYTES = 1 * 1024**3
MAX_COMBINED_BYTES = 2 * 1024**3
MAX_SAMPLE_LOGICAL_BYTES = 512 * 1024**2
DUCKDB_MEMORY = "1GB"
DUCKDB_THREADS = 2


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class AnalyticalPilotRoots:
    warehouse_root: Path
    pilot_root: Path
    parquet_root: Path
    staging_root: Path
    scratch_root: Path
    duckdb_root: Path
    manifests_root: Path
    validation_root: Path
    reports_root: Path
    run_id: str

    def to_dict(self) -> dict:
        return {
            "warehouse_root": str(self.warehouse_root),
            "pilot_root": str(self.pilot_root),
            "parquet_root": str(self.parquet_root),
            "staging_root": str(self.staging_root),
            "scratch_root": str(self.scratch_root),
            "duckdb_root": str(self.duckdb_root),
            "manifests_root": str(self.manifests_root),
            "validation_root": str(self.validation_root),
            "reports_root": str(self.reports_root),
            "run_id": self.run_id,
        }


@dataclass
class AnalyticalSession:
    """In-memory authorized session; never enables collector flags."""

    cfg: StorageConfig
    roots: StorageRoots
    pilot: AnalyticalPilotRoots
    volume_identity: dict
    authorized_at: str
    token_accepted: bool

    def to_dict(self) -> dict:
        return {
            "schema": "kel_analytical_session_v1",
            "research_only": True,
            "no_bet": True,
            "authorized_at": self.authorized_at,
            "token_accepted": self.token_accepted,
            "analytical_writes_authorized": self.cfg.analytical_writes_authorized,
            "production_bulk_writes_enabled": self.cfg.production_bulk_writes_enabled,
            "bulk_writes_authorized": self.cfg.bulk_writes_authorized,
            "test_bulk_writes_authorized": self.cfg.test_bulk_writes_authorized,
            "pilot": self.pilot.to_dict(),
            "volume_identity": {
                k: self.volume_identity.get(k)
                for k in ("anchor", "volume_serial", "filesystem", "volume_label")
            },
            "ceilings": {
                "max_output_bytes": MAX_OUTPUT_BYTES,
                "max_scratch_bytes": MAX_SCRATCH_BYTES,
                "max_combined_bytes": MAX_COMBINED_BYTES,
                "max_sample_logical_bytes": MAX_SAMPLE_LOGICAL_BYTES,
                "duckdb_memory": DUCKDB_MEMORY,
                "duckdb_threads": DUCKDB_THREADS,
            },
        }


def build_pilot_roots(
    warehouse: Path | None = None,
    *,
    run_id: str | None = None,
) -> AnalyticalPilotRoots:
    wh = (warehouse or DEFAULT_WAREHOUSE).resolve()
    rid = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pilot = wh / PILOT_NAMESPACE / rid
    return AnalyticalPilotRoots(
        warehouse_root=wh,
        pilot_root=pilot,
        parquet_root=pilot / "parquet",
        staging_root=pilot / "staging",
        scratch_root=pilot / "scratch",
        duckdb_root=pilot / "duckdb",
        manifests_root=pilot / "manifests",
        validation_root=pilot / "validation",
        reports_root=pilot / "reports",
        run_id=rid,
    )


def ensure_pilot_dirs(pilot: AnalyticalPilotRoots) -> None:
    for p in (
        pilot.pilot_root,
        pilot.parquet_root,
        pilot.staging_root,
        pilot.scratch_root,
        pilot.duckdb_root,
        pilot.manifests_root,
        pilot.validation_root,
        pilot.reports_root,
    ):
        p.mkdir(parents=True, exist_ok=True)


def build_analytical_config(
    *,
    volume_serial: int,
    drive_letter: str = "D",
    filesystem: str | None = "exFAT",
    base: StorageConfig | None = None,
) -> StorageConfig:
    """In-memory config: analytical on; collector/test/production remapping off."""
    cfg = base or load_config()
    return replace(
        cfg,
        production_bulk_writes_enabled=False,
        bulk_writes_authorized=False,
        test_bulk_writes_authorized=False,
        analytical_writes_authorized=True,
        bulk_volume_drive_letter=drive_letter.rstrip(":").upper()[:1] or "D",
        bulk_volume_serial=int(volume_serial),
        bulk_volume_filesystem=filesystem,
    )


def build_analytical_roots(
    pilot: AnalyticalPilotRoots,
    *,
    repo_root: Path = REPO_ROOT,
) -> StorageRoots:
    base = load_isolation_roots(repo_root)
    return StorageRoots(
        repo_root=base.repo_root,
        data_dir=base.data_dir,
        cache_dir=base.cache_dir,
        archive_dir=base.archive_dir,
        legacy_read_roots=base.legacy_read_roots,
        bulk_data_root=None,  # analytical session must not write bulk capture roots
        cache_write_root=None,
        scratch_root=pilot.scratch_root,
        temp_root=pilot.scratch_root,
        warehouse_root=pilot.pilot_root,  # contain writes under pilot namespace
        ops_state_root=base.ops_state_root or (repo_root / "data" / "logs" / "storage"),
        test_artifact_root=None,
    )


class AnalyticalAuthError(RuntimeError):
    def __init__(self, reason: str, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


@contextmanager
def analytical_pilot_session(
    *,
    authorize_token: str,
    warehouse: Path | None = None,
    run_id: str | None = None,
    require_serial: int | None = EXPECTED_D_SERIAL,
    create_dirs: bool = True,
) -> Iterator[AnalyticalSession]:
    """Open an invocation-scoped analytical session; restores nothing to disk policy.

    Requires explicit token. Validates D: volume identity before yielding.
    """
    if authorize_token != PILOT_TOKEN:
        raise AnalyticalAuthError(
            "analytical_token_rejected",
            expected=PILOT_TOKEN,
            note="Pass --authorize-analytical-pilot AUTHORIZE_ANALYTICAL_PILOT",
        )

    pilot = build_pilot_roots(warehouse, run_id=run_id)
    probe_path = pilot.warehouse_root if pilot.warehouse_root.exists() else Path("D:/")
    if not Path("D:/").exists():
        raise AnalyticalAuthError("d_volume_missing")

    ident = volume_identity(probe_path if probe_path.exists() else Path("D:/"))
    serial = ident.get("volume_serial")
    if serial is None:
        raise AnalyticalAuthError("volume_serial_unverifiable", identity=ident)
    if require_serial is not None and int(serial) != int(require_serial):
        raise AnalyticalAuthError(
            "volume_serial_mismatch",
            expected=require_serial,
            observed=serial,
            identity=ident,
        )

    if create_dirs:
        ensure_pilot_dirs(pilot)

    cfg = build_analytical_config(
        volume_serial=int(serial),
        drive_letter=str(ident.get("anchor") or "D")[:1],
        filesystem=ident.get("filesystem"),
    )
    roots = build_analytical_roots(pilot)
    session = AnalyticalSession(
        cfg=cfg,
        roots=roots,
        pilot=pilot,
        volume_identity=ident,
        authorized_at=_iso(),
        token_accepted=True,
    )
    try:
        yield session
    finally:
        # Invocation-scoped: session object drops; never leave collector flags on.
        # Verify in-memory cfg never enabled collector axes.
        assert session.cfg.production_bulk_writes_enabled is False
        assert session.cfg.bulk_writes_authorized is False
        assert session.cfg.test_bulk_writes_authorized is False
        # analytical flag only lived on this object; persisted policy untouched.
