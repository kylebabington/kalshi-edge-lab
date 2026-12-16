"""Isolated unit tests for DU-1B.3C.1 unreferenced evidence retirement readiness.

Every test runs strictly inside ``tmp_path``; zero production files are touched.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import pytest

from research.sports.core import request_key
from research.sports.live import discover as D
from research.storage.cas import write_evidence_payload
from research.storage.config import StorageConfig
from research.storage.du1b3 import PACKAGE_SCHEMA
from research.storage.du1b3.package import MANIFEST_NAME, MEMBERSHIP_NAME, sha_file
from research.storage.du1b3.physical import PhysicalIndependence
from research.storage.du1b3.retire import (
    RETIRE_AUTH_TOKEN,
    RetireProbes,
    _inode_key,
    _recompute_package_manifest_sha,
    execute_seed_retirement,
)
from research.storage.du1b3.unreferenced import (
    RETAINED_BATCH_ID,
    UNREF_PRIORITY_BATCH_ID,
    UNREF_PRIORITY_REMAINING_BATCH_ID,
    UNREF_SEED_BATCH_ID,
    ReadinessPreparationError,
    prepare_unreferenced_readiness,
)
from research.storage.du1b3_retire import main as cli_main


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fake_vol_factory(archive_dir: Path, pkg_root: Path):
    a_norm = os.path.normcase(str(archive_dir.resolve()))
    p_norm = os.path.normcase(str(pkg_root.resolve()))

    def _vol(path: Path) -> dict[str, Any]:
        pn = os.path.normcase(str(Path(path).resolve()))
        if pn.startswith(a_norm):
            return {
                "probe_ok": True,
                "anchor": "D:\\",
                "filesystem": "exFAT",
                "volume_serial": 2755209020,
                "volume_label": "maxone",
            }
        return {
            "probe_ok": True,
            "anchor": "C:\\",
            "filesystem": "NTFS",
            "volume_serial": 3932132661,
            "volume_label": "",
        }

    return _vol


def _make_probes(archive_dir: Path, pkg_root: Path) -> RetireProbes:
    vol_fn = _fake_vol_factory(archive_dir, pkg_root)
    return RetireProbes(
        physical_fn=lambda: PhysicalIndependence(
            ok=True, status="VERIFIED", reason="synthetic", c_disk={}, d_disk={}, c_volume=vol_fn(pkg_root), d_volume=vol_fn(archive_dir)
        ),
        volume_identity_fn=vol_fn,
        free_bytes_fn=lambda _p: 100 * 1024**3,
        scheduled_tasks_fn=lambda: [{"TaskName": "KalshiEdgeLab-SportsProspective", "State": "Disabled"}],
        active_processes_fn=lambda: [],
        collector_locks_fn=lambda _r: {"any_busy": False, "sports": {"held": False}, "weather": {"held": False}},
        config_fn=lambda _r: StorageConfig(
            production_bulk_writes_enabled=False,
            bulk_writes_authorized=False,
            analytical_writes_authorized=False,
            test_bulk_writes_authorized=False,
        ),
        is_reparse_fn=lambda _p: False,
    )


def _build_env(
    tmp_path: Path,
    *,
    items: list[tuple[str, str, str, bytes, bool, int]] | None = None,
    # (run_id, source, url, payload, in_seed, alloc_bytes)
    omit_membership_digests: set[str] | None = None,
    omit_dv_digests: set[str] | None = None,
    create_run_summaries: bool = True,
) -> dict[str, Any]:
    """Build synthetic DU-1B.2 parent manifests, CAS, C: backup package, and capture_v2 layout."""
    repo = tmp_path / "repo"
    ev_root = repo / "data" / "cache" / "sports" / "raw_capture_v2"
    cap_dir = repo / "data" / "sports" / "phase2" / "capture_v2"
    logs_dir = repo / "data" / "logs" / "storage"
    logs_dir.mkdir(parents=True, exist_ok=True)
    (logs_dir / "sports_capture_storage_pause.json").write_text('{"paused": true}\n', encoding="utf-8")
    (logs_dir / "source_retirement_proposal.json").write_text(
        '{"authorized_to_delete_bodies_now": false}\n', encoding="utf-8"
    )
    archive_dir = tmp_path / "archive_d"
    blobs_root = archive_dir / "sports" / "evidence_blobs_v1"
    blobs_root.mkdir(parents=True, exist_ok=True)
    art_root = tmp_path / "du1b2_art"
    (art_root / "manifests").mkdir(parents=True, exist_ok=True)
    (art_root / "indexes").mkdir(parents=True, exist_ok=True)
    pkg_root = tmp_path / "c_recovery"
    (pkg_root / "packages").mkdir(parents=True, exist_ok=True)
    (pkg_root / "cohort_manifests").mkdir(parents=True, exist_ok=True)

    if items is None:
        items = [
            ("20261030T170000000000Z", "kalshi", "https://api.example/1", b'{"a":1}' * 50, True, 4096),
            ("20261030T170000000000Z", "kalshi", "https://api.example/2", b'{"b":2}' * 60, True, 8192),
            ("20261031T170000000000Z", "espn", "https://api.example/3", b'{"c":3}' * 40, True, 4096),
            ("20261031T170000000000Z", "kalshi", "https://api.example/4", b'{"d":4}' * 80, False, 12288),
            ("20261101T170000000000Z", "espn", "https://api.example/5", b'{"e":5}' * 30, False, 4096),
        ]

    pri_rows: list[dict[str, Any]] = []
    seed_rows: list[dict[str, Any]] = []
    unique_blobs: dict[str, bytes] = {}
    records: list[dict[str, Any]] = []
    runs: set[str] = set()

    for rid, src, url, payload, in_seed, alloc in items:
        runs.add(rid)
        key = request_key(url, {})
        bp = ev_root / rid / src / key[:2] / f"{key}.body"
        mp = ev_root / rid / src / key[:2] / f"{key}.meta.json"
        bp.parent.mkdir(parents=True, exist_ok=True)
        digest = _sha(payload)
        meta = {
            "url": url,
            "params": {},
            "status": 200,
            "sha256": digest,
            "bytes": len(payload),
        }
        write_evidence_payload(bp, mp, payload, meta, write_once=False, absolute_blob_root=blobs_root, legacy_body=True)
        st = bp.lstat()
        row = {
            "source_path": str(bp),
            "run_id": rid,
            "expected_source_digest": digest,
            "verified_source_digest": digest,
            "source_logical_bytes": len(payload),
            "source_allocated_bytes": alloc,
            "inode_key": _inode_key(st),
            "technically_verified": True,
            "surviving_ok": True,
            "surviving_location": "archive",
            "surviving_encoding": "gzip",
            "source_digest_match_recorded": True,
            "destination_volume_serial": 2755209020,
            "error": None,
            "deletion_authorized": False,
            "eligible_under_current_policy": False,
        }
        pri_rows.append(row)
        if in_seed:
            seed_rows.append(row)
        unique_blobs[digest] = payload
        records.append({"run_id": rid, "source": src, "url": url, "key": key, "sha256": digest, "bytes": len(payload), "body_path": bp, "meta_path": mp})

    if create_run_summaries:
        (cap_dir / "runs").mkdir(parents=True, exist_ok=True)
        for rid in sorted(runs):
            (cap_dir / "runs" / f"{rid}.json").write_text(json.dumps({"run_id": rid, "events": []}), encoding="utf-8")

    seed_p = art_root / "manifests" / "du1b2_seed_initial.manifest.jsonl"
    pri_p = art_root / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    seed_p.write_text("\n".join(json.dumps(r, sort_keys=True) for r in seed_rows) + "\n", encoding="utf-8")
    pri_p.write_text("\n".join(json.dumps(r, sort_keys=True) for r in pri_rows) + "\n", encoding="utf-8")
    seed_sha = sha_file(seed_p)
    pri_sha = sha_file(pri_p)

    # Copy manifests into recovery package
    (pkg_root / "cohort_manifests" / "du1b2_seed_initial.manifest.jsonl").write_bytes(seed_p.read_bytes())
    (pkg_root / "cohort_manifests" / "du1b2_priority_target_20gib.manifest.jsonl").write_bytes(pri_p.read_bytes())

    # Build volume-0001.tar with gzip CAS members
    tar_path = pkg_root / "packages" / "volume-0001.tar"
    mem_rows = []
    omit_m = omit_membership_digests or set()
    with tarfile.open(tar_path, "w") as tar:
        for d in sorted(unique_blobs):
            if d in omit_m:
                continue
            gz = gzip.compress(unique_blobs[d], mtime=0)
            arc = f"cas/sha256/{d[:2]}/{d}.gz"
            ti = tarfile.TarInfo(name=arc)
            ti.size = len(gz)
            tar.addfile(ti, io.BytesIO(gz))
            mem_rows.append({"sha256": d, "arcname": arc, "encoding": "gzip", "package": "volume-0001.tar", "stored_bytes": len(gz)})
    tar_sha = sha_file(tar_path)
    Path(str(tar_path) + ".sha256").write_text(tar_sha + "\n", encoding="utf-8")
    Path(str(tar_path) + ".complete").write_text('{"ok": true}\n', encoding="utf-8")
    (pkg_root / MEMBERSHIP_NAME).write_text("\n".join(json.dumps(r) for r in mem_rows) + ("\n" if mem_rows else ""), encoding="utf-8")
    (pkg_root / "SCOPE.json").write_text('{"ok": true}\n', encoding="utf-8")
    (pkg_root / "RECOVERY.txt").write_text("ok\n", encoding="utf-8")

    bman: dict[str, Any] = {
        "schema": PACKAGE_SCHEMA,
        "complete": True,
        "recovery_validation_completed": True,
        "seed_manifest_sha256": seed_sha,
        "cohort_manifest_sha256": pri_sha,
        "packages": [{"name": "volume-0001.tar", "role": "cas", "sha256": tar_sha, "entries": len(mem_rows)}],
        "independent_verify": {"ok": True, "unique_digests_reconstructed_ok": len(mem_rows)},
    }
    bman["manifest_sha256"] = _recompute_package_manifest_sha(bman)
    (pkg_root / MANIFEST_NAME).write_text(json.dumps(bman, indent=2, sort_keys=True), encoding="utf-8")
    (pkg_root / "RECOVERY_COMPLETE.json").write_text(
        json.dumps({"manifest_sha256": bman["manifest_sha256"], "unique_digests_reconstructed_ok": len(mem_rows)}),
        encoding="utf-8",
    )

    # Build digest_verify.sqlite
    dv_path = art_root / "indexes" / "digest_verify.sqlite"
    omit_dv = omit_dv_digests or set()
    with sqlite3.connect(dv_path) as conn:
        conn.execute(
            "CREATE TABLE digest_verify (sha256 TEXT PRIMARY KEY, ok INTEGER, location TEXT, encoding TEXT, path TEXT, stored_allocated_bytes INTEGER, stored_logical_bytes INTEGER, reconstructed_bytes INTEGER, error TEXT, verified_at TEXT)"
        )
        for d in sorted(unique_blobs):
            if d in omit_dv:
                continue
            conn.execute(
                "INSERT INTO digest_verify VALUES (?, 1, 'archive', 'gzip', '', 10, 10, ?, NULL, '2026-12-15T19:00:00Z')",
                (d, len(unique_blobs[d])),
            )

    return {
        "repo": repo,
        "ev_root": ev_root,
        "cap_dir": cap_dir,
        "archive_dir": archive_dir,
        "blobs_root": blobs_root,
        "art_root": art_root,
        "pkg_root": pkg_root,
        "seed_sha": seed_sha,
        "pri_sha": pri_sha,
        "records": records,
        "vol_fn": _fake_vol_factory(archive_dir, pkg_root),
        "probes": _make_probes(archive_dir, pkg_root),
    }


def _write_accepted(cap_dir: Path, name: str, rec: dict[str, Any]) -> Path:
    p = cap_dir / "accepted" / "checkpoint" / "nba" / f"{name}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec), encoding="utf-8")
    return p


def _run_prepare(env: dict[str, Any], out_dir: Path, **kw) -> dict[str, Any]:
    return prepare_unreferenced_readiness(
        output_dir=out_dir,
        artifact_root=env["art_root"],
        package_root=env["pkg_root"],
        archive_dir=env["archive_dir"],
        repo_root=env["repo"],
        expected_seed_sha=env["seed_sha"],
        expected_priority_sha=env["pri_sha"],
        require_d_output=False,
        volume_identity_fn=env["vol_fn"],
        priority_live_sample_size=10,
        **kw,
    )


def test_deterministic_derivation_overlap_and_preflight_pass(tmp_path: Path):
    env = _build_env(tmp_path)
    r0 = env["records"][0]
    _write_accepted(
        env["cap_dir"],
        "espn_1",
        {
            "run_id": r0["run_id"],
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:1",
            "evidence": [
                {"source": r0["source"], "key": r0["key"], "url": r0["url"], "params": {}, "status": 200, "sha256": r0["sha256"], "bytes": r0["bytes"]}
            ],
            "contracts": [],
        },
    )
    # MISSED record without evidence must NOT falsely exclude the run.
    _write_accepted(env["cap_dir"], "espn_missed", {"run_id": r0["run_id"], "status": "MISSED", "competition": "nba"})

    # Snapshot pre-hashes of all source bodies (no mutation check).
    before = {r["body_path"]: _sha(r["body_path"].read_bytes()) for r in env["records"]}

    rep1 = _run_prepare(env, tmp_path / "out1", run_id="r1")
    rep2 = _run_prepare(env, tmp_path / "out2", run_id="r2")

    s1 = rep1["derived_manifests"][UNREF_SEED_BATCH_ID]
    s2 = rep2["derived_manifests"][UNREF_SEED_BATCH_ID]
    p1 = rep1["derived_manifests"][UNREF_PRIORITY_BATCH_ID]
    rem1 = rep1["derived_manifests"][UNREF_PRIORITY_REMAINING_BATCH_ID]
    ret1 = rep1["derived_manifests"][RETAINED_BATCH_ID]

    # Deterministic SHA-256 across separate runs & LF equality.
    assert s1["manifest_file_sha256"] == s2["manifest_file_sha256"]
    assert s1["manifest_file_sha256"] == s1["immutable_manifest_sha256"]
    assert sha_file(Path(s1["manifest_jsonl_path"])) == s1["manifest_file_sha256"]
    assert p1["manifest_file_sha256"] == rep2["derived_manifests"][UNREF_PRIORITY_BATCH_ID]["manifest_file_sha256"]

    # Counts & overlap accounting.
    assert s1["included_source_count"] == 2
    assert s1["excluded_source_count"] == 1
    assert s1["included_allocated_bytes"] == 8192 + 4096
    assert p1["included_source_count"] == 4
    assert rem1["included_source_count"] == 2
    assert ret1["included_source_count"] == 1
    ov = rep1["overlap_accounting"]
    assert ov["seed_is_strict_subset_of_priority"] is True
    assert ov["count_identity_seed_plus_remaining_eq_priority"] is True
    assert ov["alloc_identity_seed_plus_remaining_eq_priority"] is True
    assert ov["count_identity_priority_plus_retained_eq_parent"] is True
    assert ov["alloc_identity_priority_plus_retained_eq_parent"] is True

    # No implicit deletion authorization.
    assert s1["deletion_authorized"] is False
    assert p1["deletion_authorized"] is False
    assert rem1["deletion_authorized"] is False
    assert rep1["deletion_authorized"] is False

    # No source mutation & protected body preserved.
    after = {r["body_path"]: _sha(r["body_path"].read_bytes()) for r in env["records"]}
    assert before == after
    assert r0["body_path"].is_file()

    # Full non-destructive preflight PASS on the derived unreferenced seed!
    pf = execute_seed_retirement(
        authorize_token=RETIRE_AUTH_TOKEN,
        confirm=None,
        execute=False,
        batch_id=UNREF_SEED_BATCH_ID,
        expected_batch_id=UNREF_SEED_BATCH_ID,
        manifest_sha256=s1["manifest_file_sha256"],
        expected_manifest_sha256=s1["manifest_file_sha256"],
        package_seed_manifest_sha256=env["seed_sha"],
        package_priority_manifest_sha256=env["pri_sha"],
        manifest_path=Path(s1["manifest_jsonl_path"]),
        expected_count=2,
        artifact_root=env["art_root"],
        package_root=env["pkg_root"],
        archive_dir=env["archive_dir"],
        output_dir=tmp_path / "pf",
        repo_root=env["repo"],
        probes=env["probes"],
    )
    assert pf["overall"] == "PREFLIGHT_PASS_NO_EXECUTE", pf
    assert pf["blockers"] == []
    assert pf["retired_count"] == 0
    pf_json = json.loads(Path(pf["preflight_report_path"]).read_text(encoding="utf-8"))
    rc = pf_json["reference_compatibility"]
    # Section 9A: live protected sample passed frozen SavedEvidence & replay.check_evidence
    assert rc["protected_sample_verification"]["n"] == 1
    assert rc["protected_sample_verification"]["ok"] is True
    assert rc["protected_sample_verification"]["overlap_with_target_manifest"] == 0
    # Section 9B: simulated exclusion of unreferenced candidates passed CAS-aware readers
    assert rc["simulated_exclusion"]["read_evidence_payload_ok"] == 2
    assert rc["simulated_exclusion"]["fetcher_cached_ok"] == 2
    # And frozen SavedEvidence fails on unreferenced scratch WITHOUT false-blocking!
    assert rc["simulated_exclusion"]["saved_evidence_failed"] == 2
    assert rc["classification"] == "REFERENCE_COMPATIBLE"


def test_path_level_vs_digest_level_independence(tmp_path: Path):
    shared_payload = b'{"shared": true}' * 25
    env = _build_env(
        tmp_path,
        items=[
            ("20261030T170000000000Z", "kalshi", "https://api.example/ref_copy", shared_payload, True, 4096),
            ("20261030T170000000000Z", "kalshi", "https://api.example/unref_copy", shared_payload, True, 4096),
        ],
    )
    r_ref, r_unref = env["records"]
    assert r_ref["sha256"] == r_unref["sha256"]
    assert r_ref["body_path"] != r_unref["body_path"]

    _write_accepted(
        env["cap_dir"],
        "espn_shared",
        {
            "run_id": r_ref["run_id"],
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:s",
            "evidence": [{"source": r_ref["source"], "key": r_ref["key"], "url": r_ref["url"], "params": {}, "status": 200, "sha256": r_ref["sha256"]}],
            "contracts": [],
        },
    )
    rep = _run_prepare(env, tmp_path / "out")
    sm = rep["derived_manifests"][UNREF_SEED_BATCH_ID]
    assert sm["included_source_count"] == 1
    included_row = json.loads(Path(sm["manifest_jsonl_path"]).read_text(encoding="utf-8").strip())
    assert Path(included_row["source_path"]).resolve() == r_unref["body_path"].resolve()
    # Referenced path is retained, NOT allowed merely because identical digest exists elsewhere.
    ret_row = json.loads(Path(rep["derived_manifests"][RETAINED_BATCH_ID]["manifest_jsonl_path"]).read_text(encoding="utf-8").strip())
    assert Path(ret_row["original_source_path"]).resolve() == r_ref["body_path"].resolve()
    sd = rep["reference_scan_stats"]["shared_digest_stats"]
    assert sd["digests_shared_between_protected_and_unreferenced"] == 1
    assert sd["unreferenced_paths_sharing_digest_with_protected"] == 1


def test_dynamic_candle_redirected_root_and_snapshot_exclusion(tmp_path: Path):
    c_url, c_params = D.candle_request("KXNBA", "KXNBA-1", 1790000000)
    env = _build_env(
        tmp_path,
        items=[
            ("20261030T170000000000Z", "kalshi", "https://api.example/ok", b"ok" * 20, True, 4096),
            ("20261031T170000000000Z", "kalshi", "https://api.example/snap", b"snap" * 20, True, 4096),
            ("20261101T170000000000Z", "kalshi", "https://api.example/redir", b"redir" * 20, True, 4096),
        ],
    )
    # Manually add a 4th seed body whose key matches candle_request(KXNBA, KXNBA-1, 1790000000)
    ckey = request_key(c_url, c_params)
    r_snap = env["records"][1]
    r_redir = env["records"][2]

    # Put r_snap in prospective_review_asof snapshot
    sp = env["repo"] / "data" / "results" / "prospective_review_asof" / "sports_capture_v2" / "accepted" / "checkpoint" / "k_kxitfmatch" / "g1.json"
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(
        json.dumps({"run_id": r_snap["run_id"], "status": "WINDOW_CAPTURE", "evidence": [{"source": r_snap["source"], "key": r_snap["key"], "sha256": r_snap["sha256"]}]}),
        encoding="utf-8",
    )
    # Put r_redir via redirected evidence_root on a record with a DIFFERENT run_id
    _write_accepted(
        env["cap_dir"],
        "espn_redir",
        {
            "run_id": "20261201T000000000000Z",
            "evidence_root": str(env["ev_root"] / r_redir["run_id"]),
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:r",
            "evidence": [{"source": r_redir["source"], "key": r_redir["key"], "url": r_redir["url"], "params": {}, "status": 200, "sha256": r_redir["sha256"]}],
            "contracts": [],
        },
    )
    # Check dynamic candle_request via build_protected_reference_index directly
    from research.storage.du1b3.retire_refs import build_protected_reference_index

    candle_body = env["ev_root"] / "20261030T170000000000Z" / "kalshi" / ckey[:2] / f"{ckey}.body"
    candle_body.parent.mkdir(parents=True, exist_ok=True)
    candle_body.write_bytes(b"candle")
    _write_accepted(
        env["cap_dir"],
        "espn_candle",
        {
            "run_id": "20261030T170000000000Z",
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:c",
            "evidence": [{"source": "kalshi", "key": "0" * 64, "sha256": "0" * 64}],
            "candle_requests": [{"series": "KXNBA", "ticker": "KXNBA-1", "request_ts": 1790000000}],
            "contracts": [],
        },
    )
    idx = build_protected_reference_index(
        [{"source_path": str(candle_body), "run_id": "20261030T170000000000Z", "expected_source_digest": _sha(b"candle")}],
        repo_root=env["repo"],
    )
    assert idx["stats"]["dynamic_candle_extra_refs"] == 1
    assert len(idx["protected"]) == 1

    rep = _run_prepare(env, tmp_path / "out")
    assert rep["derived_manifests"][UNREF_SEED_BATCH_ID]["included_source_count"] == 1
    assert rep["reference_scan_stats"]["snapshot_referencing_records"] == 1
    assert rep["reference_scan_stats"]["redirected_evidence_root_refs"] == 1


def test_unresolved_run_corrupt_attempt_and_missing_meta_excluded(tmp_path: Path):
    env = _build_env(tmp_path)
    # 0-byte attempt inside run 20261030T170000000000Z -> conservatively protects that entire run (2 seed files).
    att = env["cap_dir"] / "attempts" / "20261030T170000000000Z" / "bad.json"
    att.parent.mkdir(parents=True, exist_ok=True)
    att.write_bytes(b"")
    # Missing meta.json on 3rd seed file -> excluded by live seed check.
    env["records"][2]["meta_path"].unlink()

    rep = _run_prepare(env, tmp_path / "out")
    sm = rep["derived_manifests"][UNREF_SEED_BATCH_ID]
    assert sm["included_source_count"] == 0
    assert sm["excluded_source_count"] == 3
    assert "20261030T170000000000Z" in rep["unresolved_runs"]
    assert "missing_or_unsafe_metadata" in sm["exclusion_reasons"]
    # Priority remaining (records 3 and 4) are in clean runs and unaffected.
    assert rep["derived_manifests"][UNREF_PRIORITY_REMAINING_BATCH_ID]["included_source_count"] == 2


def test_unscoped_corrupt_accepted_refused_and_parent_tamper_refused(tmp_path: Path):
    env = _build_env(tmp_path)
    # Corrupt parent SHA-256 must be refused.
    with pytest.raises(ReadinessPreparationError, match="parent seed manifest SHA-256 mismatch"):
        prepare_unreferenced_readiness(
            output_dir=tmp_path / "out_bad",
            artifact_root=env["art_root"],
            package_root=env["pkg_root"],
            archive_dir=env["archive_dir"],
            repo_root=env["repo"],
            expected_seed_sha="0" * 64,
            expected_priority_sha=env["pri_sha"],
            require_d_output=False,
            volume_identity_fn=env["vol_fn"],
        )

    # Zero-byte accepted JSON (unscoped — cannot tell run_id) must fail closed.
    bad_acc = env["cap_dir"] / "accepted" / "checkpoint" / "nba" / "zero.json"
    bad_acc.parent.mkdir(parents=True, exist_ok=True)
    bad_acc.write_bytes(b"")
    with pytest.raises(ReadinessPreparationError, match="unscoped_unresolved_capture_v2_artifacts"):
        _run_prepare(env, tmp_path / "out_zero")


def test_backup_membership_and_digest_verify_exclusion_and_cli_no_implicit_exec(tmp_path: Path):
    env_tmp = _build_env(tmp_path / "probe")
    drop_d_mem = env_tmp["records"][0]["sha256"]
    drop_d_dv = env_tmp["records"][1]["sha256"]

    env = _build_env(tmp_path / "real", omit_membership_digests={drop_d_mem}, omit_dv_digests={drop_d_dv})
    rep = _run_prepare(env, tmp_path / "out")
    sm = rep["derived_manifests"][UNREF_SEED_BATCH_ID]
    assert sm["included_source_count"] == 1
    assert "missing_independent_backup_membership" in sm["exclusion_reasons"]
    assert "missing_authoritative_cas_verification" in sm["exclusion_reasons"]

    # CLI must refuse --execute on derived manifest (no implicit retirement authorization).
    rc = cli_main(
        [
            "--authorize",
            RETIRE_AUTH_TOKEN,
            "--batch-id",
            UNREF_SEED_BATCH_ID,
            "--manifest-path",
            sm["manifest_jsonl_path"],
            "--manifest-sha256",
            sm["manifest_file_sha256"],
            "--expected-count",
            str(sm["included_source_count"]),
            "--execute",
            "--confirm",
            "DELETE",
        ]
    )
    assert rc == 2


def test_missed_protected_dependency_blocks_preflight(tmp_path: Path):
    env = _build_env(tmp_path)
    r0 = env["records"][0]
    _write_accepted(
        env["cap_dir"],
        "espn_1",
        {
            "run_id": r0["run_id"],
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:1",
            "evidence": [
                {"source": r0["source"], "key": r0["key"], "url": r0["url"], "params": {}, "status": 200, "sha256": r0["sha256"], "bytes": r0["bytes"]}
            ],
            "contracts": [],
        },
    )
    rep = _run_prepare(env, tmp_path / "out")
    s1 = rep["derived_manifests"][UNREF_SEED_BATCH_ID]

    # Now delete the protected live .body (simulating a broken protected dependency): preflight MUST block!
    r0["body_path"].unlink()
    pf = execute_seed_retirement(
        authorize_token=RETIRE_AUTH_TOKEN,
        confirm=None,
        execute=False,
        batch_id=UNREF_SEED_BATCH_ID,
        expected_batch_id=UNREF_SEED_BATCH_ID,
        manifest_sha256=s1["manifest_file_sha256"],
        expected_manifest_sha256=s1["manifest_file_sha256"],
        package_seed_manifest_sha256=env["seed_sha"],
        package_priority_manifest_sha256=env["pri_sha"],
        manifest_path=Path(s1["manifest_jsonl_path"]),
        expected_count=s1["included_source_count"],
        artifact_root=env["art_root"],
        package_root=env["pkg_root"],
        archive_dir=env["archive_dir"],
        output_dir=tmp_path / "pf",
        repo_root=env["repo"],
        probes=env["probes"],
    )
    assert pf["overall"] == "BLOCKED"
    assert "REFERENCE_BLOCKED" in pf["blockers"]


def test_shared_inode_with_protected_excluded(tmp_path: Path):
    env = _build_env(tmp_path)
    r0 = env["records"][0]
    r1 = env["records"][1]
    from research.storage.du1b3.retire_refs import build_protected_reference_index

    _write_accepted(
        env["cap_dir"],
        "espn_hl",
        {
            "run_id": r0["run_id"],
            "status": "WINDOW_CAPTURE",
            "mode": "window",
            "competition": "nba",
            "cluster": "espn:hl",
            "evidence": [{"source": r0["source"], "key": r0["key"], "sha256": r0["sha256"]}],
            "contracts": [],
        },
    )
    idx = build_protected_reference_index(
        [
            {"source_path": str(r0["body_path"]), "run_id": r0["run_id"], "expected_source_digest": r0["sha256"], "inode_key": "1:999"},
            {"source_path": str(r1["body_path"]), "run_id": r1["run_id"], "expected_source_digest": r1["sha256"], "inode_key": "1:999"},
        ],
        repo_root=env["repo"],
    )
    assert idx["stats"]["shared_inode_with_protected_added"] == 1
    assert len(idx["protected"]) == 2


def test_unrehashed_du1b2_null_included_while_false_and_live_drift_excluded(tmp_path: Path):
    env = _build_env(tmp_path)
    # Rewrite parent manifests so row 0 has source_digest_match_recorded=None (DU-1B.2 un-rehashed),
    # row 1 has source_digest_match_recorded=False (mismatch), row 2 stays True but body drifts on disk.
    for fname in ("du1b2_priority_target_20gib.manifest.jsonl", "du1b2_seed_initial.manifest.jsonl"):
        p = env["art_root"] / "manifests" / fname
        rows = [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
        for r in rows:
            if r["source_path"] == str(env["records"][0]["body_path"]):
                r["source_digest_match_recorded"] = None
                r["verified_source_digest"] = None
            elif r["source_path"] == str(env["records"][1]["body_path"]):
                r["source_digest_match_recorded"] = False
            elif r["source_path"] == str(env["records"][3]["body_path"]):
                r["source_digest_match_recorded"] = None
                r["verified_source_digest"] = None
        p.write_text("\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n", encoding="utf-8")
        (env["pkg_root"] / "cohort_manifests" / fname).write_bytes(p.read_bytes())

    new_seed_sha = sha_file(env["art_root"] / "manifests" / "du1b2_seed_initial.manifest.jsonl")
    new_pri_sha = sha_file(env["art_root"] / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl")
    bman_p = env["pkg_root"] / MANIFEST_NAME
    bman = json.loads(bman_p.read_text(encoding="utf-8"))
    bman["seed_manifest_sha256"] = new_seed_sha
    bman["cohort_manifest_sha256"] = new_pri_sha
    bman["manifest_sha256"] = _recompute_package_manifest_sha(bman)
    bman_p.write_text(json.dumps(bman, indent=2, sort_keys=True), encoding="utf-8")
    (env["pkg_root"] / "RECOVERY_COMPLETE.json").write_text(
        json.dumps({"manifest_sha256": bman["manifest_sha256"], "unique_digests_reconstructed_ok": 5}),
        encoding="utf-8",
    )
    env["seed_sha"] = new_seed_sha
    env["pri_sha"] = new_pri_sha

    # Introduce same-length live SHA-256 drift on seed row 2
    env["records"][2]["body_path"].write_bytes(b"X" * env["records"][2]["bytes"])

    rep = _run_prepare(env, tmp_path / "out")
    sm = rep["derived_manifests"][UNREF_SEED_BATCH_ID]
    assert sm["included_source_count"] == 1
    assert "source_digest_match_failed" in sm["exclusion_reasons"]
    assert "source_sha256_drift" in sm["exclusion_reasons"]
    assert rep["parent_manifests"]["du1b2_priority_target_20gib"]["source_digest_match_recorded_counts"] == {
        "false": 1,
        "null_not_yet_rehashed": 2,
        "true": 2,
    }

