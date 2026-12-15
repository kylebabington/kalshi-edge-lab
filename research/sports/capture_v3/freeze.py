"""Deterministic LF freeze for the v3 protocol. Does not touch v2 sources."""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from datetime import datetime, timezone

from research.sports.core import REPO_ROOT

from . import config as C
from .deps import dependency_hashes, v3_code_hashes

PROTOCOL_PATH = REPO_ROOT / "research" / "sports" / "protocols" / "sports_phase2_capture_v3_cas.json"


def _combo(hashes: dict[str, str]) -> str:
    blob = "".join(hashes[k] for k in sorted(hashes)).encode("ascii")
    return hashlib.sha256(blob).hexdigest()


def build_manifest(*, frozen: bool) -> dict:
    code = v3_code_hashes()
    deps = dependency_hashes()
    return {
        "activated": False,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dependency_hashes": deps,
        "dependency_hash": _combo(deps),
        "frozen": frozen,
        "newline": "lf",
        "parent_protocol": C.PARENT_PROTOCOL,
        "phase1_protocol": C.PHASE1_PROTOCOL,
        "platform_note": f"{platform.system()} hash is binary SHA-256; CRLF in v3 sources is refused",
        "protocol": C.PROTOCOL,
        "python": sys.version.split()[0],
        "schema": C.SCHEMA,
        "storage": "gzip_cas_only",
        "v3_code_hash": _combo(code),
        "v3_code_hashes": code,
    }


def protocol_hash(manifest: dict) -> str:
    body = {k: v for k, v in manifest.items() if k not in ("created_at", "protocol_hash")}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_manifest(manifest: dict, path=PROTOCOL_PATH) -> None:
    manifest = dict(manifest)
    manifest["protocol_hash"] = protocol_hash(manifest)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, sort_keys=True, indent=1) + "\n"
    if "\r" in text:
        raise RuntimeError("refusing to write a CRLF v3 manifest")
    path.write_bytes(text.encode("utf-8"))
