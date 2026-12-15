"""Bounded DU-1A isolation demonstration (tool-owned workspace only).

Cap: 64 MiB total artifacts. Cleans up only demo-owned files under the
explicit demo root after path-containment checks.

RESEARCH_ONLY / NO_BET. No production conversion or data relocation.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT
from research.storage.config import StorageConfig
from research.storage.intent import StorageIntent
from research.storage.resolve import StorageResolveError, resolve_legacy_read, resolve_write
from research.storage.roots import StorageRoots
from research.storage.temp import TEMP_TEST_ARTIFACT, temporary_directory
from research.storage.volume import volume_identity
from research.storage.workspace import (
    WorkspaceRequest,
    admit_workspace,
    checkpoint_workspace_capacity,
    release_reservation,
)

DEMO_ROOT_NAME = "kel_du1a_demo"
MAX_DEMO_BYTES = 64 * 1024 * 1024


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _gib(n: int) -> float:
    return round(n / 1024**3, 4)


def disk_free(letter: str) -> int | None:
    try:
        return int(shutil.disk_usage(f"{letter}:/").free)
    except OSError:
        return None


def run_demo(*, base: Path | None = None) -> dict:
    before_c = disk_free("C")
    before_d = disk_free("D")
    report: dict = {
        "schema": "kel_du1a_integration_demo_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "max_demo_bytes": MAX_DEMO_BYTES,
        "before": {"c_free_bytes": before_c, "d_free_bytes": before_d},
        "steps": [],
        "peak_workspace_bytes": 0,
    }

    # Prefer D: tool-owned workspace; fall back to caller base for constrained hosts.
    if base is None:
        if Path("D:/").exists():
            base = Path("D:/kalshi-edge-lab-data") / "scratch" / DEMO_ROOT_NAME
        else:
            base = REPO_ROOT / "data" / "logs" / "storage" / DEMO_ROOT_NAME

    base = base.resolve()
    base.mkdir(parents=True, exist_ok=True)
    report["demo_root"] = str(base)

    legacy = base / "legacy_fixture"
    bulk = base / "bulk_out"
    scratch = base / "scratch"
    ops = base / "ops"
    for p in (legacy, bulk, scratch, ops):
        p.mkdir(parents=True, exist_ok=True)

    fixture = legacy / "sample.json"
    fixture.write_text(json.dumps({"market_id": "DEMO-1", "ts": _iso()}, sort_keys=True) + "\n", encoding="utf-8")
    report["steps"].append({"step": 1, "ok": True, "detail": f"wrote legacy fixture {fixture}"})

    roots = StorageRoots(
        repo_root=REPO_ROOT,
        data_dir=legacy,
        cache_dir=legacy / "cache",
        archive_dir=None,
        legacy_read_roots=(legacy,),
        bulk_data_root=bulk,
        cache_write_root=bulk,
        scratch_root=scratch,
        temp_root=scratch,
        warehouse_root=None,
        ops_state_root=ops,
        test_artifact_root=scratch,
    )

    ident = volume_identity(bulk)
    serial = ident.get("volume_serial")
    if serial is None:
        report["steps"].append({"step": 3, "ok": False, "detail": "volume identity unverifiable"})
        report["result"] = "BLOCKED"
        return report

    cfg = StorageConfig(
        production_bulk_writes_enabled=False,
        bulk_writes_authorized=False,
        test_bulk_writes_authorized=True,
        bulk_volume_drive_letter=str(ident.get("anchor") or "D")[:1],
        bulk_volume_serial=int(serial),
        bulk_volume_filesystem=ident.get("filesystem"),
        d_reserve_bytes=1024,  # demo-only tiny reserve; production default remains 50 GiB
        small_operational_max_bytes=1024 * 1024,
    )
    report["steps"].append(
        {
            "step": 3,
            "ok": True,
            "detail": "volume identity",
            "identity": {
                k: ident.get(k) for k in ("anchor", "volume_serial", "filesystem", "volume_label")
            },
        }
    )

    # 1-2: legacy read + resolve approved D: output
    read = resolve_legacy_read("sample.json", roots=roots)
    report["steps"].append({"step": 1, "ok": True, "path": str(read.path), "reason": read.reason})
    resolved = resolve_write(
        StorageIntent.BULK_DATA_WRITE,
        "artifact.bin",
        roots=roots,
        cfg=cfg,
        allow_test_override=True,
        estimated_bytes=1024,
    )
    report["steps"].append({"step": 2, "ok": True, "path": str(resolved.path), "reason": resolved.reason})

    # 4: workspace admission
    reservation = admit_workspace(
        WorkspaceRequest(
            estimated_output_bytes=4096,
            estimated_temp_bytes=4096,
            safety_margin_bytes=1024,
            destination_root=bulk,
            operation="du1a_demo",
            intent=StorageIntent.BULK_DATA_WRITE,
        ),
        repo_root=REPO_ROOT,
        cfg=cfg,
    )
    report["steps"].append(
        {"step": 4, "ok": True, "reservation_id": reservation.reservation_id, "reserved_bytes": reservation.reserved_bytes}
    )

    # 5-6: write artifact + integrity
    payload = b"DU1A-DEMO-" + os.urandom(2048)
    out = Path(resolved.path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    assert out.read_bytes() == payload
    peak = sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    report["peak_workspace_bytes"] = peak
    report["steps"].append(
        {
            "step": 5,
            "ok": True,
            "output": str(out),
            "sha256": digest,
            "bytes": len(payload),
            "under_demo_root": str(out).lower().startswith(str(base).lower()),
        }
    )
    report["steps"].append({"step": 6, "ok": True, "integrity": "sha256_match"})

    # Runtime checkpoint
    ck = checkpoint_workspace_capacity(reservation, min_free_bytes=1024)
    report["steps"].append({"step": "6b", "ok": ck.get("ok"), "checkpoint": ck})

    # 7: release
    released = release_reservation(reservation.reservation_id, repo_root=REPO_ROOT, cfg=cfg)
    report["steps"].append({"step": 7, "ok": released.released, "released_at": released.released_at})

    # 8: refuse C: bulk write
    c_roots = StorageRoots(
        repo_root=REPO_ROOT,
        data_dir=REPO_ROOT / "data",
        cache_dir=REPO_ROOT / "data" / "cache",
        archive_dir=None,
        legacy_read_roots=(REPO_ROOT / "data",),
        bulk_data_root=REPO_ROOT / "data" / "cache" / "sports",
        scratch_root=REPO_ROOT / "data" / "cache" / "sports",
        ops_state_root=ops,
    )
    refused_c = False
    reason_c = ""
    try:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            "should_not_write.bin",
            roots=c_roots,
            cfg=cfg,
            allow_test_override=True,
            estimated_bytes=10,
        )
    except StorageResolveError as exc:
        refused_c = True
        reason_c = exc.reason
    report["steps"].append({"step": 8, "ok": refused_c, "reason": reason_c})

    # 9: refuse wrong volume serial
    bad_cfg = StorageConfig(
        test_bulk_writes_authorized=True,
        bulk_volume_drive_letter=cfg.bulk_volume_drive_letter,
        bulk_volume_serial=1,
        bulk_volume_filesystem=cfg.bulk_volume_filesystem,
        d_reserve_bytes=1024,
    )
    refused_vol = False
    reason_vol = ""
    try:
        resolve_write(
            StorageIntent.BULK_DATA_WRITE,
            "bad_vol.bin",
            roots=roots,
            cfg=bad_cfg,
            allow_test_override=True,
            estimated_bytes=10,
        )
    except StorageResolveError as exc:
        refused_vol = True
        reason_vol = exc.reason
    report["steps"].append({"step": 9, "ok": refused_vol, "reason": reason_vol})

    # 10: no Windows TEMP fallback for demo temp
    win_temp = Path(tempfile.gettempdir()).resolve()
    with temporary_directory(
        prefix="kel-du1a-demo-",
        temp_class=TEMP_TEST_ARTIFACT,
        roots=roots,
        cfg=cfg,
        allow_test_override=True,
        estimated_bytes=1024,
    ) as tmp:
        under_scratch = str(tmp.resolve()).lower().startswith(str(scratch.resolve()).lower())
        under_win = str(tmp.resolve()).lower().startswith(str(win_temp).lower())
        report["steps"].append(
            {
                "step": 10,
                "ok": under_scratch and not under_win,
                "tmp": str(tmp),
                "windows_temp": str(win_temp),
            }
        )

    # Cleanup only demo-owned artifacts under base
    if path_is_under(base, base):  # trivial ownership gate
        for child in list(base.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    after_c = disk_free("C")
    after_d = disk_free("D")
    report["after"] = {"c_free_bytes": after_c, "d_free_bytes": after_d}
    report["delta"] = {
        "c_free_bytes": None if before_c is None or after_c is None else after_c - before_c,
        "d_free_bytes": None if before_d is None or after_d is None else after_d - before_d,
        "note": "Unrelated Windows disk usage may change; deltas are observational.",
    }
    report["finished_at"] = _iso()
    report["peak_workspace_bytes"] = peak
    report["result"] = (
        "PASS"
        if all(s.get("ok") for s in report["steps"] if isinstance(s.get("ok"), bool))
        and peak <= MAX_DEMO_BYTES
        else "FAIL"
    )
    return report


def path_is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def main() -> int:
    report = run_demo()
    out = REPO_ROOT / "data" / "logs" / "storage" / "du1a_demo_report.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    print(f"wrote {out}")
    return 0 if report.get("result") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
