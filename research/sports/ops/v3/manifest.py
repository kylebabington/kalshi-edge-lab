"""Ops candidate manifest: complete behavior-changing dependency closure.

Distinct from the library-only sports_phase2_capture_v3_cas.json candidate.
Library hash must remain 51a19899aca0ee22567a4881ec7eb44cc1ff46f110f28d2463e9c9fc1b7b303c.
"""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path

from research.sports.capture_v3.deps import DEPENDENCY_FILES, V3_CODE_FILES
from research.sports.core import REPO_ROOT, sha256_file

from . import config as C

LIBRARY_CANDIDATE_NOTE = (
    "Library-only candidate (sports_phase2_capture_v3_cas.json) freezes the eight "
    "capture_v3 modules plus shared prediction/eligibility deps. This ops candidate "
    "additionally pins the disabled ops/v3 scheduler stack, collector_v3, core Fetcher "
    "CAS-only path behavior, live discover/pins/replay used at capture time, and ops "
    "gate/lock/http orchestration. activated remains false; production stays on v2."
)

OPS_CODE_FILES = [
    "research/sports/ops/v3/__init__.py",
    "research/sports/ops/v3/config.py",
    "research/sports/ops/v3/manifest.py",
    "research/sports/ops/v3/pins.py",
    "research/sports/ops/v3/evidence_io.py",
    "research/sports/ops/v3/capture.py",
    "research/sports/ops/v3/settle.py",
    "research/sports/ops/collector_v3.py",
]

# Modules capture/settle orchestration imports that affect timing, eligibility,
# prediction, evidence, or settlement beyond the library DEPENDENCY_FILES set.
OPS_EXTRA_DEPS = [
    "research/sports/core.py",
    "research/sports/live/discover.py",
    "research/sports/live/pins.py",
    "research/sports/live/replay.py",
    "research/sports/ops/gate.py",
    "research/sports/ops/lock.py",
    "research/sports/ops/http.py",
    "research/sports/scoring/settle.py",
    "research/storage/cas.py",
    "research/storage/write.py",
    "research/storage/growth.py",
]


def ops_code_files() -> list[str]:
    return list(OPS_CODE_FILES)


def dependency_files() -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for rel in list(V3_CODE_FILES) + list(DEPENDENCY_FILES) + list(OPS_EXTRA_DEPS):
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def file_sha256(rel: str) -> str:
    path = REPO_ROOT / rel
    data = path.read_bytes()
    if b"\r\n" in data and (
        rel.startswith("research/sports/ops/v3/")
        or rel.startswith("research/sports/capture_v3/")
        or rel == "research/sports/ops/collector_v3.py"
    ):
        raise RuntimeError(f"v3/ops source must be LF, found CRLF: {rel}")
    return sha256_file(path)


def _combo(hashes: dict[str, str]) -> str:
    blob = "".join(hashes[k] for k in sorted(hashes)).encode("ascii")
    return hashlib.sha256(blob).hexdigest()


def protocol_hash(manifest: dict) -> str:
    body = {
        k: v
        for k, v in manifest.items()
        if k not in ("created_at", "protocol_hash", "ops_candidate_protocol_hash")
    }
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _library_protocol_hash() -> str:
    """Return the library candidate protocol_hash field (not the whole-file digest)."""
    from research.sports.capture_v3.freeze import protocol_hash as lib_protocol_hash

    body = json.loads(C.LIBRARY_PROTOCOL_PATH.read_text(encoding="utf-8"))
    recomputed = lib_protocol_hash(body)
    stored = body.get("protocol_hash")
    if stored != recomputed:
        raise RuntimeError(
            f"library protocol_hash field {stored} != recomputed {recomputed}"
        )
    return stored


def build_ops_manifest() -> dict:
    ops = {rel: file_sha256(rel) for rel in ops_code_files()}
    deps = {rel: file_sha256(rel) for rel in dependency_files()}
    library_hash = _library_protocol_hash()
    if library_hash != C.LIBRARY_PROTOCOL_HASH:
        raise RuntimeError(
            f"library protocol hash drifted: {library_hash} != {C.LIBRARY_PROTOCOL_HASH}"
        )
    return {
        "activated": False,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dependency_hash": _combo(deps),
        "dependency_hashes": deps,
        "frozen": True,
        "library_candidate_note": LIBRARY_CANDIDATE_NOTE,
        "library_candidate_protocol_hash": C.LIBRARY_PROTOCOL_HASH,
        "library_protocol_hash": library_hash,
        "newline": "lf",
        "ops_code_hash": _combo(ops),
        "ops_code_hashes": ops,
        "parent_protocol": C.PARENT_PROTOCOL,
        "phase1_protocol": C.PHASE1_PROTOCOL,
        "platform_note": (
            f"{platform.system()} hash is binary SHA-256; "
            "CRLF in ops/v3 and capture_v3 sources is refused"
        ),
        "protocol": C.PROTOCOL,
        "python": sys.version.split()[0],
        "schema": C.SCHEMA,
        "storage": "gzip_cas_only",
    }


def write_ops_manifest(path: Path | None = None) -> dict:
    path = path or C.OPS_MANIFEST_PATH
    manifest = build_ops_manifest()
    digest = protocol_hash(manifest)
    manifest["protocol_hash"] = digest
    manifest["ops_candidate_protocol_hash"] = digest
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, sort_keys=True, indent=1) + "\n"
    if "\r" in text:
        raise RuntimeError("refusing to write a CRLF ops manifest")
    path.write_bytes(text.encode("utf-8"))
    return manifest


def verify_library_protocol() -> list[str]:
    problems: list[str] = []
    path = C.LIBRARY_PROTOCOL_PATH
    if not path.exists():
        return [f"library protocol missing: {path}"]
    try:
        digest = _library_protocol_hash()
    except (OSError, ValueError, RuntimeError) as exc:
        return [f"library protocol unreadable or inconsistent: {exc}"]
    if digest != C.LIBRARY_PROTOCOL_HASH:
        problems.append(
            f"library protocol_hash {digest} != pinned {C.LIBRARY_PROTOCOL_HASH}"
        )
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"library protocol unreadable: {exc}"]
    if body.get("activated") is not False:
        problems.append("library protocol activated unexpectedly")
    return problems


def verify_ops_manifest(path: Path | None = None) -> list[str]:
    path = path or C.OPS_MANIFEST_PATH
    problems: list[str] = []
    problems.extend(verify_library_protocol())
    if not path.exists():
        problems.append(f"ops manifest missing: {path}")
        return problems
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"ops manifest unreadable: {exc}")
        return problems
    if stored.get("activated") is not False:
        problems.append("ops manifest activated unexpectedly flipped to true")
    if stored.get("frozen") is not True:
        problems.append("ops manifest frozen flag is not true")
    if stored.get("library_protocol_hash") != C.LIBRARY_PROTOCOL_HASH:
        problems.append(
            f"ops manifest library_protocol_hash "
            f"{stored.get('library_protocol_hash')} != {C.LIBRARY_PROTOCOL_HASH}"
        )
    if stored.get("library_candidate_protocol_hash") != C.LIBRARY_PROTOCOL_HASH:
        problems.append("library_candidate_protocol_hash drifted")
    try:
        fresh = build_ops_manifest()
    except RuntimeError as exc:
        problems.append(str(exc))
        return problems
    want = protocol_hash(fresh)
    have = stored.get("protocol_hash") or stored.get("ops_candidate_protocol_hash")
    if have != want:
        problems.append(f"ops protocol_hash drifted: stored {have} != recomputed {want}")
    if stored.get("ops_candidate_protocol_hash") not in (None, have, want):
        problems.append("ops_candidate_protocol_hash inconsistent with protocol_hash")
    for rel, digest in (stored.get("ops_code_hashes") or {}).items():
        try:
            if file_sha256(rel) != digest:
                problems.append(f"ops code changed: {rel}")
        except (OSError, RuntimeError) as exc:
            problems.append(f"ops code unreadable {rel}: {exc}")
    for rel, digest in (stored.get("dependency_hashes") or {}).items():
        try:
            if file_sha256(rel) != digest:
                problems.append(f"dependency changed: {rel}")
        except (OSError, RuntimeError) as exc:
            problems.append(f"dependency unreadable {rel}: {exc}")
    return problems
