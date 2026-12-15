"""Pinned shared code that v3 prediction and capture eligibility depend on.

These files stay owned by the frozen v2 / Phase 1 / Phase 2 trees. v3 records
their binary SHA-256 and refuses to freeze or check if they change. It does
not rewrite them.
"""

from __future__ import annotations

from pathlib import Path

from research.sports.core import REPO_ROOT, sha256_file

# Material to discovery, features, probabilities, eligibility, and evidence checks.
DEPENDENCY_FILES = [
    "research/sports/live/config.py",
    "research/sports/live/sources.py",
    "research/sports/live/predict.py",
    "research/sports/live/capture.py",
    "research/sports/evaluate.py",
    "research/sports/contracts.py",
    "research/sports/engines.py",
    "research/sports/models.py",
    "research/sports/build.py",
    "research/sports/adapters.py",
    "research/sports/competitions.py",
    "research/sports/benchmark.py",
    "research/sports/phase2/config.py",
    "research/sports/phase2/folds.py",
    "research/sports/phase2/calib.py",
    "research/sports/phase2/market.py",
    "research/sports/phase2/pipeline.py",
]

V3_CODE_FILES = [
    "research/sports/capture_v3/__init__.py",
    "research/sports/capture_v3/config.py",
    "research/sports/capture_v3/deps.py",
    "research/sports/capture_v3/evidence.py",
    "research/sports/capture_v3/replay.py",
    "research/sports/capture_v3/record.py",
    "research/sports/capture_v3/settle.py",
    "research/sports/capture_v3/freeze.py",
]


def file_sha256(rel: str) -> str:
    path = REPO_ROOT / rel
    data = path.read_bytes()
    if b"\r\n" in data and rel.startswith("research/sports/capture_v3/"):
        raise RuntimeError(f"v3 source must be LF, found CRLF: {rel}")
    return sha256_file(path)


def dependency_hashes() -> dict[str, str]:
    return {rel: file_sha256(rel) for rel in DEPENDENCY_FILES}


def v3_code_hashes() -> dict[str, str]:
    return {rel: file_sha256(rel) for rel in V3_CODE_FILES}


def assert_separate_roots(capture_dir: Path, evidence_root: Path) -> None:
    from .config import V2_CAPTURE_DIR, V2_EVIDENCE_ROOT
    for path, banned in (
        (capture_dir, V2_CAPTURE_DIR),
        (evidence_root, V2_EVIDENCE_ROOT),
    ):
        resolved = path.resolve()
        root = banned.resolve()
        if resolved == root or root in resolved.parents:
            raise RuntimeError(f"v3 path overlaps frozen v2 tree: {resolved}")
