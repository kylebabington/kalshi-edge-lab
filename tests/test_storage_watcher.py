"""Unit tests for research.storage.watcher (P14 read-only storage watcher)."""

from __future__ import annotations

import json
from pathlib import Path

from research.storage.watcher import (
    SCHEMA_CLIFF,
    SCHEMA_SAMPLE,
    StorageWatcher,
    allocated_file_bytes_64,
)


def _fake_sample(
    *,
    ts_epoch: float,
    ts_utc: str,
    c_free: int,
    pagefile: int = 40 * 1024**3,
    vhdx_alloc: int = 17 * 1024**3,
    pid_writes: dict | None = None,
) -> dict:
    return {
        "schema": SCHEMA_SAMPLE,
        "research_only": True,
        "no_bet": True,
        "ts_utc": ts_utc,
        "ts_epoch": ts_epoch,
        "volumes": {
            "C:": {"available": True, "free_bytes": c_free, "used_bytes": 100, "total_bytes": c_free + 100},
            "D:": {"available": True, "free_bytes": 300 * 1024**3, "used_bytes": 100, "total_bytes": 300 * 1024**3 + 100},
        },
        "paging": {
            "pagefile_sys": {"exists": True, "effective_physical_bytes": pagefile},
            "swapfile_sys": {"exists": True, "effective_physical_bytes": 16 * 1024**2},
            "hiberfil_sys": {"exists": True, "effective_physical_bytes": 6 * 1024**3},
            "wmi_pagefile_usage": {"ok": True},
            "memory_status": {"supported": True},
        },
        "wsl_swap": {"total_allocated_bytes": 0, "count": 0, "files": []},
        "vhdx_files": [{"path": r"C:\fake\ext4.vhdx", "effective_physical_bytes": vhdx_alloc}],
        "tracked_hot_files": {"cursor_state_vscdb": {"effective_physical_bytes": 5 * 1024**3}},
        "vss": {"used_bytes": None, "requires_elevation": True},
        "process_indicators": {"supported": True, "top_commit_processes": []},
        "kalshi_counters": {"capture_growth_journal_bytes": 1000, "pause_flag_present": True},
        "sports_tasks": {"ok": True, "tasks": {}},
        "_pid_write_map": pid_writes or {},
    }


def test_allocated_file_bytes_64_real_file(tmp_path: Path) -> None:
    p = tmp_path / "probe.bin"
    p.write_bytes(b"A" * 8192)
    alloc = allocated_file_bytes_64(p)
    assert isinstance(alloc, int)
    assert alloc >= 8192
    assert allocated_file_bytes_64(tmp_path / "does_not_exist.bin") is None


def test_cliff_detection_and_unexplained_reconciliation(tmp_path: Path) -> None:
    w = StorageWatcher(
        log_dir=tmp_path / "watcher_logs",
        cliff_window_seconds=600.0,
        cliff_threshold_bytes=1024**3,
    )
    gib = 1024**3
    s0 = _fake_sample(
        ts_epoch=1000.0,
        ts_utc="2026-12-09T20:00:00Z",
        c_free=20 * gib,
        pagefile=40 * gib,
        vhdx_alloc=17 * gib,
        pid_writes={"101": {"name": "bigwriter.exe", "write_bytes": 100 * 1024**2}},
    )
    _, cliff0 = w.record_once(sample=s0, include_events_on_cliff=False)
    assert cliff0 is None

    # Drop 3 GiB in 3 minutes: 2 GiB explained by pagefile growth, 1 GiB unexplained.
    s1 = _fake_sample(
        ts_epoch=1180.0,
        ts_utc="2026-12-09T20:03:00Z",
        c_free=17 * gib,
        pagefile=42 * gib,
        vhdx_alloc=17 * gib,
        pid_writes={"101": {"name": "bigwriter.exe", "write_bytes": 1100 * 1024**2}},
    )
    persisted, cliff1 = w.record_once(sample=s1, include_events_on_cliff=False)
    assert cliff1 is not None and cliff1.is_file()
    assert persisted["cliff_snapshot_path"] == str(cliff1)

    snap = json.loads(cliff1.read_text(encoding="utf-8"))
    assert snap["schema"] == SCHEMA_CLIFF
    attr = snap["attribution"]
    assert attr["c_free_loss_bytes"] == 3 * gib
    assert attr["accounted_tracked_growth_bytes"] == 2 * gib
    assert attr["unexplained_difference_bytes"] == 1 * gib
    assert attr["changed_allocations"]["pagefile_sys"]["delta_bytes"] == 2 * gib
    assert attr["top_process_write_deltas"][0]["name"] == "bigwriter.exe"
    assert attr["top_process_write_deltas"][0]["write_delta_bytes"] == 1000 * 1024**2

    # Next minute at the same C: free should NOT spam duplicate cliff snapshot (cooldown)
    s2 = _fake_sample(
        ts_epoch=1240.0,
        ts_utc="2026-12-09T20:04:00Z",
        c_free=17 * gib,
        pagefile=42 * gib,
        vhdx_alloc=17 * gib,
    )
    _, cliff2 = w.record_once(sample=s2, include_events_on_cliff=False)
    assert cliff2 is None


def test_restart_safety_and_log_rotation(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    gib = 1024**3
    w1 = StorageWatcher(log_dir=log_dir, max_log_bytes=500, max_rotations=2)
    s0 = _fake_sample(ts_epoch=5000.0, ts_utc="2026-12-09T21:00:00Z", c_free=25 * gib)
    w1.record_once(sample=s0, include_events_on_cliff=False)

    # New instance simulates restart: loads state.json and detects cliff against prior instance
    w2 = StorageWatcher(log_dir=log_dir, max_log_bytes=500, max_rotations=2)
    s1 = _fake_sample(ts_epoch=5060.0, ts_utc="2026-12-09T21:01:00Z", c_free=23 * gib)
    _, cliff = w2.record_once(sample=s1, include_events_on_cliff=False)
    assert cliff is not None
    assert (log_dir / "samples.1.jsonl").exists()

    s2 = _fake_sample(ts_epoch=5120.0, ts_utc="2026-12-09T21:02:00Z", c_free=23 * gib)
    w2.record_once(sample=s2, include_events_on_cliff=False)
    assert (log_dir / "samples.2.jsonl").exists()
    assert not (log_dir / "samples.3.jsonl").exists()
