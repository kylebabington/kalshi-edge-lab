"""Independent verification of DU-1B.3 recovery packages.

Verification reads evidence only from the C: package. It must not fall back
to the authoritative D: CAS or archive.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from research.storage.du1b3 import EXPECTED_PRIORITY_MANIFEST_SHA256, EXPECTED_SEED_MANIFEST_SHA256, PACKAGE_SCHEMA
from research.storage.du1b3.package import (
    MANIFEST_NAME,
    MEMBERSHIP_NAME,
    Du1b3PackageError,
    allocated_bytes,
    free_bytes,
    sha_file,
    tree_allocated_bytes,
)
from research.storage.portable_backup import BackupError, _arc_ok, _check_member
from research.storage.write import atomic_write_text

ARCHIVE_CAS_PREFIXES = (
    r"d:\kalshi-archive",
    r"d:\kalshi-edge-lab-data\cache\sports\evidence_blobs",
)


class IndependentVerifyError(BackupError):
    pass


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _guard_no_archive_fallback(path: Path) -> None:
    text = str(path).lower()
    for prefix in ARCHIVE_CAS_PREFIXES:
        if text.startswith(prefix):
            raise IndependentVerifyError(
                f"refusing D: CAS/archive fallback path during independent verify: {path}"
            )


class BackupOnlyBlobStore:
    """Evidence store whose only source is extracted/streamed package members."""

    def __init__(self) -> None:
        self._blobs: dict[str, tuple[str, bytes]] = {}  # digest -> (encoding, stored_bytes)
        self.access_log: list[str] = []

    def put_stored(self, digest: str, encoding: str, stored: bytes) -> None:
        self._blobs[digest] = (encoding, stored)

    def has(self, digest: str) -> bool:
        return digest in self._blobs

    def reconstruct_logical(self, digest: str) -> bytes:
        self.access_log.append(digest)
        if digest not in self._blobs:
            raise IndependentVerifyError(f"digest missing from backup store: {digest}")
        encoding, stored = self._blobs[digest]
        if encoding == "gzip":
            return gzip.decompress(stored)
        return stored

    def digests(self) -> set[str]:
        return set(self._blobs)


def verify_package_level(package_root: Path) -> dict[str, Any]:
    package_root = Path(package_root)
    manifest_path = package_root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise IndependentVerifyError(f"missing {MANIFEST_NAME}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != PACKAGE_SCHEMA:
        raise IndependentVerifyError(f"unexpected schema {manifest.get('schema')}")
    problems: list[str] = []
    names: list[str] = []
    for pkg in manifest.get("packages") or []:
        name = pkg["name"]
        names.append(name)
        path = package_root / "packages" / name
        complete = Path(str(path) + ".complete")
        side = package_root / "packages" / (name + ".sha256")
        if not path.is_file():
            problems.append(f"missing package {name}")
            continue
        if not complete.is_file():
            problems.append(f"missing completion marker {name}")
        digest = sha_file(path)
        if digest != pkg.get("sha256"):
            problems.append(f"checksum mismatch {name}")
        if side.is_file() and side.read_text(encoding="utf-8").strip() != digest:
            problems.append(f"sidecar mismatch {name}")
        # Path safety / readability
        try:
            with tarfile.open(path, "r") as tar:
                for member in tar:
                    _check_member(member)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"package_unreadable {name}: {exc}")
    if len(names) != len(set(names)):
        problems.append("duplicate package names")
    expected = [f"volume-{i:04d}.tar" for i in range(1, len(names) + 1)]
    if sorted(names) != sorted(expected):
        problems.append(f"package sequence gap or extra: {names}")
    return {
        "ok": not problems,
        "problems": problems,
        "packages": len(names),
        "manifest": manifest,
    }


def _load_membership(package_root: Path) -> list[dict[str, Any]]:
    path = package_root / MEMBERSHIP_NAME
    if not path.is_file():
        raise IndependentVerifyError("missing membership_index.jsonl")
    rows = []
    seen = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        digest = str(row["sha256"]).lower()
        if digest in seen:
            raise IndependentVerifyError(f"duplicate membership digest {digest}")
        seen.add(digest)
        rows.append(row)
    return rows


def _hash_logical_stream(handle, *, encoding: str) -> str:
    """SHA-256 of logical bytes from a stored representation stream."""
    h = hashlib.sha256()
    if encoding == "gzip":
        with gzip.GzipFile(fileobj=handle) as gz:
            while True:
                chunk = gz.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
    else:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_logical_from_backup_only(
    package_root: Path,
    *,
    expected_digests: set[str] | None = None,
    progress_every: int = 1000,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Reconstruct every required digest from package tar members only.

    Streams members one at a time — does not materialize the full CAS in RAM
    and does not read authoritative D: CAS/archive paths.
    """
    package_root = Path(package_root)
    _guard_no_archive_fallback(package_root)
    pkg_report = verify_package_level(package_root)
    if not pkg_report["ok"]:
        raise IndependentVerifyError(
            "package_level_failed: " + "; ".join(pkg_report["problems"])
        )
    membership = _load_membership(package_root)
    expected = expected_digests or {r["sha256"] for r in membership}
    problems: list[str] = []
    found_arcs: set[str] = set()
    seen_digests: set[str] = set()
    ok_n = 0
    fail_n = 0
    verified_i = 0

    for pkg in pkg_report["manifest"]["packages"]:
        if pkg.get("role") == "metadata":
            continue
        path = package_root / "packages" / pkg["name"]
        with tarfile.open(path, "r") as tar:
            for member in tar:
                arc = _check_member(member)
                if not member.isfile():
                    continue
                if arc in found_arcs:
                    problems.append(f"duplicate_member {arc}")
                    continue
                found_arcs.add(arc)
                if not arc.startswith("cas/sha256/"):
                    problems.append(f"unexpected_member {arc}")
                    continue
                name = Path(arc).name
                if name.endswith(".gz"):
                    digest = name[: -len(".gz")]
                    encoding = "gzip"
                else:
                    digest = name
                    encoding = "identity"
                if len(digest) != 64:
                    problems.append(f"bad_digest_name {arc}")
                    continue
                if digest in seen_digests:
                    problems.append(f"duplicate_digest {digest}")
                    continue
                seen_digests.add(digest)
                handle = tar.extractfile(member)
                if handle is None:
                    fail_n += 1
                    problems.append(f"unreadable {arc}")
                    continue
                try:
                    got = _hash_logical_stream(handle, encoding=encoding)
                    if got != digest:
                        fail_n += 1
                        problems.append(f"logical_mismatch {digest}")
                    elif digest not in expected:
                        fail_n += 1
                        problems.append(f"unexpected_digest {digest}")
                    else:
                        ok_n += 1
                except Exception as exc:  # noqa: BLE001
                    fail_n += 1
                    problems.append(f"reconstruct_failed {digest}: {exc}")
                verified_i += 1
                if on_progress and verified_i % progress_every == 0:
                    on_progress({"verified": verified_i, "ok": ok_n, "fail": fail_n})

    missing = sorted(expected - seen_digests)
    unexpected = sorted(seen_digests - expected)
    for digest in missing:
        fail_n += 1
        problems.append(f"missing_digest {digest}")

    meta_ok = True
    for rel in (
        "SCOPE.json",
        "RECOVERY.txt",
        "cohort_manifests/du1b2_seed_initial.manifest.jsonl",
        "cohort_manifests/du1b2_priority_target_20gib.manifest.jsonl",
        MEMBERSHIP_NAME,
    ):
        if not (package_root / rel).is_file():
            meta_ok = False
            problems.append(f"missing_metadata {rel}")

    seed_path = package_root / "cohort_manifests" / "du1b2_seed_initial.manifest.jsonl"
    priority_path = package_root / "cohort_manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    seed_sha = sha_file(seed_path) if seed_path.is_file() else None
    priority_sha = sha_file(priority_path) if priority_path.is_file() else None
    if seed_sha != EXPECTED_SEED_MANIFEST_SHA256:
        problems.append(f"seed_manifest_sha_mismatch {seed_sha}")
        meta_ok = False
    if priority_sha != EXPECTED_PRIORITY_MANIFEST_SHA256:
        problems.append(f"priority_manifest_sha_mismatch {priority_sha}")
        meta_ok = False

    source_rows = 0
    if priority_path.is_file():
        source_rows = sum(1 for line in priority_path.open(encoding="utf-8") if line.strip())

    ok = (
        not problems
        and ok_n == len(expected)
        and fail_n == 0
        and not missing
        and not unexpected
        and meta_ok
    )
    return {
        "schema": "kel_du1b3_independent_logical_verify_v1",
        "ok": ok,
        "problems": problems[:50],
        "problem_count": len(problems),
        "unique_digests_expected": len(expected),
        "unique_digests_in_package": len(seen_digests),
        "unique_digests_reconstructed_ok": ok_n,
        "unique_digests_failed": fail_n,
        "missing_digests": len(missing),
        "unexpected_digests": len(unexpected),
        "duplicate_members": sum(1 for p in problems if p.startswith("duplicate_member")),
        "source_mapping_rows": source_rows,
        "metadata_ok": meta_ok,
        "seed_manifest_sha256": seed_sha,
        "priority_manifest_sha256": priority_sha,
        "package_level": {
            "ok": pkg_report["ok"],
            "packages": pkg_report["packages"],
            "problems": pkg_report["problems"],
        },
        "fallback_guard": "d_cas_paths_refused",
        "verified_at": _iso(),
    }


def demonstrate_sample_restoration(
    package_root: Path,
    *,
    scratch_dir: Path,
    sample_digests: list[str] | None = None,
    max_samples: int = 8,
) -> dict[str, Any]:
    """Bounded physical restoration demo into an owned scratch dir (prefer D:)."""
    package_root = Path(package_root)
    scratch_dir = Path(scratch_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    membership = _load_membership(package_root)
    by_digest = {r["sha256"]: r for r in membership}
    if sample_digests is None:
        # Prefer mix: first, last, and a few mid
        keys = sorted(by_digest)
        picks = []
        if keys:
            picks.append(keys[0])
            picks.append(keys[-1])
            if len(keys) > 4:
                picks.append(keys[len(keys) // 4])
                picks.append(keys[len(keys) // 2])
                picks.append(keys[(3 * len(keys)) // 4])
            # gzip vs identity if present
            for r in membership:
                if r.get("encoding") == "identity" and r["sha256"] not in picks:
                    picks.append(r["sha256"])
                    break
            for r in membership:
                if r.get("encoding") == "gzip" and r["sha256"] not in picks:
                    picks.append(r["sha256"])
                    break
        sample_digests = picks[:max_samples]

    # Build a tiny in-memory extract for samples only
    needed = set(sample_digests)
    store = BackupOnlyBlobStore()
    pkg_report = verify_package_level(package_root)
    for pkg in pkg_report["manifest"]["packages"]:
        if pkg.get("role") == "metadata":
            continue
        path = package_root / "packages" / pkg["name"]
        with tarfile.open(path, "r") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                arc = _check_member(member)
                name = Path(arc).name
                digest = name[: -3] if name.endswith(".gz") else name
                if digest not in needed:
                    continue
                encoding = "gzip" if name.endswith(".gz") else "identity"
                handle = tar.extractfile(member)
                assert handle is not None
                store.put_stored(digest, encoding, handle.read())

    results = []
    for digest in sample_digests:
        logical = store.reconstruct_logical(digest)
        got = hashlib.sha256(logical).hexdigest()
        out = scratch_dir / f"{digest}.restored"
        out.write_bytes(logical)
        results.append(
            {
                "sha256": digest,
                "ok": got == digest,
                "logical_bytes": len(logical),
                "restored_path": str(out),
                "encoding": by_digest.get(digest, {}).get("encoding"),
            }
        )
    return {
        "schema": "kel_du1b3_sample_restoration_v1",
        "ok": all(r["ok"] for r in results) and len(results) == len(sample_digests),
        "samples": results,
        "scratch_dir": str(scratch_dir),
        "note": "Bounded sample only; full coverage is streaming logical verification.",
    }


def mark_recovery_validation_complete(package_root: Path, verify_report: dict[str, Any]) -> dict[str, Any]:
    package_root = Path(package_root)
    manifest_path = package_root / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not verify_report.get("ok"):
        raise IndependentVerifyError("cannot mark complete; verification failed")
    manifest["recovery_validation_completed"] = True
    manifest["complete"] = True
    manifest["independent_verify"] = {
        "ok": True,
        "unique_digests_reconstructed_ok": verify_report.get("unique_digests_reconstructed_ok"),
        "verified_at": verify_report.get("verified_at"),
        "source_mapping_rows": verify_report.get("source_mapping_rows"),
    }
    manifest["final_allocated_bytes"] = tree_allocated_bytes(package_root)
    blob = json.dumps(
        {k: v for k, v in manifest.items() if k != "manifest_sha256"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(blob).hexdigest()
    atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    complete_path = package_root / "RECOVERY_COMPLETE.json"
    atomic_write_text(
        complete_path,
        json.dumps(
            {
                "schema": "kel_du1b3_recovery_complete_v1",
                "completed_at": _iso(),
                "package_root": str(package_root),
                "manifest_sha256": manifest["manifest_sha256"],
                "unique_digests_reconstructed_ok": verify_report.get(
                    "unique_digests_reconstructed_ok"
                ),
                "c_free_bytes": free_bytes("C:/"),
                "d_free_bytes": free_bytes("D:/"),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
    )
    return manifest
