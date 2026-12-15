"""v3 evidence receipts. Gzip CAS only. Never skips the caller's HTTP fetch."""

from __future__ import annotations

import json
from pathlib import Path

from research.sports.core import sha256_bytes
from research.storage.cas import read_evidence_payload, write_evidence_payload
from research.storage.write import EvidenceWriteError

from .config import BLOB_ROOT, PROTOCOL


def store_response(
    *,
    evidence_dir: Path,
    key: str,
    body: bytes,
    source: str,
    url: str,
    blob_root: Path | None = None,
) -> dict:
    """Store one already-fetched response. ``body`` must be the bytes just received."""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    body_path = evidence_dir / f"{key}.body"
    meta_path = evidence_dir / f"{key}.meta.json"
    digest = sha256_bytes(body)
    meta = {
        "protocol": PROTOCOL,
        "source": source,
        "url": url,
        "sha256": digest,
        "bytes": len(body),
    }
    storage = write_evidence_payload(
        body_path,
        meta_path,
        body,
        meta,
        write_once=True,
        absolute_blob_root=blob_root or BLOB_ROOT,
        legacy_body=False,
    )
    if body_path.exists():
        raise EvidenceWriteError(f"v3 created a forbidden body file: {body_path}")
    from research.storage.cas import blob_paths
    paths = blob_paths(digest, absolute_blob_root=blob_root or BLOB_ROOT)
    if paths["identity"].exists():
        raise EvidenceWriteError(f"v3 created a forbidden identity file: {paths['identity']}")
    if storage.get("encoding") != "gzip":
        raise EvidenceWriteError(f"v3 stored a non-gzip blob: {storage}")
    return {"sha256": digest, "meta_path": str(meta_path), "storage": storage}


def load_response(meta_path: Path, *, blob_root: Path | None = None, expected_sha256: str | None = None) -> bytes:
    meta_path = Path(meta_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("protocol") not in (None, PROTOCOL):
        raise EvidenceWriteError(f"evidence protocol {meta.get('protocol')} is not {PROTOCOL}")
    body_path = meta_path.with_name(meta_path.name.replace(".meta.json", ".body"))
    return read_evidence_payload(
        body_path,
        meta_path,
        expected_sha256=expected_sha256 or meta.get("sha256"),
        absolute_blob_root=blob_root or BLOB_ROOT,
    )
