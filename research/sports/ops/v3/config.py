"""Isolated paths for the disabled v3 ops candidate. Never overlaps v2 trees."""

from __future__ import annotations

from research.sports.capture_v3 import config as LIB
from research.sports.core import REPO_ROOT

# Re-export library protocol identity.
PROTOCOL = LIB.PROTOCOL
SCHEMA = LIB.SCHEMA
PARENT_PROTOCOL = LIB.PARENT_PROTOCOL
PHASE1_PROTOCOL = LIB.PHASE1_PROTOCOL

CAPTURE_DIR = REPO_ROOT / "data" / "sports" / "phase2" / "capture_v3_cas"
EVIDENCE_ROOT = REPO_ROOT / "data" / "cache" / "sports" / "raw_capture_v3_cas"
BLOB_ROOT = REPO_ROOT / "data" / "cache" / "sports" / "evidence_blobs_v3_cas"
SCORE_DIR = REPO_ROOT / "data" / "sports" / "phase2" / "capture_v3_cas_scores"
SETTLEMENT_EVIDENCE = REPO_ROOT / "data" / "cache" / "sports" / "raw_settlement_v3_cas"

LOG_DIR = REPO_ROOT / "data" / "logs" / "sports" / "v3"
STATE_PATH = LOG_DIR / "collector_state.json"
STATUS_PATH = LOG_DIR / "collector_status.json"
CYCLES_PATH = LOG_DIR / "collector_cycles.jsonl"

LIBRARY_PROTOCOL_PATH = (
    REPO_ROOT / "research" / "sports" / "protocols" / "sports_phase2_capture_v3_cas.json"
)
OPS_MANIFEST_PATH = (
    REPO_ROOT / "research" / "sports" / "protocols" / "sports_phase2_capture_v3_cas_ops.json"
)

LIBRARY_PROTOCOL_HASH = "51a19899aca0ee22567a4881ec7eb44cc1ff46f110f28d2463e9c9fc1b7b303c"

V2_CAPTURE_DIR = LIB.V2_CAPTURE_DIR
V2_EVIDENCE_ROOT = LIB.V2_EVIDENCE_ROOT
V2_SCORE_DIR = REPO_ROOT / "data" / "sports" / "phase2" / "capture_v2_scores"
