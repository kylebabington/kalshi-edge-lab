"""Isolated v3 CAS, prediction parity, and settlement tests. No production journals."""

from __future__ import annotations

import collections
import json
from pathlib import Path

import pytest

from research.sports.capture_v3 import config as V3
from research.sports.capture_v3 import deps
from research.sports.capture_v3.evidence import load_response, store_response
from research.sports.capture_v3.record import seal, write_record
from research.sports.capture_v3.replay import ReplayRefused, replay_receipt
from research.sports.capture_v3.settle import settle
from research.sports.core import NORMALIZED, PREDICTIONS, read_jsonl
from research.sports.live import predict as P
from research.sports.live.pins import live_code_hash
from research.sports import models as M
from research.sports.competitions import all_competitions
from research.sports import evaluate as EV
from research.storage.cas import blob_paths
from research.storage.write import EvidenceWriteError

FROZEN_V2 = "f0060654af3b1a38d96607c575f0d27ae8f11fa0f40c84589077a6d6c34305b1"


def test_frozen_v2_hash_unchanged():
    assert live_code_hash() == FROZEN_V2


def test_v3_paths_do_not_overlap_v2():
    deps.assert_separate_roots(V3.CAPTURE_DIR, V3.EVIDENCE_ROOT)
    assert "capture_v2" not in V3.CAPTURE_DIR.as_posix()
    assert V3.CAPTURE_DIR != V3.V2_CAPTURE_DIR


def test_v3_sources_are_lf():
    for rel in deps.V3_CODE_FILES:
        data = (deps.REPO_ROOT / rel).read_bytes()
        assert b"\r\n" not in data, rel


def test_cas_only_dedup_replay_and_corrupt(tmp_path: Path):
    blobs = tmp_path / "blobs"
    evidence = tmp_path / "run-a"
    body = b'{"markets":[{"ticker":"T"}]}' * 50
    first = store_response(evidence_dir=evidence, key="k1", body=body, source="kalshi", url="https://example.test/a", blob_root=blobs)
    second = store_response(evidence_dir=tmp_path / "run-b", key="k1", body=body, source="kalshi", url="https://example.test/a", blob_root=blobs)
    assert first["sha256"] == second["sha256"]
    assert second["storage"]["deduped"] is True
    assert not list(evidence.glob("*.body"))
    paths = blob_paths(first["sha256"], absolute_blob_root=blobs)
    assert paths["gzip"].is_file()
    assert not paths["identity"].exists()
    assert replay_receipt(Path(first["meta_path"]), blob_root=blobs)["body"] == body
    paths["gzip"].write_bytes(b"this is not gzip")
    with pytest.raises(ReplayRefused):
        replay_receipt(Path(first["meta_path"]), blob_root=blobs)


def test_interrupted_blob_write_leaves_no_partial(tmp_path: Path, monkeypatch):
    from research.storage import cas
    dest = tmp_path / "blob.gz"
    def boom(*_a, **_k):
        raise OSError("interrupted")
    monkeypatch.setattr(cas.os, "replace", boom)
    with pytest.raises(OSError):
        cas._write_blob_file(dest, b"abc")
    assert not dest.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_missing_blob_is_explicit(tmp_path: Path):
    blobs = tmp_path / "blobs"
    saved = store_response(evidence_dir=tmp_path / "ev", key="k", body=b"payload-bytes-unique", source="s", url="u", blob_root=blobs)
    blob_paths(saved["sha256"], absolute_blob_root=blobs)["gzip"].unlink()
    with pytest.raises((ReplayRefused, EvidenceWriteError, FileNotFoundError)):
        load_response(Path(saved["meta_path"]), blob_root=blobs)


def test_v3_settlement_is_isolated(tmp_path: Path):
    blobs = tmp_path / "blobs"
    saved = store_response(evidence_dir=tmp_path / "ev", key="ev1", body=b'{"ok":true}' * 20, source="kalshi", url="u", blob_root=blobs)
    rec = {
        "evidence_sha256": saved["sha256"],
        "model_p": {"T": 0.5},
        "event_id": "fixture-event",
    }
    record_path = write_record(tmp_path / "capture_v3_cas" / "accepted" / "e.json", rec)
    loaded = json.loads(record_path.read_text(encoding="utf-8"))
    assert loaded["protocol"] == V3.PROTOCOL
    score = settle(record_path, tmp_path / "scores" / "e.json", evidence_meta=Path(saved["meta_path"]), blob_root=blobs)
    assert score["prediction_sha256"] == loaded["record_sha256"]
    assert score["protocol"] == V3.PROTOCOL
    with pytest.raises(RuntimeError):
        settle(record_path, tmp_path / "capture_v2" / "scores" / "e.json", evidence_meta=Path(saved["meta_path"]), blob_root=blobs)


@pytest.mark.skipif(not (NORMALIZED / "nba" / "contracts.jsonl").exists(), reason="frozen sports data not present")
def test_prediction_parity_on_identical_inputs():
    comps = {c.key: c for c in all_competitions()[0]}
    comp = comps["nba"]
    entry = EV.load_protocol("sports_phase1_v2")["competitions"]["nba"]
    events = __import__("research.sports.live.sources", fromlist=["frozen_events"]).frozen_events(comp)
    cs = [c for c in read_jsonl(NORMALIZED / "nba" / "contracts.jsonl") if c["status"] == "ok" and M.in_test(c)][:4]
    as_of = M.ts(cs[0]["start"]) - 3600
    left, _ = P.predict_frozen(comp, entry, events, cs, as_of)
    again, _ = P.predict_frozen(comp, entry, events, cs, as_of)
    assert left == again
    sealed_v3 = seal({"model_p": left, "event_id": cs[0]["cluster"]})
    assert sealed_v3["protocol"] == V3.PROTOCOL
    assert sealed_v3["model_p"] == left
