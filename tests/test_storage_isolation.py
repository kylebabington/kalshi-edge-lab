"""DU-1A storage isolation tests (fixtures only; no production collectors).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from research.storage import config as CFG
from research.storage.guard import (
    BulkExecutionBlocked,
    audit_effective_destinations,
    require_bulk_execution_authorized,
)
from research.storage.intent import StorageIntent
from research.storage.resolve import (
    LegacyConflictError,
    StorageResolveError,
    resolve_legacy_read,
    resolve_write,
)
from research.storage.roots import StorageRoots, load_isolation_roots
from research.storage.temp import (
    TEMP_RESEARCH_OUTPUT,
    TEMP_SQLITE,
    TempStorageError,
    assert_path_not_windows_temp,
    mkstemp_in_scratch,
    temporary_directory,
)
from research.storage.volume import (
    ExpectedVolume,
    VolumeProbes,
    path_under_root,
    validate_bulk_destination,
    volume_identity,
)
from research.storage.workspace import (
    WorkspaceAdmissionError,
    WorkspaceRequest,
    admit_workspace,
    annotate_orphans,
    checkpoint_workspace_capacity,
    release_reservation,
)


def _roots(tmp: Path, *, bulk: Path | None = None, scratch: Path | None = None) -> StorageRoots:
    data = tmp / "data"
    data.mkdir(parents=True, exist_ok=True)
    return StorageRoots(
        repo_root=tmp,
        data_dir=data,
        cache_dir=data / "cache",
        archive_dir=tmp / "archive",
        legacy_read_roots=(data,),
        bulk_data_root=bulk,
        cache_write_root=bulk,
        scratch_root=scratch,
        temp_root=scratch,
        warehouse_root=None,
        ops_state_root=tmp / "ops",
        test_artifact_root=scratch,
    )


def _cfg(**kwargs) -> CFG.StorageConfig:
    base = CFG.StorageConfig(
        production_bulk_writes_enabled=False,
        bulk_writes_authorized=False,
        test_bulk_writes_authorized=True,
        bulk_volume_drive_letter="X",
        bulk_volume_serial=12345,
        bulk_volume_filesystem="exFAT",
        d_reserve_bytes=1024,
        small_operational_max_bytes=1024 * 1024,
        capture_admission_reserve_bytes=20 * 1024**3,
    )
    return replace(base, **kwargs) if kwargs else base


def _probes(
    *,
    serial: int = 12345,
    anchor: str = "X:\\",
    free: int = 10 * 1024**3,
    writable: bool = True,
    filesystem: str = "exFAT",
) -> VolumeProbes:
    def identity_fn(path: Path):
        return {
            "anchor": anchor,
            "volume_serial": serial,
            "volume_label": "testvol",
            "filesystem": filesystem,
            "path": str(path),
            "probe_ok": True,
            "reason": "ok",
        }

    def disk_usage_fn(_p: str):
        return SimpleNamespace(free=free, total=free * 2, used=free)

    return VolumeProbes(
        identity_fn=identity_fn,
        disk_usage_fn=disk_usage_fn,
        writable_fn=lambda _p: writable,
        resolve_fn=lambda p: Path(p).resolve(),
    )


# ------------------------------------------------------------------ resolution


def test_legacy_c_style_data_remains_readable(tmp_path):
    roots = _roots(tmp_path)
    target = roots.data_dir / "sports" / "sample.json"
    target.parent.mkdir(parents=True)
    target.write_text('{"ok": true}\n', encoding="utf-8")
    result = resolve_legacy_read("sports/sample.json", roots=roots)
    assert result.read_only is True
    assert result.path == target.resolve()


def test_existing_d_style_legacy_root_readable(tmp_path):
    data = tmp_path / "data"
    d_data = tmp_path / "d_data"
    data.mkdir()
    d_data.mkdir()
    (d_data / "blob.bin").write_bytes(b"abc")
    roots = StorageRoots(
        repo_root=tmp_path,
        data_dir=data,
        cache_dir=data / "cache",
        archive_dir=None,
        legacy_read_roots=(data, d_data),
    )
    result = resolve_legacy_read("blob.bin", roots=roots)
    assert result.path == (d_data / "blob.bin").resolve()


def test_bulk_write_resolves_to_configured_root(tmp_path):
    bulk = tmp_path / "bulk"
    scratch = tmp_path / "scratch"
    bulk.mkdir()
    scratch.mkdir()
    roots = _roots(tmp_path, bulk=bulk, scratch=scratch)
    cfg = _cfg()
    probes = _probes()
    result = resolve_write(
        StorageIntent.BULK_DATA_WRITE,
        "out.bin",
        roots=roots,
        cfg=cfg,
        allow_test_override=True,
        estimated_bytes=10,
        probes=probes,
    )
    assert path_under_root(result.path, bulk)


def test_unconfigured_bulk_write_refused(tmp_path):
    roots = _roots(tmp_path)  # no bulk root
    cfg = _cfg()
    with pytest.raises(StorageResolveError) as exc:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            roots=roots,
            cfg=cfg,
            allow_test_override=True,
            probes=_probes(),
        )
    assert exc.value.reason in {
        "bulk_destination_root_unconfigured",
        "bulk_writes_not_authorized",
    }


def test_unauthorized_bulk_write_refused_even_with_root(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    roots = _roots(tmp_path, bulk=bulk, scratch=bulk)
    cfg = _cfg(test_bulk_writes_authorized=False, bulk_writes_authorized=False)
    with pytest.raises(StorageResolveError) as exc:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            roots=roots,
            cfg=cfg,
            allow_test_override=True,
            probes=_probes(),
        )
    assert exc.value.reason == "bulk_writes_not_authorized"


def test_bulk_write_to_c_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    roots = _roots(tmp_path, bulk=bulk, scratch=bulk)
    cfg = _cfg()
    # Probe reports C: while expected drive is X
    probes = _probes(anchor="C:\\", serial=12345)
    with pytest.raises(StorageResolveError) as exc:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            "x",
            roots=roots,
            cfg=cfg,
            allow_test_override=True,
            probes=probes,
        )
    assert exc.value.reason in {"drive_letter_mismatch", "bulk_write_to_c_refused", "approved_root_on_prohibited_c_volume"}


def test_conflicting_legacy_copies_detected(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "f.txt").write_text("one", encoding="utf-8")
    (b / "f.txt").write_text("two", encoding="utf-8")
    roots = StorageRoots(
        repo_root=tmp_path,
        data_dir=a,
        cache_dir=a / "cache",
        archive_dir=None,
        legacy_read_roots=(a, b),
    )
    with pytest.raises(LegacyConflictError):
        resolve_legacy_read("f.txt", roots=roots)


def test_identical_legacy_duplicates_ok(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "f.txt").write_text("same", encoding="utf-8")
    (b / "f.txt").write_text("same", encoding="utf-8")
    roots = StorageRoots(
        repo_root=tmp_path,
        data_dir=a,
        cache_dir=a / "cache",
        archive_dir=None,
        legacy_read_roots=(a, b),
    )
    result = resolve_legacy_read("f.txt", roots=roots)
    assert result.reason == "legacy_duplicate_identical"


# ------------------------------------------------------------------ volume failures


def test_missing_volume_identity_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    probes = VolumeProbes(
        identity_fn=lambda _p: {
            "anchor": "X:\\",
            "volume_serial": None,
            "volume_label": "maxone",
            "filesystem": "exFAT",
            "path": str(bulk),
            "probe_ok": False,
            "reason": "failed",
        },
        disk_usage_fn=lambda _p: SimpleNamespace(free=10**12, total=2 * 10**12, used=0),
        writable_fn=lambda _p: True,
    )
    v = validate_bulk_destination(
        bulk / "out",
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=1, filesystem="exFAT"),
        probes=probes,
    )
    assert v.ok is False
    assert v.reason == "volume_identity_unverifiable"


def test_incorrect_volume_serial_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    v = validate_bulk_destination(
        bulk / "out",
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=999, filesystem="exFAT"),
        probes=_probes(serial=12345),
        min_free_bytes=0,
    )
    assert v.ok is False
    assert v.reason == "volume_serial_mismatch"


def test_read_only_destination_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    v = validate_bulk_destination(
        bulk / "out",
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=12345, filesystem="exFAT"),
        probes=_probes(writable=False),
    )
    assert v.ok is False
    assert v.reason == "destination_not_writable"


def test_path_traversal_outside_root_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    outside = tmp_path / "outside" / "x"
    outside.parent.mkdir()
    v = validate_bulk_destination(
        outside,
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=12345, filesystem="exFAT"),
        probes=_probes(),
    )
    assert v.ok is False
    assert v.reason == "destination_outside_approved_roots"


def test_label_alone_insufficient(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    v = validate_bulk_destination(
        bulk,
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=None, filesystem="exFAT"),
        probes=_probes(),
    )
    assert v.ok is False
    assert v.reason == "expected_volume_serial_or_unique_id_required"


def test_insufficient_free_space_refused(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    v = validate_bulk_destination(
        bulk,
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=12345, filesystem="exFAT"),
        probes=_probes(free=100),
        min_free_bytes=10_000,
    )
    assert v.ok is False
    assert v.reason == "insufficient_free_space"


def test_junction_escape_refused(tmp_path):
    bulk = tmp_path / "bulk"
    escape = tmp_path / "escape"
    bulk.mkdir()
    escape.mkdir()
    link = bulk / "link"
    try:
        link.symlink_to(escape, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privileges on this host")

    def is_reparse(p: Path) -> bool:
        return p.resolve() == link.resolve() or p == link

    def reparse_target(p: Path):
        if p == link or p.resolve() == link.resolve():
            return escape
        return None

    probes = _probes()
    probes = VolumeProbes(
        identity_fn=probes.identity_fn,
        disk_usage_fn=probes.disk_usage_fn,
        writable_fn=probes.writable_fn,
        resolve_fn=lambda p: Path(p).resolve(),
        is_reparse_fn=is_reparse,
        reparse_target_fn=reparse_target,
    )
    v = validate_bulk_destination(
        link / "file",
        approved_roots=[bulk],
        expected=ExpectedVolume(drive_letter="X", volume_serial=12345, filesystem="exFAT"),
        probes=probes,
    )
    assert v.ok is False
    # resolve() may follow the link first (outside roots) or detect reparse escape.
    assert v.reason in {
        "junction_or_symlink_escapes_approved_roots",
        "destination_outside_approved_roots",
    }


# ------------------------------------------------------------------ admission / reservations


def test_workspace_admit_release_and_concurrent(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = _cfg(d_reserve_bytes=100)
    probes = _probes(free=10_000)
    r1 = admit_workspace(
        WorkspaceRequest(
            estimated_output_bytes=1000,
            estimated_temp_bytes=500,
            safety_margin_bytes=100,
            destination_root=dest,
            operation="job1",
        ),
        repo_root=tmp_path,
        cfg=cfg,
        free_bytes=10_000,
        probes=probes,
    )
    assert r1.released is False
    # Second job that would exceed capacity
    with pytest.raises(WorkspaceAdmissionError) as exc:
        admit_workspace(
            WorkspaceRequest(
                estimated_output_bytes=9000,
                destination_root=dest,
                operation="job2",
            ),
            repo_root=tmp_path,
            cfg=cfg,
            free_bytes=10_000,
            probes=probes,
        )
    assert exc.value.reason == "insufficient_workspace_capacity"
    release_reservation(r1.reservation_id, repo_root=tmp_path, cfg=cfg)
    r2 = admit_workspace(
        WorkspaceRequest(
            estimated_output_bytes=1000,
            destination_root=dest,
            operation="job2",
        ),
        repo_root=tmp_path,
        cfg=cfg,
        free_bytes=10_000,
        probes=probes,
    )
    assert r2.reservation_id != r1.reservation_id


def test_stale_reservation_not_auto_reclaimed(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = _cfg(d_reserve_bytes=0)
    r = admit_workspace(
        WorkspaceRequest(estimated_output_bytes=10, destination_root=dest),
        repo_root=tmp_path,
        cfg=cfg,
        free_bytes=1000,
        probes=_probes(free=1000),
    )
    # Simulate dead owner
    r.pid = -1
    r.process_start_utc = "1970-01-01T00:00:00Z"
    annotated = annotate_orphans([r])
    assert annotated[0].orphan_candidate is True
    assert annotated[0].released is False


def test_checkpoint_volume_change_aborts(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    cfg = _cfg(d_reserve_bytes=0)
    r = admit_workspace(
        WorkspaceRequest(estimated_output_bytes=10, destination_root=dest),
        repo_root=tmp_path,
        cfg=cfg,
        free_bytes=1000,
        probes=_probes(free=1000, serial=12345),
    )
    changed = _probes(free=1000, serial=99999)
    result = checkpoint_workspace_capacity(r, min_free_bytes=1, probes=changed)
    assert result["ok"] is False
    assert result["reason"] == "destination_volume_changed"


def test_c_band_does_not_block_recovery_intent_policy_note():
    from research.storage.guard import evaluate_c_storage_band

    band = evaluate_c_storage_band(10 * 1024**3)  # emergency/critical region relative to defaults
    assert "band" in band
    assert "must not block" in band["note"]


# ------------------------------------------------------------------ temporary processing


def test_scratch_temp_no_windows_temp_fallback(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    roots = _roots(tmp_path, bulk=scratch, scratch=scratch)
    cfg = _cfg()
    # Force default tempfile to a fake Windows TEMP that must not be used.
    fake_temp = tmp_path / "WindowsTemp"
    fake_temp.mkdir()
    monkeypatch.setenv("TEMP", str(fake_temp))
    monkeypatch.setenv("TMP", str(fake_temp))
    import tempfile as tf

    monkeypatch.setattr(tf, "tempdir", str(fake_temp))

    with temporary_directory(
        prefix="kel-iso-",
        temp_class=TEMP_RESEARCH_OUTPUT,
        roots=roots,
        cfg=cfg,
        allow_test_override=True,
        probes=_probes(),
        estimated_bytes=10,
    ) as d:
        assert path_under_root(d, scratch)
        assert not path_under_root(d, fake_temp)
        assert_path_not_windows_temp(d, approved_scratch=scratch)
        (d / "x.bin").write_bytes(b"ok")


def test_sqlite_sidecar_in_scratch(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    roots = _roots(tmp_path, bulk=scratch, scratch=scratch)
    cfg = _cfg()
    fd, path = mkstemp_in_scratch(
        prefix=".inv.",
        suffix=".sqlite",
        temp_class=TEMP_SQLITE,
        roots=roots,
        cfg=cfg,
        allow_test_override=True,
        estimated_bytes=10,
        probes=_probes(),
    )
    os.close(fd)
    assert path_under_root(path, scratch)
    path.unlink(missing_ok=True)


def test_guard_blocks_legacy_c_destinations(tmp_path):
    cfg = _cfg(test_bulk_writes_authorized=False, bulk_writes_authorized=False)
    with pytest.raises(BulkExecutionBlocked) as exc:
        require_bulk_execution_authorized(
            repo_root=tmp_path,
            cfg=cfg,
            destinations=[tmp_path / "data" / "cache" / "sports" / "raw_capture_v2"],
            purpose="test",
        )
    assert exc.value.reason == "bulk_execution_not_authorized"


def test_small_operational_write_size_limit(tmp_path):
    roots = _roots(tmp_path)
    cfg = _cfg(small_operational_max_bytes=100)
    with pytest.raises(StorageResolveError) as exc:
        resolve_write(
            StorageIntent.SMALL_OPERATIONAL_WRITE,
            "status.json",
            roots=roots,
            cfg=cfg,
            estimated_bytes=10_000,
        )
    assert exc.value.reason == "small_operational_write_exceeds_limit"


def test_live_volume_identity_probe_when_d_present():
    """Bounded live probe — skip if D: unavailable."""
    d = Path("D:/")
    if not d.exists():
        pytest.skip("D: not available")
    ident = volume_identity(d)
    assert ident.get("probe_ok") is True
    assert ident.get("volume_serial") is not None
    # Label alone must never be treated as sufficient in validate_bulk_destination
    v = validate_bulk_destination(
        d,
        approved_roots=[d],
        expected=ExpectedVolume(drive_letter="D", volume_serial=None),
    )
    assert v.ok is False
