"""DU-1B.1 verified D: namespace and resource ceilings.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from research.storage.analytical_auth import (
    EXPECTED_D_SERIAL,
    PILOT_TOKEN,
    AnalyticalAuthError,
    analytical_pilot_session,
)
from research.storage.volume import volume_identity

DEFAULT_WAREHOUSE = Path(r"D:\kalshi-edge-lab-data\warehouse")
NAMESPACE = "du1b1_eligibility"
EXPECTED_SERIAL = EXPECTED_D_SERIAL

MAX_INDEX_BYTES = 512 * 1024**2
MAX_SCRATCH_BYTES = 512 * 1024**2
MAX_COMBINED_BYTES = 1 * 1024**3
C_OPERATING_RESERVE = 75 * 1024**3
D_RESERVE = 50 * 1024**3

ARCHIVE_CAS_MANIFEST = Path(r"D:\kalshi-archive\manifests\sports_evidence_cas_v1.jsonl")
ARCHIVE_BLOBS = Path(r"D:\kalshi-archive\sports\evidence_blobs_v1")
LIVE_BLOBS_DEFAULT = Path(r"D:\kalshi-edge-lab-data\cache\sports\evidence_blobs_v1")


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass(frozen=True)
class Du1b1Roots:
    run_id: str
    root: Path
    indexes: Path
    scratch: Path
    reports: Path
    batches: Path
    census_db: Path
    digest_db: Path

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "root": str(self.root),
            "indexes": str(self.indexes),
            "scratch": str(self.scratch),
            "reports": str(self.reports),
            "batches": str(self.batches),
            "census_db": str(self.census_db),
            "digest_db": str(self.digest_db),
        }


def build_roots(warehouse: Path | None = None, *, run_id: str | None = None) -> Du1b1Roots:
    wh = (warehouse or DEFAULT_WAREHOUSE).resolve()
    rid = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = wh / NAMESPACE / rid
    indexes = root / "indexes"
    scratch = root / "scratch"
    reports = root / "reports"
    batches = root / "batches"
    return Du1b1Roots(
        run_id=rid,
        root=root,
        indexes=indexes,
        scratch=scratch,
        reports=reports,
        batches=batches,
        census_db=indexes / "raw_body_census.sqlite",
        digest_db=indexes / "surviving_digests.sqlite",
    )


def ensure_dirs(roots: Du1b1Roots) -> None:
    for p in (roots.root, roots.indexes, roots.scratch, roots.reports, roots.batches):
        p.mkdir(parents=True, exist_ok=True)


def verify_d_volume(*, require_serial: int = EXPECTED_SERIAL) -> dict:
    ident = volume_identity(Path("D:/"))
    if not ident.get("probe_ok"):
        raise AnalyticalAuthError("d_volume_probe_failed", identity=ident)
    serial = ident.get("volume_serial")
    if serial is None or int(serial) != int(require_serial):
        raise AnalyticalAuthError(
            "volume_serial_mismatch",
            expected=require_serial,
            observed=serial,
            identity=ident,
        )
    return ident


def open_analytical_session(*, authorize_token: str, roots: Du1b1Roots):
    """Reuse DU-1B analytical auth with warehouse = this milestone root."""
    if authorize_token != PILOT_TOKEN:
        raise AnalyticalAuthError("analytical_token_rejected")
    # analytical_pilot_session creates du1b_pilot namespace; we use a thin wrapper instead
    from contextlib import contextmanager
    from research.storage.analytical_auth import (
        AnalyticalSession,
        build_analytical_config,
        build_analytical_roots,
    )

    @contextmanager
    def _session():
        ensure_dirs(roots)
        ident = verify_d_volume()
        # Point warehouse_root at milestone root so ANALYTICAL_WRITE stays contained
        from research.storage.roots import StorageRoots, load_isolation_roots
        from research.sports.core import REPO_ROOT

        base = load_isolation_roots(REPO_ROOT)
        cfg = build_analytical_config(
            volume_serial=int(ident["volume_serial"]),
            drive_letter=str(ident.get("anchor") or "D")[:1],
            filesystem=ident.get("filesystem"),
        )
        # Lower reserve for admission of small indexes is NOT done — keep 50 GiB D reserve
        storage_roots = StorageRoots(
            repo_root=base.repo_root,
            data_dir=base.data_dir,
            cache_dir=base.cache_dir,
            archive_dir=base.archive_dir,
            legacy_read_roots=base.legacy_read_roots,
            bulk_data_root=None,
            cache_write_root=None,
            scratch_root=roots.scratch,
            temp_root=roots.scratch,
            warehouse_root=roots.root,
            ops_state_root=base.ops_state_root or (REPO_ROOT / "data" / "logs" / "storage"),
            test_artifact_root=None,
        )
        # Minimal pilot-like object for convert reuse if needed
        from research.storage.analytical_auth import AnalyticalPilotRoots

        pilot = AnalyticalPilotRoots(
            warehouse_root=roots.root.parent.parent,  # warehouse/
            pilot_root=roots.root,
            parquet_root=roots.root / "parquet",
            staging_root=roots.root / "staging",
            scratch_root=roots.scratch,
            duckdb_root=roots.root / "duckdb",
            manifests_root=roots.root / "manifests",
            validation_root=roots.root / "validation",
            reports_root=roots.reports,
            run_id=roots.run_id,
        )
        for p in (
            pilot.parquet_root,
            pilot.staging_root,
            pilot.duckdb_root,
            pilot.manifests_root,
            pilot.validation_root,
        ):
            p.mkdir(parents=True, exist_ok=True)
        sess = AnalyticalSession(
            cfg=cfg,
            roots=storage_roots,
            pilot=pilot,
            volume_identity=ident,
            authorized_at=_iso(),
            token_accepted=True,
        )
        try:
            yield sess
        finally:
            assert sess.cfg.production_bulk_writes_enabled is False
            assert sess.cfg.bulk_writes_authorized is False

    return _session()
