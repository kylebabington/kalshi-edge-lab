"""Isolated paths for the unactivated CAS-native protocol.

Journals and evidence must not sit inside the v2 capture or evidence trees.
"""

from __future__ import annotations

from research.sports.core import REPO_ROOT

PROTOCOL = "sports_phase2_capture_v3_cas"
SCHEMA = "sports_phase2_capture_v3_cas_record"
PARENT_PROTOCOL = "sports_phase2_v1"
PHASE1_PROTOCOL = "sports_phase1_v2"
CAPTURE_DIR = REPO_ROOT / "data" / "sports" / "phase2" / "capture_v3_cas"
EVIDENCE_ROOT = REPO_ROOT / "data" / "cache" / "sports" / "raw_capture_v3_cas"
BLOB_ROOT = REPO_ROOT / "data" / "cache" / "sports" / "evidence_blobs_v3_cas"

V2_CAPTURE_DIR = REPO_ROOT / "data" / "sports" / "phase2" / "capture_v2"
V2_EVIDENCE_ROOT = REPO_ROOT / "data" / "cache" / "sports" / "raw_capture_v2"
