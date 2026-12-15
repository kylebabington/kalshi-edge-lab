"""CAS-only evidence helpers for v3 ops. No .body requirement."""

from __future__ import annotations

import json
from pathlib import Path

from research.sports.capture_v3.evidence import load_response
from research.sports.core import Raw, request_key, sha256_bytes
from research.sports.live.discover import Evidence, EvidenceError
from research.storage.cas import EvidenceMissing, blob_paths, read_evidence_payload
from research.storage.write import EvidenceWriteError

from . import config as C


class CasEvidence(Evidence):
    """Evidence rooted under raw_capture_v3_cas / raw_settlement_v3_cas.

    Relies on core.Fetcher CAS-only writes for those path markers. After each
    network get, refuses any leftover .body or identity file.
    """

    def get(self, source: str, url: str, params: dict) -> Raw:
        raw = super().get(source, url, params)
        key = request_key(url, params)
        body_p = self.root / source / key[:2] / f"{key}.body"
        meta_p = self.root / source / key[:2] / f"{key}.meta.json"
        if raw.status == 200:
            if body_p.exists():
                raise EvidenceError(f"v3 CAS path wrote forbidden .body: {body_p}")
            if not meta_p.exists():
                raise EvidenceError(f"v3 CAS meta missing after fetch: {meta_p}")
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            storage = meta.get("storage") or {}
            digest = storage.get("sha256") or meta.get("sha256")
            if not digest:
                raise EvidenceError(f"v3 CAS meta lacks sha256: {meta_p}")
            paths = blob_paths(digest, absolute_blob_root=C.BLOB_ROOT)
            if paths["identity"].exists():
                raise EvidenceError(f"v3 CAS wrote forbidden identity file: {paths['identity']}")
            if storage.get("encoding") != "gzip":
                raise EvidenceError(f"v3 CAS expected gzip storage, got {storage}")
            legacy = storage.get("legacy_body") or {}
            if legacy.get("mode") not in (None, "none"):
                raise EvidenceError(f"v3 CAS unexpected legacy_body mode: {legacy}")
        return raw


class CasSavedEvidence:
    """Replay recorded requests from gzip CAS. No .body files required."""

    def __init__(self, root: Path, entries: list[dict], *, blob_root: Path | None = None):
        self.root = Path(root)
        self.entries = {e["key"]: e for e in entries}
        self.blob_root = Path(blob_root) if blob_root is not None else C.BLOB_ROOT

    def get(self, source: str, url: str, params: dict) -> Raw:
        key = request_key(url, params)
        entry = self.entries.get(key)
        if entry is None:
            raise EvidenceError(f"request not in the recorded evidence: {url} {params}")
        meta_p = self.root / source / key[:2] / f"{key}.meta.json"
        body_p = self.root / source / key[:2] / f"{key}.body"
        if not meta_p.exists():
            raise EvidenceError(f"CAS evidence meta missing (corrupt or incomplete): {meta_p}")
        try:
            body = load_response(
                meta_p,
                blob_root=self.blob_root,
                expected_sha256=entry.get("sha256"),
            )
        except (EvidenceWriteError, EvidenceMissing, FileNotFoundError, OSError, ValueError) as exc:
            raise EvidenceError(
                f"CAS evidence missing or corrupt for {key}: {exc}"
            ) from exc
        if sha256_bytes(body) != entry["sha256"]:
            raise EvidenceError(f"CAS evidence bytes changed since capture: {meta_p}")
        if body_p.exists():
            # Allowed only if identical; still prefer CAS. Presence alone is not required.
            pass
        return Raw(url, params, entry["status"], body, {"sha256": entry["sha256"]})

    def load_meta(self, source: str, key: str) -> dict:
        meta_p = self.root / source / key[:2] / f"{key}.meta.json"
        if not meta_p.exists():
            raise EvidenceError(f"CAS evidence meta missing: {meta_p}")
        try:
            return json.loads(meta_p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EvidenceError(f"CAS evidence meta corrupt: {meta_p}: {exc}") from exc

    def read_payload(self, source: str, key: str, *, expected_sha256: str | None = None) -> bytes:
        meta_p = self.root / source / key[:2] / f"{key}.meta.json"
        body_p = self.root / source / key[:2] / f"{key}.body"
        if not meta_p.exists():
            raise EvidenceError(f"CAS evidence meta missing: {meta_p}")
        try:
            return read_evidence_payload(
                body_p,
                meta_p,
                expected_sha256=expected_sha256,
                absolute_blob_root=self.blob_root,
            )
        except (EvidenceWriteError, EvidenceMissing, FileNotFoundError, OSError, ValueError) as exc:
            raise EvidenceError(f"CAS evidence missing or corrupt: {meta_p}: {exc}") from exc
