"""DU-1B.2 readiness tests (fixtures; no retirement).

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
from research.storage.du1b2.accounting import build_accounting
from research.storage.du1b2.manifests import STATUS_TECH, write_batch_manifest
from research.storage.du1b2.select import select_priority_cohort
from research.storage.du1b2.verify import verify_unique_digests
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized


def test_no_collector_authorization():
    cfg = load_config()
    with pytest.raises(BulkExecutionBlocked):
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b2_test")


def test_accounting_combined_physical_reduction():
    acc = build_accounting(
        source_allocated_c=10_000,
        source_logical=20_000,
        unique_digests=3,
        unique_cas_stored_allocated_d=2_000,
        unique_cas_stored_logical_d=1_500,
        body_count=5,
        independent_backup_extra_bytes=2_000,
        technically_verified_allocated_c=10_000,
    )
    assert acc["if_retire_verified_c_copies"]["c_recovery_bytes"] == 10_000
    assert (
        acc["if_retire_verified_c_copies"][
            "combined_physical_reduction_without_new_backup_bytes"
        ]
        == 10_000
    )
    assert (
        acc["if_retire_verified_c_copies"][
            "combined_physical_reduction_with_new_independent_backup_bytes"
        ]
        == 8_000
    )
    assert acc["if_retire_verified_c_copies"]["unique_information_change"] == 0


def test_manifest_not_eligible_under_policy(tmp_path: Path):
    sources = [
        {
            "source_path": "C:/a.body",
            "technically_verified": True,
            "source_allocated_bytes": 100,
            "expected_source_digest": "a" * 64,
        }
    ]
    meta = write_batch_manifest(
        tmp_path, batch_id="test_seed", sources=sources, batch_kind="test"
    )
    assert meta["eligible_under_current_policy"] is False
    assert meta["retirement_eligibility_status"] == STATUS_TECH
    assert meta["deletion_authorized"] is False
    assert Path(meta["manifest_jsonl_path"]).is_file()


def test_select_from_census_fixture(tmp_path: Path):
    db = tmp_path / "c.sqlite"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE bodies (
          source_path TEXT PRIMARY KEY,
          run_id TEXT,
          recorded_sha256 TEXT,
          logical_bytes INTEGER,
          allocated_bytes INTEGER,
          any_cas_present INTEGER,
          archive_present INTEGER,
          live_present INTEGER,
          reconstruction_verified INTEGER,
          inode_key TEXT,
          digest_source TEXT,
          flags TEXT
        )
        """
    )
    for i in range(5):
        con.execute(
            "INSERT INTO bodies VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"C:/r1/{i}.body",
                "RUN1",
                f"{i:064d}",
                1000,
                1000 * (i + 1),
                1,
                1,
                0,
                1 if i == 0 else None,
                f"1:{i}",
                "recorded",
                "[]",
            ),
        )
    con.commit()
    con.close()
    sel = select_priority_cohort(
        db, target_min_bytes=1000, target_max_bytes=50_000, seed_max_bytes=5000
    )
    assert sel.body_count >= 1
    assert sel.allocated_bytes > 0


def test_verify_unique_digest_reuse(tmp_path: Path):
    digest = hashlib.sha256(b"payload-du1b2").hexdigest()
    arch = tmp_path / "arch"
    (arch / "sha256" / digest[:2]).mkdir(parents=True)
    blob = arch / "sha256" / digest[:2] / f"{digest}.gz"
    blob.write_bytes(gzip.compress(b"payload-du1b2"))

    import research.storage.du1b2.verify as v

    orig_arch = v.ARCHIVE_BLOBS
    orig_live = v.LIVE_BLOBS_DEFAULT
    v.ARCHIVE_BLOBS = arch
    v.LIVE_BLOBS_DEFAULT = tmp_path / "nolive"
    try:
        db = tmp_path / "dv.sqlite"
        r1 = verify_unique_digests([digest], progress_db=db, prefer=("archive", "live"))
        assert r1["ok"] == 1
        r2 = verify_unique_digests([digest], progress_db=db, prefer=("archive", "live"))
        assert r2["ok"] == 1
        assert any(x.get("reused") for x in r2["results"])
    finally:
        v.ARCHIVE_BLOBS = orig_arch
        v.LIVE_BLOBS_DEFAULT = orig_live


def test_refs_fetcher_fallback():
    from research.storage.du1b2.refs import analyze_evidence_consumers

    r = analyze_evidence_consumers()
    assert r["fetcher_cached_uses_cas_fallback"] is True
    assert r["reference_blocked"] is False
