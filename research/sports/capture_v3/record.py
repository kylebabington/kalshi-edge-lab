"""Prediction records for v3. Uses the frozen compute_event without editing it."""

from __future__ import annotations

import json
from pathlib import Path

from research.sports.core import sha256_json
from research.sports.live.capture import compute_event

from .config import PROTOCOL, SCHEMA


def probabilities(comp, entry, groups, ctx, cluster: str, t_pick: float, as_of: float, candles: dict) -> dict:
    return compute_event(comp, entry, groups, ctx, cluster, t_pick, as_of, candles)


def seal(rec: dict) -> dict:
    rec = json.loads(json.dumps(rec))
    rec["protocol"] = PROTOCOL
    rec["schema"] = SCHEMA
    rec["record_sha256"] = sha256_json({k: v for k, v in rec.items() if k != "record_sha256"})
    return rec


def write_record(path: Path, rec: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(seal(rec), sort_keys=True, indent=1) + "\n").encode("utf-8")
    with open(path, "xb") as handle:
        handle.write(data)
    return path
