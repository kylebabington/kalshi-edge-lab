"""Replay a v3 receipt from gzip CAS. Missing or corrupt blobs fail explicitly."""

from __future__ import annotations

from pathlib import Path

from research.storage.write import EvidenceWriteError

from .evidence import load_response


class ReplayRefused(RuntimeError):
    pass


def replay_receipt(meta_path: Path, *, blob_root: Path | None = None) -> dict:
    try:
        body = load_response(meta_path, blob_root=blob_root)
    except (EvidenceWriteError, FileNotFoundError, OSError, ValueError) as exc:
        raise ReplayRefused(f"v3 replay refused for {meta_path}: {exc}") from exc
    return {"meta_path": str(meta_path), "bytes": len(body), "body": body}
