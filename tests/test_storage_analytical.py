"""DU-1B analytical authorization and conversion tests (fixtures; no collectors).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from research.storage import config as CFG
from research.storage.analytical_auth import (
    PILOT_TOKEN,
    AnalyticalAuthError,
    build_analytical_config,
    build_analytical_roots,
    build_pilot_roots,
)
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.intent import StorageIntent
from research.storage.resolve import StorageResolveError, resolve_write
from research.storage.roots import StorageRoots
from research.storage.temp import TEMP_DUCKDB_SPILL, temporary_directory
from research.storage.volume import VolumeProbes


def _probes(
    *,
    serial: int = 2755209020,
    anchor: str = "D:\\",
    free: int = 100 * 1024**3,
) -> VolumeProbes:
    def identity_fn(path: Path):
        return {
            "anchor": anchor,
            "volume_serial": serial,
            "volume_label": "testvol",
            "filesystem": "exFAT",
            "path": str(path),
            "probe_ok": True,
            "reason": "ok",
        }

    def disk_usage_fn(_p: str):
        return SimpleNamespace(free=free, total=free * 2, used=free)

    return VolumeProbes(
        identity_fn=identity_fn,
        disk_usage_fn=disk_usage_fn,
        writable_fn=lambda _p: True,
        resolve_fn=lambda p: Path(p).resolve(),
    )


def _session_roots(tmp: Path) -> tuple[CFG.StorageConfig, StorageRoots]:
    pilot = build_pilot_roots(tmp / "warehouse", run_id="test_run")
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
    cfg = build_analytical_config(volume_serial=2755209020, drive_letter="D")
    # Lower D reserve for unit tests
    cfg = replace(cfg, d_reserve_bytes=1024)
    roots = StorageRoots(
        repo_root=tmp,
        data_dir=tmp / "data",
        cache_dir=tmp / "data" / "cache",
        archive_dir=tmp / "archive",
        legacy_read_roots=(tmp / "data",),
        bulk_data_root=None,
        cache_write_root=None,
        scratch_root=pilot.scratch_root,
        temp_root=pilot.scratch_root,
        warehouse_root=pilot.pilot_root,
        ops_state_root=tmp / "ops",
        test_artifact_root=None,
    )
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    (tmp / "ops").mkdir(parents=True, exist_ok=True)
    return cfg, roots


def test_analytical_auth_allows_warehouse_write(tmp_path: Path):
    cfg, roots = _session_roots(tmp_path)
    probes = _probes()
    r = resolve_write(
        StorageIntent.ANALYTICAL_WRITE,
        "parquet/demo",
        roots=roots,
        cfg=cfg,
        estimated_bytes=100,
        probes=probes,
    )
    assert r.path.as_posix().find("du1b_pilot") >= 0 or "test_run" in str(r.path)
    assert "analytical" in r.reason


def test_analytical_auth_refuses_bulk_data_write(tmp_path: Path):
    cfg, roots = _session_roots(tmp_path)
    # Even with bulk root configured, analytical-only must refuse BULK_DATA_WRITE
    roots = replace(roots, bulk_data_root=tmp_path / "bulk")
    (tmp_path / "bulk").mkdir()
    with pytest.raises(StorageResolveError) as ei:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            "capture.bin",
            roots=roots,
            cfg=cfg,
            estimated_bytes=100,
            probes=_probes(),
        )
    assert ei.value.reason in (
        "analytical_auth_does_not_authorize_intent",
        "bulk_writes_not_authorized",
    )


def test_analytical_auth_refuses_archive_and_recovery(tmp_path: Path):
    cfg, roots = _session_roots(tmp_path)
    roots = replace(roots, archive_dir=tmp_path / "archive", bulk_data_root=tmp_path / "bulk")
    (tmp_path / "archive").mkdir()
    (tmp_path / "bulk").mkdir()
    for intent in (StorageIntent.ARCHIVE_WRITE, StorageIntent.RECOVERY_WRITE):
        with pytest.raises(StorageResolveError):
            resolve_write(
                intent,
                "x",
                roots=roots,
                cfg=cfg,
                estimated_bytes=10,
                probes=_probes(),
            )


def test_analytical_does_not_authorize_collector_execution(tmp_path: Path):
    cfg, _roots = _session_roots(tmp_path)
    assert cfg.analytical_writes_authorized is True
    assert cfg.bulk_writes_authorized is False
    assert cfg.production_bulk_writes_enabled is False
    with pytest.raises(BulkExecutionBlocked) as ei:
        require_bulk_execution_authorized(cfg=cfg, purpose="test")
    assert ei.value.reason == "bulk_execution_not_authorized"


def test_analytical_temp_under_scratch(tmp_path: Path):
    cfg, roots = _session_roots(tmp_path)
    with temporary_directory(
        prefix="du1b-test-",
        temp_class=TEMP_DUCKDB_SPILL,
        roots=roots,
        cfg=cfg,
        estimated_bytes=1024,
        probes=_probes(),
    ) as td:
        assert Path(td).is_relative_to(roots.scratch_root) or str(roots.scratch_root) in str(td)


def test_no_c_fallback_for_analytical(tmp_path: Path):
    cfg, roots = _session_roots(tmp_path)
    # Point warehouse at C-like path with wrong volume → refuse
    bad = tmp_path / "c_like_warehouse"
    bad.mkdir()
    roots = replace(roots, warehouse_root=bad)
    probes = _probes(anchor="C:\\", serial=999)  # mismatch serial + C anchor
    cfg = replace(cfg, bulk_volume_serial=2755209020)
    with pytest.raises(StorageResolveError):
        resolve_write(
            StorageIntent.ANALYTICAL_WRITE,
            "x",
            roots=roots,
            cfg=cfg,
            estimated_bytes=10,
            probes=probes,
        )


def test_pilot_token_required():
    from research.storage.analytical_auth import analytical_pilot_session

    with pytest.raises(AnalyticalAuthError):
        with analytical_pilot_session(authorize_token="WRONG", create_dirs=False):
            pass


def test_conversion_preserves_null_and_duplicates(tmp_path: Path):
    duckdb = pytest.importorskip("duckdb")
    from research.storage.analytical.convert import _rows_to_parquet

    rows = [
        {
            "ticker": "A",
            "model_p": None,
            "source_content_hash": "h1",
            "source_path": "p1",
            "source_record_id": "h1",
        },
        {
            "ticker": "A",
            "model_p": None,
            "source_content_hash": "h1",
            "source_path": "p1",
            "source_record_id": "h1",
        },
        {
            "ticker": "B",
            "model_p": 0.5,
            "source_content_hash": "h2",
            "source_path": "p2",
            "source_record_id": "h2",
        },
    ]
    staging = tmp_path / "out.parquet"
    spill = tmp_path / "spill"
    spill.mkdir()
    meta = _rows_to_parquet(rows, staging_parquet=staging, spill_dir=spill, compression="zstd")
    assert meta["row_count"] == 3
    con = duckdb.connect(":memory:")
    n_null = con.execute(
        f"SELECT count(*) FROM read_parquet('{staging.as_posix()}') WHERE model_p IS NULL"
    ).fetchone()[0]
    assert n_null == 2
    dup = con.execute(
        f"SELECT source_content_hash, count(*) c FROM read_parquet('{staging.as_posix()}') "
        f"GROUP BY 1 HAVING count(*)>1"
    ).fetchall()
    assert dup and dup[0][1] == 2
    con.close()


def test_incomplete_partition_not_queryable(tmp_path: Path):
    from research.storage.analytical.query import _published_parquet

    d = tmp_path / "candles"
    d.mkdir()
    (d / "x.parquet").write_bytes(b"not-real")
    assert _published_parquet(d) is None
    (d / "_SUCCESS.json").write_text("{}", encoding="utf-8")
    assert _published_parquet(d) is not None


def test_source_read_only_sample_helpers(tmp_path: Path):
    from research.storage.analytical.sample import stratified_sample

    src = tmp_path / "src"
    src.mkdir()
    f = src / "a.json"
    f.write_text('{"x":1}\n', encoding="utf-8")
    before = f.read_bytes()
    files = [f]
    stratified_sample(files, max_logical_bytes=10000, seed=1)
    assert f.read_bytes() == before
