"""Synthetic regression tests for DU-1B.3C controlled seed retirement.

All tests run strictly inside isolated ``tmp_path`` fixtures and never inspect,
modify, or delete pre-existing production data.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tarfile
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from research.sports.core import Fetcher, request_key
from research.storage.cas import archive_blobs_dir, read_evidence_payload, store_blob
from research.storage.config import StorageConfig, load_config
from research.storage.du1b3 import PACKAGE_SCHEMA, PACKAGE_VOLUME_SCHEMA, retire as retire_mod
from research.storage.du1b3.package import MANIFEST_NAME, MEMBERSHIP_NAME
from research.storage.du1b3.physical import PhysicalIndependence
from research.storage.du1b3.retire import (
    RETIRE_AUTH_TOKEN,
    RETIRE_BATCH_ID,
    RetirementLedger,
    RetireProbes,
    demonstrate_bounded_recovery,
    exclusive_retirement_lock,
    execute_seed_retirement,
    load_ledger_state,
    validate_authorization,
)
from research.storage.retire_bodies import DELETE_TOKEN, RetirementRefused


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _phys_ok() -> PhysicalIndependence:
    return PhysicalIndependence(
        status="VERIFIED",
        ok=True,
        reason="distinct_physical_disk_numbers",
        c_disk={"disk_number": 0, "bus_type": "NVMe", "disk_serial": "C0", "disk_model": "NVMe"},
        d_disk={"disk_number": 1, "bus_type": "USB", "disk_serial": "D1", "disk_model": "USB"},
        c_volume={"anchor": "C:\\", "volume_serial": 1111, "filesystem": "NTFS", "probe_ok": True},
        d_volume={"anchor": "D:\\", "volume_serial": 2222, "filesystem": "exFAT", "probe_ok": True},
    )


def _build_fixture(tmp_path: Path, *, n: int = 3, add_extra_unmanifested: bool = True) -> dict[str, Any]:
    repo = tmp_path / "repo"
    ev_root = repo / "data/cache/sports/raw_capture_v2"
    cap_dir = repo / "data/sports/phase2/capture_v2"
    (cap_dir / "accepted").mkdir(parents=True)
    (cap_dir / "attempts").mkdir(parents=True)
    pause = repo / "data/logs/storage/sports_capture_storage_pause.json"
    pause.parent.mkdir(parents=True)
    pause.write_text(json.dumps({"paused": True}), encoding="utf-8")
    proposal = repo / "data/logs/storage/source_retirement_proposal.json"
    proposal.write_text(json.dumps({"authorized_to_delete_bodies_now": False}), encoding="utf-8")

    archive_dir = tmp_path / "d_archive"
    blobs_root = archive_blobs_dir(archive_dir)
    blobs_root.mkdir(parents=True)

    run_id = "20261101T000000000000Z"
    source = "espn"
    rows: list[dict[str, Any]] = []
    bodies: list[Path] = []
    metas: list[Path] = []
    digests: list[str] = []
    blob_files: list[tuple[str, str, Path]] = []

    for i in range(n):
        url = f"https://example.test/api/item/{i}"
        params = {"i": i}
        key = request_key(url, params)
        payload = json.dumps({"item": i, "pad": "x" * (64 + i * 17)}).encode("utf-8")
        digest = _sha(payload)
        digests.append(digest)

        bp = ev_root / run_id / source / key[:2] / f"{key}.body"
        mp = ev_root / run_id / source / key[:2] / f"{key}.meta.json"
        bp.parent.mkdir(parents=True, exist_ok=True)
        bp.write_bytes(payload)
        storage = store_blob(payload, absolute_blob_root=blobs_root, location="archive")
        mp.write_text(
            json.dumps(
                {
                    "url": url,
                    "params": params,
                    "status": 200,
                    "sha256": digest,
                    "bytes": len(payload),
                    "storage": storage,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        st = bp.lstat()
        blob_path = blobs_root / storage["blob_relpath"]
        blob_files.append((digest, storage["encoding"], blob_path))
        rows.append(
            {
                "source_path": str(bp.resolve()),
                "run_id": run_id,
                "inode_key": f"{st.st_dev}:{st.st_ino}",
                "expected_source_digest": digest,
                "verified_source_digest": digest,
                "source_logical_bytes": len(payload),
                "source_allocated_bytes": len(payload),
                "surviving_ok": True,
                "surviving_location": "archive",
                "surviving_encoding": storage["encoding"],
                "surviving_path": str(blob_path),
                "technically_verified": True,
            }
        )
        bodies.append(bp)
        metas.append(mp)

    extra_body = None
    if add_extra_unmanifested:
        extra_key = "ff" * 32
        extra_body = ev_root / run_id / source / "ff" / f"{extra_key}.body"
        extra_body.parent.mkdir(parents=True, exist_ok=True)
        extra_body.write_bytes(b"DO-NOT-DELETE")

    artifact = tmp_path / "d_artifact"
    manifests_dir = artifact / "manifests"
    manifests_dir.mkdir(parents=True)
    seed_path = manifests_dir / f"{RETIRE_BATCH_ID}.manifest.jsonl"
    pri_path = manifests_dir / "du1b2_priority_target_20gib.manifest.jsonl"
    content = "\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n"
    seed_path.write_bytes(content.encode("utf-8"))
    pri_path.write_bytes(content.encode("utf-8"))
    seed_sha = _sha(seed_path.read_bytes())

    # Independent C: recovery package
    pkg_root = tmp_path / "c_recovery" / "run1"
    (pkg_root / "packages").mkdir(parents=True)
    (pkg_root / "cohort_manifests").mkdir(parents=True)
    (pkg_root / "cohort_manifests" / f"{RETIRE_BATCH_ID}.manifest.jsonl").write_bytes(seed_path.read_bytes())
    (pkg_root / "cohort_manifests" / "du1b2_priority_target_20gib.manifest.jsonl").write_bytes(pri_path.read_bytes())
    (pkg_root / "SCOPE.json").write_text("{}", encoding="utf-8")
    (pkg_root / "RECOVERY.txt").write_text("ok\n", encoding="utf-8")

    tar_path = pkg_root / "packages" / "volume-0001.tar"
    membership_lines = []
    with tarfile.open(tar_path, "w") as tar:
        seen = set()
        for digest, enc, bpath in blob_files:
            if digest in seen:
                continue
            seen.add(digest)
            suf = ".gz" if enc == "gzip" else ""
            arc = f"cas/sha256/{digest[:2]}/{digest}{suf}"
            tar.add(bpath, arcname=arc)
            membership_lines.append(
                json.dumps({"sha256": digest, "arcname": arc, "encoding": enc, "package": "volume-0001.tar"})
            )
    (pkg_root / MEMBERSHIP_NAME).write_text("\n".join(membership_lines) + "\n", encoding="utf-8")
    tar_sha = _sha(tar_path.read_bytes())
    (pkg_root / "packages" / "volume-0001.tar.sha256").write_text(tar_sha + "\n", encoding="utf-8")
    side = {
        "schema": PACKAGE_VOLUME_SCHEMA,
        "name": "volume-0001.tar",
        "sha256": tar_sha,
        "bytes": tar_path.stat().st_size,
        "entries": len(membership_lines),
        "role": "cas",
    }
    (pkg_root / "packages" / "volume-0001.tar.complete").write_text(json.dumps(side), encoding="utf-8")
    manifest: dict[str, Any] = {
        "schema": PACKAGE_SCHEMA,
        "complete": True,
        "recovery_validation_completed": True,
        "seed_manifest_sha256": seed_sha,
        "packages": [side],
    }
    m_blob = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["manifest_sha256"] = _sha(m_blob)
    (pkg_root / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    (pkg_root / "RECOVERY_COMPLETE.json").write_text(
        json.dumps({"manifest_sha256": manifest["manifest_sha256"]}), encoding="utf-8"
    )

    arch_low = str(archive_dir.resolve()).lower()
    art_low = str(artifact.resolve()).lower()

    def vol_fn(p: Path) -> dict[str, Any]:
        s = str(Path(p)).lower()
        if s.startswith(arch_low) or s.startswith(art_low):
            return {"anchor": "D:\\", "volume_serial": 2222, "filesystem": "exFAT", "probe_ok": True}
        return {"anchor": "C:\\", "volume_serial": 1111, "filesystem": "NTFS", "probe_ok": True}

    probes = RetireProbes(
        physical_fn=_phys_ok,
        volume_identity_fn=vol_fn,
        free_bytes_fn=lambda p: 100 * 1024**3,
        scheduled_tasks_fn=lambda: [
            {"TaskName": "KalshiEdgeLab-SportsProspective", "State": "Disabled"},
            {"TaskName": "KalshiEdgeLab-SportsV2Settle", "State": "Disabled"},
            {"TaskName": "KalshiEdgeLab-WeatherProspective", "State": "Disabled"},
            {"TaskName": "KalshiEdgeLab-SportsBackup", "State": "Disabled"},
        ],
        active_processes_fn=lambda: [],
        collector_locks_fn=lambda _r: {"any_busy": False, "sports": {"held": False}, "weather": {"held": False}},
        is_reparse_fn=lambda _p: False,
        allocated_bytes_fn=lambda p: p.stat().st_size,
        config_fn=lambda _r: StorageConfig(),
    )

    return {
        "repo": repo,
        "ev_root": ev_root,
        "cap_dir": cap_dir,
        "archive_dir": archive_dir,
        "artifact": artifact,
        "seed_path": seed_path,
        "seed_sha": seed_sha,
        "pkg_root": pkg_root,
        "out_dir": tmp_path / "d_out",
        "lock_path": repo / "data/logs/storage/du1b3_retirement.lock",
        "bodies": bodies,
        "metas": metas,
        "extra_body": extra_body,
        "rows": rows,
        "digests": digests,
        "probes": probes,
    }


def _run(fx: dict[str, Any], *, allow_in_test: bool = True, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = dict(
        authorize_token=RETIRE_AUTH_TOKEN,
        confirm=DELETE_TOKEN,
        execute=False,
        batch_id=RETIRE_BATCH_ID,
        manifest_sha256=fx["seed_sha"],
        expected_manifest_sha256=fx["seed_sha"],
        manifest_path=fx["seed_path"],
        expected_count=len(fx["rows"]),
        artifact_root=fx["artifact"],
        package_root=fx["pkg_root"],
        archive_dir=fx["archive_dir"],
        output_dir=fx["out_dir"],
        repo_root=fx["repo"],
        evidence_root=fx["ev_root"],
        capture_dir=fx["cap_dir"],
        lock_path=fx["lock_path"],
        expected_d_serial=2222,
        expected_c_anchor="C:\\",
        expected_c_serial=1111,
        max_sub_batch=2,
        probes=fx["probes"],
    )
    kwargs.update(overrides)
    ctx = (
        patch.object(
            retire_mod,
            "AUTHORIZED_EXECUTION_MANIFESTS",
            frozenset({(kwargs["batch_id"], str(kwargs["manifest_sha256"]).lower(), int(kwargs["expected_count"]))}),
        )
        if allow_in_test and kwargs.get("execute")
        else nullcontext()
    )
    with ctx:
        return execute_seed_retirement(**kwargs)


def test_default_non_destructive_and_exact_checksum(tmp_path: Path):
    fx = _build_fixture(tmp_path)
    res = _run(fx, execute=False, confirm=None)
    assert res["overall"] == "PREFLIGHT_PASS_NO_EXECUTE"
    assert res["preflight_decision"] == "PASS"
    assert res["retired_this_run"] == 0
    assert all(b.is_file() for b in fx["bodies"])
    assert Path(res["preflight_report_path"]).is_file()


def test_rejects_unauthorized_token_batch_sha_and_missing_confirm(tmp_path: Path):
    fx = _build_fixture(tmp_path)
    with pytest.raises(RetirementRefused, match="token_rejected"):
        _run(fx, authorize_token="WRONG")
    with pytest.raises(RetirementRefused, match="batch_id_mismatch"):
        _run(fx, batch_id="other_batch")
    with pytest.raises(RetirementRefused, match="manifest_sha256_mismatch"):
        _run(fx, manifest_sha256="0" * 64)
    with pytest.raises(RetirementRefused, match="DELETE"):
        _run(fx, execute=True, confirm="NO")
    assert all(b.is_file() for b in fx["bodies"])


def test_rejects_changed_source_digest(tmp_path: Path):
    fx = _build_fixture(tmp_path)
    orig = fx["bodies"][0].read_bytes()
    fx["bodies"][0].write_bytes(b"Z" + orig[1:])  # same length, different digest
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert "source_revalidation_failed" in res["blockers"]
    assert all(b.is_file() for b in fx["bodies"])


def test_rejects_missing_metadata(tmp_path: Path):
    fx = _build_fixture(tmp_path)
    fx["metas"][0].unlink()
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert "source_revalidation_failed" in res["blockers"]
    assert all(b.is_file() for b in fx["bodies"])


@pytest.mark.parametrize(
    "bad_rel",
    [
        "../outside.body",
        "20261101T000000000000Z/espn/aa/*.body",
        "20261101T000000000000Z/espn/aa/not_body.meta.json",
        "20261101T000000000000Z/espn/aa/not_body.txt",
    ],
)
def test_rejects_unsafe_paths_and_non_body_files(tmp_path: Path, bad_rel: str):
    fx = _build_fixture(tmp_path, n=1)
    rows = [json.loads(fx["seed_path"].read_text(encoding="utf-8"))]
    rows[0]["source_path"] = str(fx["ev_root"] / bad_rel)
    raw = (json.dumps(rows[0], sort_keys=True) + "\n").encode("utf-8")
    fx["seed_path"].write_bytes(raw)
    sha = _sha(raw)
    res = _run(fx, execute=True, manifest_sha256=sha, expected_manifest_sha256=sha)
    assert res["overall"] == "BLOCKED"
    assert "manifest_validation_failed" in res["blockers"]
    assert all(b.is_file() for b in fx["bodies"])


def test_rejects_directory_entry_and_reparse_point(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=1)
    dir_body = fx["ev_root"] / "20261101T000000000000Z/espn/aa/dir.body"
    dir_body.mkdir(parents=True)
    rows = [json.loads(fx["seed_path"].read_text(encoding="utf-8"))]
    rows[0]["source_path"] = str(dir_body)
    raw = (json.dumps(rows[0], sort_keys=True) + "\n").encode("utf-8")
    fx["seed_path"].write_bytes(raw)
    sha = _sha(raw)
    res = _run(fx, execute=True, manifest_sha256=sha, expected_manifest_sha256=sha)
    assert res["overall"] == "BLOCKED"
    assert dir_body.is_dir()

    fx2 = _build_fixture(tmp_path / "rp", n=1)
    fx2["probes"].is_reparse_fn = lambda p: p == fx2["bodies"][0]
    res2 = _run(fx2, execute=True)
    assert res2["overall"] == "BLOCKED"
    assert fx2["bodies"][0].is_file()


def test_rejects_additional_files_in_manifest(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=2)
    extra_row = {**fx["rows"][0], "source_path": str(fx["extra_body"])}
    raw = ("\n".join(json.dumps(r, sort_keys=True) for r in fx["rows"] + [extra_row]) + "\n").encode("utf-8")
    fx["seed_path"].write_bytes(raw)
    sha = _sha(raw)
    res = _run(fx, execute=True, expected_count=2, manifest_sha256=sha, expected_manifest_sha256=sha)
    assert res["overall"] == "BLOCKED"
    assert "manifest_validation_failed" in res["blockers"]
    assert fx["extra_body"].is_file()


def test_authoritative_cas_failure_blocks(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=2)
    d = fx["digests"][0]
    blob = archive_blobs_dir(fx["archive_dir"]) / "sha256" / d[:2] / f"{d}.gz"
    if not blob.exists():
        blob = archive_blobs_dir(fx["archive_dir"]) / "sha256" / d[:2] / d
    blob.unlink()
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert "authoritative_cas_revalidation_failed" in res["blockers"]
    assert all(b.is_file() for b in fx["bodies"])


def test_independent_backup_failure_blocks(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=2)
    tar_path = fx["pkg_root"] / "packages" / "volume-0001.tar"
    data = bytearray(tar_path.read_bytes())
    data[-1] ^= 0xFF
    tar_path.write_bytes(bytes(data))
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert "independent_backup_revalidation_failed" in res["blockers"]
    assert all(b.is_file() for b in fx["bodies"])


def test_wrong_physical_volume_blocks(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=1)
    res = _run(fx, execute=True, expected_d_serial=9999)
    assert res["overall"] == "BLOCKED"
    assert "authoritative_cas_revalidation_failed" in res["blockers"]

    fx2 = _build_fixture(tmp_path / "same", n=1)
    fx2["probes"].physical_fn = lambda: PhysicalIndependence(
        status="NOT_INDEPENDENT", ok=False, reason="same_physical_disk_number"
    )
    res2 = _run(fx2, execute=True)
    assert res2["overall"] == "BLOCKED"
    assert "independent_backup_revalidation_failed" in res2["blockers"]
    assert fx2["bodies"][0].is_file()


def test_collector_lock_and_concurrent_retirement_refusal(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=1)
    fx["probes"].collector_locks_fn = lambda _r: {"any_busy": True, "sports": {"held": True}, "weather": {"held": False}}
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert "collector_lock_held" in res["blockers"]

    fx2 = _build_fixture(tmp_path / "conc", n=1)
    with exclusive_retirement_lock(fx2["lock_path"], "other_run"):
        with pytest.raises(RetirementRefused, match="concurrent_retirement_lock_held"):
            _run(fx2, execute=True)
    assert fx2["bodies"][0].is_file()


def test_reference_blocked_when_capture_record_references_seed(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=2)
    row = fx["rows"][0]
    rel = Path(row["source_path"]).relative_to(fx["ev_root"])
    run_id, source, _kk, fname = rel.parts
    key = fname[:-5]
    rec = {
        "run_id": run_id,
        "status": "WINDOW_CAPTURE",
        "mode": "window",
        "competition": "ncaaf",
        "cluster": "espn_1",
        "contracts": [],
        "evidence": [{"source": source, "key": key, "sha256": row["expected_source_digest"]}],
    }
    rp = fx["cap_dir"] / "accepted/checkpoint/ncaaf/espn_1.json"
    rp.parent.mkdir(parents=True)
    rp.write_text(json.dumps(rec), encoding="utf-8")
    res = _run(fx, execute=True)
    assert res["overall"] == "BLOCKED"
    assert res["classification"] == "REFERENCE_BLOCKED"
    assert "REFERENCE_BLOCKED" in res["blockers"]
    assert res["retired_this_run"] == 0
    assert all(b.is_file() for b in fx["bodies"])


def test_full_execution_preserves_meta_extra_and_resolves_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx = _build_fixture(tmp_path, n=3)
    res = _run(fx, execute=True, max_sub_batch=2)
    assert res["overall"] == "PASS"
    assert res["retired_count"] == 3
    assert res["failed_count"] == 0
    assert res["unattempted_count"] == 0
    assert len(res["sub_batches"]) == 2
    assert all(not b.exists() for b in fx["bodies"])
    assert all(m.is_file() for m in fx["metas"])
    assert fx["extra_body"].is_file()
    assert not fx["lock_path"].exists()
    assert res["post_retirement_verification"]["ok"] is True
    assert res["recovery_demo"]["ok"] is True

    # Post-retirement Fetcher.cached and read_evidence_payload resolve from archive CAS.
    monkeypatch.setenv("KALSHI_ARCHIVE_DIR", str(fx["archive_dir"]))
    for bp, mp, d in zip(fx["bodies"], fx["metas"], fx["digests"]):
        got = read_evidence_payload(bp, mp, expected_sha256=d)
        assert _sha(got) == d
        meta = json.loads(mp.read_text(encoding="utf-8"))
        raw = Fetcher(root=fx["ev_root"] / "20261101T000000000000Z", cache_only=True).cached(
            "espn", meta["url"], meta["params"]
        )
        assert raw is not None and _sha(raw.body) == d

    # General retirement & production flags remain disabled.
    cfg = load_config(root=fx["repo"])
    assert cfg.production_bulk_writes_enabled is False
    assert cfg.bulk_writes_authorized is False
    assert cfg.analytical_writes_authorized is False
    prop = json.loads((fx["repo"] / "data/logs/storage/source_retirement_proposal.json").read_text(encoding="utf-8"))
    assert prop["authorized_to_delete_bodies_now"] is False


def test_interrupted_execution_reconcile_and_no_expansion(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=3)
    ledger_path = fx["out_dir"] / "retirement_ledger.jsonl"

    def crash_on_second(idx: int, canon: Path) -> None:
        if idx == 1:
            # Simulate unlink succeeded right before process crashed (INTENT written, no RESULT).
            os.unlink(canon)
            raise RuntimeError("simulated_power_loss")

    with pytest.raises(RuntimeError, match="simulated_power_loss"):
        _run(fx, execute=True, _inject_after_intent=crash_on_second)

    assert not fx["bodies"][0].exists()
    assert not fx["bodies"][1].exists()
    assert fx["bodies"][2].is_file()
    assert not fx["lock_path"].exists()  # released by context manager finally

    st = load_ledger_state(ledger_path, expected_manifest_id=RETIRE_BATCH_ID, expected_manifest_sha256=fx["seed_sha"])
    assert not st["problems"]

    # Resume reconciles body[1] (INTENT + absent) and retires body[2].
    res2 = _run(fx, execute=True, prior_ledger_path=ledger_path)
    assert res2["overall"] == "PASS"
    assert res2["reconciled_count"] == 1
    assert res2["retired_this_run"] == 1
    assert res2["retired_count"] == 3
    assert all(not b.exists() for b in fx["bodies"])

    # Unexplained missing file (no prior INTENT) must BLOCK.
    fx_miss = _build_fixture(tmp_path / "miss", n=2)
    fx_miss["bodies"][0].unlink()
    res_miss = _run(fx_miss, execute=True)
    assert res_miss["overall"] == "BLOCKED"
    assert "source_revalidation_failed" in res_miss["blockers"]
    assert fx_miss["bodies"][1].is_file()

    # Tampered ledger with mismatched manifest_sha256 cannot expand authorization on resume.
    fx_exp = _build_fixture(tmp_path / "exp", n=1)
    bad_ledger = fx_exp["out_dir"] / "bad.jsonl"
    RetirementLedger(bad_ledger, manifest_id=RETIRE_BATCH_ID, manifest_sha256="a" * 64).append(
        "INTENT", {"source_path": str(fx_exp["bodies"][0])}
    )
    res_exp = _run(fx_exp, execute=True, prior_ledger_path=bad_ledger)
    assert res_exp["overall"] == "BLOCKED"
    assert "prior_ledger_integrity_failed" in res_exp["blockers"]
    assert fx_exp["bodies"][0].is_file()


def test_hardlink_shared_allocation_not_overstated(tmp_path: Path):
    fx = _build_fixture(tmp_path, n=1)
    ext_link = tmp_path / "external_hardlink.body"
    os.link(fx["bodies"][0], ext_link)
    res = _run(fx, execute=False)
    assert res["overall"] == "PREFLIGHT_PASS_NO_EXECUTE"
    pf = json.loads(Path(res["preflight_report_path"]).read_text(encoding="utf-8"))
    assert pf["sources"]["hardlink_entries_nlink_gt_1"] == 1
    assert pf["sources"]["expected_reclaimable_physical_bytes"] == 0


def test_independent_backup_recovery_and_cli_ceiling(tmp_path: Path):
    from research.storage.du1b3_retire import main as cli_main

    assert cli_main(["--authorize", RETIRE_AUTH_TOKEN, "--manifest-sha256", "0" * 64]) == 2
    assert cli_main(["--authorize", RETIRE_AUTH_TOKEN, "--manifest-sha256", "0" * 64, "--expected-count", "9999"]) == 2

    fx = _build_fixture(tmp_path, n=2)
    # Missing pause flag must block
    (fx["repo"] / "data/logs/storage/sports_capture_storage_pause.json").unlink()
    res_np = _run(fx, execute=True)
    assert res_np["overall"] == "BLOCKED"
    assert "sports_storage_pause_flag_missing" in res_np["blockers"]

    # Bounded recovery demo from both D: CAS and C: recovery package
    entries = [
        {**r, "canonical_path": str(Path(r["source_path"]).resolve()), "rel_posix": Path(r["source_path"]).relative_to(fx["ev_root"]).as_posix()}
        for r in fx["rows"]
    ]
    demo = demonstrate_bounded_recovery(
        entries,
        archive_dir=fx["archive_dir"],
        package_root=fx["pkg_root"],
        scratch_dir=tmp_path / "rec_scratch",
    )
    assert demo["ok"] is True
    assert len(demo["from_d_cas"]) == 2
    assert len(demo["from_c_backup"]) == 2


def test_default_active_processes_does_not_self_match():
    from research.storage.du1b3.retire import _default_active_processes

    procs = _default_active_processes()
    assert not any(
        "Win32_Process" in str(p.get("CommandLine") or "")
        for p in procs
        if isinstance(p, dict)
    )


def test_authorization_boundary_enforced_at_cli_and_engine(tmp_path: Path):
    from research.storage import du1b3_retire as cli_mod

    seed_tuple = (
        "du1b3c1_unreferenced_seed",
        "46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0",
        863,
    )
    # CLI and engine share the exact same allowlist set, currently closed (empty)
    # after DU-1B.3C.2 completed and closed du1b3c1_unreferenced_seed.
    assert cli_mod.AUTHORIZED_EXECUTION_MANIFESTS == retire_mod.AUTHORIZED_EXECUTION_MANIFESTS
    assert retire_mod.AUTHORIZED_EXECUTION_MANIFESTS == frozenset()
    assert any(
        (c["batch_id"], c["manifest_sha256"], c["expected_count"]) == seed_tuple
        and c["status"] == "COMPLETED_AND_CLOSED"
        for c in retire_mod.COMPLETED_EXECUTION_MANIFESTS
    )

    fx = _build_fixture(tmp_path, n=2)
    dummy_manifest = str(fx["seed_path"])

    disallowed = [
        # Completed and closed DU-1B.3C.2 seed (must not remain executable fresh)
        seed_tuple,
        # Original blocked 1,234-file seed
        ("du1b2_seed_initial", "55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b", 1234),
        # Full unreferenced priority cohort
        ("du1b3c1_unreferenced_priority", "e18fa9bcf53a4ad1f161ee877b58e5eb9e546c440945abcf411ef441ec6e908e", 80719),
        # Remaining unreferenced priority cohort
        ("du1b3c1_unreferenced_priority_remaining", "a924d9b954ccf2b01c6fd2ce3d37314158820e638a5cc8e62395ca890c15d972", 79856),
        # Wrong checksum for authorized seed
        ("du1b3c1_unreferenced_seed", "0" * 64, 863),
        # Wrong file counts for authorized seed
        ("du1b3c1_unreferenced_seed", seed_tuple[1], 862),
        ("du1b3c1_unreferenced_seed", seed_tuple[1], 864),
        ("du1b3c1_unreferenced_seed", seed_tuple[1], 0),
        # Synthetic manifest not in allowlist
        (RETIRE_BATCH_ID, fx["seed_sha"], len(fx["rows"])),
    ]
    for bid, sha, cnt in disallowed:
        rc = cli_mod.main(
            [
                "--authorize",
                RETIRE_AUTH_TOKEN,
                "--batch-id",
                bid,
                "--manifest-path",
                dummy_manifest,
                "--manifest-sha256",
                sha,
                "--expected-count",
                str(cnt),
                "--execute",
                "--confirm",
                "DELETE",
            ]
        )
        assert rc == 2, f"CLI should refuse {(bid, sha, cnt)}"
        # Direct engine call passing matching expected_* MUST NOT bypass allowlist.
        with pytest.raises(RetirementRefused):
            _run(
                fx,
                allow_in_test=False,
                execute=True,
                batch_id=bid,
                expected_batch_id=bid,
                manifest_sha256=sha,
                expected_manifest_sha256=sha,
                expected_count=cnt,
            )

    # max_sub_batch > 100 refused when execute=True (CLI and direct engine).
    with pytest.raises(RetirementRefused, match="max_sub_batch_out_of_range"):
        _run(fx, execute=True, max_sub_batch=101)
    assert (
        cli_mod.main(
            [
                "--authorize",
                RETIRE_AUTH_TOKEN,
                "--batch-id",
                seed_tuple[0],
                "--manifest-path",
                dummy_manifest,
                "--manifest-sha256",
                seed_tuple[1],
                "--expected-count",
                str(seed_tuple[2]),
                "--max-sub-batch",
                "101",
                "--execute",
                "--confirm",
                "DELETE",
            ]
        )
        == 2
    )

    # Non-destructive preflight remains allowed on non-allowlisted manifests.
    pf = _run(fx, allow_in_test=False, execute=False, confirm=None)
    assert pf["overall"] == "PREFLIGHT_PASS_NO_EXECUTE"
    assert all(b.is_file() for b in fx["bodies"])

    # Exact allowlisted synthetic tuple succeeds and preserves metadata + extra body.
    ok = _run(fx, allow_in_test=True, execute=True)
    assert ok["overall"] == "PASS"
    assert ok["retired_count"] == 2
    assert ok["before_execute_free"]["c_free_bytes"] == 100 * 1024**3
    assert ok["after_execute_free"]["c_free_bytes"] == 100 * 1024**3
    assert all(not b.exists() for b in fx["bodies"])
    assert all(m.is_file() for m in fx["metas"])
    assert fx["extra_body"].is_file()

    # Non-destructive ledger inspection/re-check remains available even with empty allowlist.
    post_pf = _run(fx, allow_in_test=False, execute=False, confirm=None, prior_ledger_path=Path(ok["ledger_path"]))
    assert post_pf["overall"] == "PREFLIGHT_PASS_NO_EXECUTE"
    assert post_pf["retired_count"] == 2
    assert post_pf["unattempted_count"] == 0



