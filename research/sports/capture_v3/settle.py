"""Isolated v3 settlement. Does not scan v2 journals and is not scheduled."""

from __future__ import annotations

import json
from pathlib import Path

from research.sports.core import sha256_json

from .config import PROTOCOL
from .replay import ReplayRefused, replay_receipt


def settle(record_path: Path, score_path: Path, *, evidence_meta: Path, blob_root: Path | None = None) -> dict:
    rec = json.loads(record_path.read_text(encoding="utf-8"))
    if rec.get("protocol") != PROTOCOL:
        raise RuntimeError(f"refusing to settle non-v3 record {record_path}")
    if "capture_v2" in score_path.as_posix() or "capture_v2" in record_path.as_posix():
        raise RuntimeError("v3 settlement must not write into the v2 tree")
    try:
        replayed = replay_receipt(evidence_meta, blob_root=blob_root)
    except ReplayRefused as exc:
        raise RuntimeError(f"missing or corrupt v3 evidence: {exc}") from exc
    score = {
        "protocol": PROTOCOL,
        "prediction_record": str(record_path),
        "prediction_sha256": rec.get("record_sha256"),
        "evidence_sha256": rec.get("evidence_sha256"),
        "replay_bytes": replayed["bytes"],
        "model_p": rec.get("model_p"),
    }
    score["score_sha256"] = sha256_json({k: v for k, v in score.items() if k != "score_sha256"})
    score_path.parent.mkdir(parents=True, exist_ok=True)
    with open(score_path, "xb") as handle:
        handle.write((json.dumps(score, sort_keys=True, indent=1) + "\n").encode("utf-8"))
    return score
