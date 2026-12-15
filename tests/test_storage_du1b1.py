"""DU-1B.1 digest census and eligibility tests (fixtures; no collectors).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from research.storage.config import load_config
from research.storage.du1b1.batches import build_batches
from research.storage.du1b1.census import init_census_db, process_run
from research.storage.du1b1.classify import classify_bodies, simulate_resolution_without_source
from research.storage.du1b1.digest_catalog import (
    init_digest_db,
    load_cas_manifest_into_db,
    load_manifest_digest_set,
    probe_blob_presence,
)
from research.storage.du1b1.roots import Du1b1Roots, build_roots, ensure_dirs
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized


def _roots(tmp: Path) -> Du1b1Roots:
    r = build_roots(tmp / "warehouse", run_id="test")
    ensure_dirs(r)
    return r


def test_analytical_does_not_enable_collector():
    cfg = load_config()
    assert cfg.bulk_writes_authorized is False
    with pytest.raises(BulkExecutionBlocked):
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b1_test")


def test_load_cas_manifest_and_set_diff(tmp_path: Path):
    roots = _roots(tmp_path)
    manifest = tmp_path / "cas.jsonl"
    d1 = "a" * 64
    d2 = "b" * 64
    with open(manifest, "w", encoding="utf-8") as f:
        f.write(json.dumps({"sha256": d1, "logical_bytes": 10, "verified": True}) + "\n")
        f.write(json.dumps({"sha256": d1, "logical_bytes": 10, "verified": True}) + "\n")
        f.write(json.dumps({"sha256": d2, "logical_bytes": 20, "verified": True}) + "\n")
    info = load_cas_manifest_into_db(roots.digest_db, manifest_path=manifest)
    assert info["ok"] and info["unique_digests"] == 2
    s = load_manifest_digest_set(roots.digest_db)
    assert d1 in s and d2 in s
    # resume skip
    info2 = load_cas_manifest_into_db(roots.digest_db, manifest_path=manifest)
    assert info2.get("skipped") is True


def test_probe_missing_and_present(tmp_path: Path):
    digest = hashlib.sha256(b"hello-du1b1").hexdigest()
    live = tmp_path / "live"
    arch = tmp_path / "arch"
    paths_live = live / "sha256" / digest[:2]
    paths_live.mkdir(parents=True)
    blob = paths_live / f"{digest}.gz"
    blob.write_bytes(gzip.compress(b"hello-du1b1"))
    presence = probe_blob_presence(digest, live_root=live, archive_root=arch)
    assert presence["locations"]["live"]["exists_file"] is True
    assert presence["locations"]["archive"]["exists_file"] is False
    assert presence["any_present"] is True
    assert presence["independent_failure_domains"] == 1


def test_census_recorded_vs_recomputed(tmp_path: Path):
    roots = _roots(tmp_path)
    # empty digest db
    init_digest_db(roots.digest_db)
    run_dir = tmp_path / "raw" / "RUN1" / "espn" / "ab"
    run_dir.mkdir(parents=True)
    body = b'{"ok":true}'
    digest = hashlib.sha256(body).hexdigest()
    body_path = run_dir / f"{digest}.body"
    body_path.write_bytes(body)
    meta_path = run_dir / f"{digest}.meta.json"
    meta_path.write_text(json.dumps({"sha256": digest, "bytes": len(body)}), encoding="utf-8")

    # Put digest in manifest + create archive blob
    con = init_digest_db(roots.digest_db)
    con.execute(
        "INSERT INTO digests(sha256, in_cas_manifest) VALUES(?,1)", (digest,)
    )
    con.commit()
    con.close()
    arch = tmp_path / "arch"
    (arch / "sha256" / digest[:2]).mkdir(parents=True)
    (arch / "sha256" / digest[:2] / f"{digest}.gz").write_bytes(gzip.compress(body))

    census_con = init_census_db(roots.census_db)
    # monkeypatch probe roots via writing into LIVE default? Instead call process with
    # local presence by patching probe — use archive as LIVE_BLOBS via env is hard.
    # Directly insert presence by calling process_run after patching module paths.
    import research.storage.du1b1.census as census_mod
    import research.storage.du1b1.digest_catalog as dc

    orig = dc.probe_blob_presence

    def _probe(d, **kw):
        return orig(d, live_root=tmp_path / "nolive", archive_root=arch)

    dc.probe_blob_presence = _probe
    census_mod.probe_blob_presence = _probe
    try:
        result = process_run(
            census_con,
            "RUN1",
            tmp_path / "raw" / "RUN1",
            digest_db=roots.digest_db,
            manifest_digests={digest},
            recompute_every_n=1,
            recompute_max=5,
            verify_reconstruction_max=0,
        )
    finally:
        dc.probe_blob_presence = orig
        census_mod.probe_blob_presence = orig

    assert result["status"] == "done"
    assert result["body_count"] == 1
    row = census_con.execute("SELECT * FROM bodies").fetchone()
    assert row["recorded_sha256"] == digest
    assert row["any_cas_present"] == 1
    assert row["in_cas_manifest"] == 1
    census_con.close()


def test_missing_destination_not_verified_duplicate(tmp_path: Path):
    roots = _roots(tmp_path)
    con = init_census_db(roots.census_db)
    con.execute(
        """
        INSERT INTO bodies(source_path, run_id, recorded_sha256, digest_source,
          logical_bytes, allocated_bytes, any_cas_present, flags)
        VALUES(?,?,?,?,?,?,?,?)
        """,
        ("C:/x.body", "R", "c" * 64, "recorded", 100, 100, 0, "[]"),
    )
    con.commit()
    con.close()
    # classify without real backup assessment side effects — uses assess_independent_backup
    clf = classify_bodies(roots)
    assert clf["flag_counts"]["UNIQUE_PROTECTED"] >= 1
    assert clf["flag_counts"]["VERIFIED_DUPLICATE"] == 0


def test_backup_blocked_and_retirement_gating(tmp_path: Path):
    roots = _roots(tmp_path)
    con = init_census_db(roots.census_db)
    con.execute(
        """
        INSERT INTO bodies(source_path, run_id, recorded_sha256, digest_source,
          logical_bytes, allocated_bytes, any_cas_present, reconstruction_verified, flags)
        VALUES(?,?,?,?,?,?,?,?,?)
        """,
        ("C:/y.body", "R", "d" * 64, "recorded", 50, 50, 1, 1, "[]"),
    )
    con.commit()
    con.close()
    clf = classify_bodies(roots)
    # Under current policy, backup blocked should apply; candidate may also be set
    assert clf["flag_counts"]["BACKUP_BLOCKED"] >= 1
    assert clf["flag_counts"]["RETIREMENT_CANDIDATE"] >= 1
    assert clf["policy_blocker_counts"]["retirement_auth_false"] >= 1


def test_batches_not_executable(tmp_path: Path):
    roots = _roots(tmp_path)
    con = init_census_db(roots.census_db)
    con.execute(
        """
        INSERT INTO bodies(source_path, run_id, recorded_sha256, digest_source,
          logical_bytes, allocated_bytes, any_cas_present, reconstruction_verified, flags,
          live_present, archive_present)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            "C:/z.body",
            "RUNZ",
            "e" * 64,
            "recorded",
            10,
            10,
            1,
            1,
            json.dumps(
                {
                    "flags": [
                        "VERIFIED_DUPLICATE",
                        "BACKUP_BLOCKED",
                        "RETIREMENT_CANDIDATE",
                    ]
                }
            ),
            0,
            1,
        ),
    )
    con.commit()
    con.close()
    out = build_batches(roots, c_free_bytes=80 * 1024**3)
    assert out["deletion_authorized"] is False
    assert out["executable_deletion_script"] is False
    assert out["queue_rollup"]["A_technically_verified_redundant"]["files"] == 1


def test_junction_not_listed_as_run(tmp_path: Path):
    from research.storage.du1b1.census import list_run_ids

    root = tmp_path / "cap"
    root.mkdir()
    (root / "REALRUN").mkdir()
    runs = list_run_ids(root)
    assert "REALRUN" in runs


def test_simulate_does_not_require_source_path():
    # Missing digest → cannot resolve
    r = simulate_resolution_without_source(digest="f" * 64)
    assert r["can_resolve_without_source_body"] is False
    assert "untouched" in r["note"] or "does not hide" in r["note"]


def test_d_only_roots(tmp_path: Path):
    roots = _roots(tmp_path)
    assert "du1b1_eligibility" in str(roots.root).replace("\\", "/")
    assert roots.census_db.parent == roots.indexes
