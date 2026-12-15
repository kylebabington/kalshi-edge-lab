"""Create the bounded DU-1B.3 recovery package on C:.

Streams existing compressed CAS representations without recompression.
Does not modify source bodies, CAS, or archive objects.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from research.storage.du1b3 import (
    C_OPERATING_RESERVE,
    D_RESERVE,
    DU1B2_ARTIFACT_ROOT,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
    MAX_PACKAGE_BYTES,
    PACKAGE_SCHEMA,
    PACKAGE_VOLUME_SCHEMA,
    SCOPE_SCHEMA,
)
from research.storage.du1b3.auth import Du1b3AuthError, Du1b3Authorization
from research.storage.du1b3.physical import PhysicalIndependence
from research.storage.portable_backup import BackupError, _arc_ok, _sha_file
from research.storage.volume import is_reparse_point, volume_identity
from research.storage.write import atomic_write_text

CHECKPOINT_NAME = "backup_checkpoint.json"
MANIFEST_NAME = "backup_manifest_v1.json"
MEMBERSHIP_NAME = "membership_index.jsonl"
PACKAGE_TARGET_BYTES = 1024 ** 3


class Du1b3PackageError(BackupError):
    pass


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    return _sha_file(path)


def allocated_bytes(path: Path) -> int:
    try:
        import ctypes

        size = ctypes.windll.kernel32.GetCompressedFileSizeW(str(path), None)
        if size != 0xFFFFFFFF:
            return int(size)
    except (AttributeError, OSError):
        pass
    return int(path.stat().st_size)


def tree_allocated_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            try:
                if p.is_symlink() or is_reparse_point(p):
                    continue
                total += allocated_bytes(p)
            except OSError:
                continue
    return total


def free_bytes(anchor: str) -> int:
    return int(shutil.disk_usage(anchor).free)


def load_sealed_manifests(
    artifact_root: Path,
    *,
    expected_seed_sha: str | None = None,
    expected_priority_sha: str | None = None,
) -> dict[str, Any]:
    # Resolve at call time so tests can monkeypatch module constants.
    expected_seed_sha = expected_seed_sha or EXPECTED_SEED_MANIFEST_SHA256
    expected_priority_sha = expected_priority_sha or EXPECTED_PRIORITY_MANIFEST_SHA256
    seed_path = artifact_root / "manifests" / "du1b2_seed_initial.manifest.jsonl"
    priority_path = artifact_root / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    seed_meta = artifact_root / "manifests" / "du1b2_seed_initial.meta.json"
    priority_meta = artifact_root / "manifests" / "du1b2_priority_target_20gib.meta.json"
    for p in (seed_path, priority_path, seed_meta, priority_meta):
        if not p.is_file():
            raise Du1b3PackageError(f"missing sealed artifact: {p}")
    seed_sha = sha_file(seed_path)
    priority_sha = sha_file(priority_path)
    if seed_sha != expected_seed_sha:
        raise Du1b3PackageError(
            f"seed manifest checksum mismatch: {seed_sha} != {expected_seed_sha}"
        )
    if priority_sha != expected_priority_sha:
        raise Du1b3PackageError(
            f"priority manifest checksum mismatch: {priority_sha} != {expected_priority_sha}"
        )
    return {
        "seed_path": seed_path,
        "priority_path": priority_path,
        "seed_meta_path": seed_meta,
        "priority_meta_path": priority_meta,
        "seed_sha256": seed_sha,
        "priority_sha256": priority_sha,
        "seed_meta": json.loads(seed_meta.read_text(encoding="utf-8")),
        "priority_meta": json.loads(priority_meta.read_text(encoding="utf-8")),
    }


def iter_digest_objects(
    digest_db: Path,
) -> Iterator[dict[str, Any]]:
    """Yield verified digest rows from DU-1B.2 digest_verify.sqlite."""
    con = sqlite3.connect(str(digest_db))
    try:
        rows = con.execute(
            """
            SELECT sha256, location, encoding, path, stored_allocated_bytes, stored_logical_bytes
            FROM digest_verify
            WHERE ok=1
            ORDER BY sha256
            """
        )
        for sha, loc, enc, path, alloc, logical in rows:
            yield {
                "sha256": str(sha).lower(),
                "location": loc,
                "encoding": enc,
                "path": path,
                "stored_allocated_bytes": int(alloc or 0),
                "stored_logical_bytes": int(logical or 0),
            }
    finally:
        con.close()


def preflight_package(
    *,
    artifact_root: Path,
    auth: Du1b3Authorization,
    digest_db: Path | None = None,
) -> dict[str, Any]:
    sealed = load_sealed_manifests(artifact_root)
    digest_db = digest_db or (artifact_root / "indexes" / "digest_verify.sqlite")
    if not digest_db.is_file():
        raise Du1b3PackageError(f"digest verify db missing: {digest_db}")

    payload_logical = 0
    payload_allocated = 0
    n = 0
    missing = 0
    for row in iter_digest_objects(digest_db):
        n += 1
        p = Path(row["path"])
        if not p.is_file():
            missing += 1
            continue
        payload_logical += int(row["stored_logical_bytes"] or p.stat().st_size)
        payload_allocated += int(row["stored_allocated_bytes"] or allocated_bytes(p))

    meta_bytes = sum(
        p.stat().st_size
        for p in (
            sealed["seed_path"],
            sealed["priority_path"],
            sealed["seed_meta_path"],
            sealed["priority_meta_path"],
        )
    )
    # membership ~200 bytes/digest; tar headers ~512/entry; completion/checksum small
    membership_est = n * 220
    tar_overhead_est = n * 512
    checksum_overhead_est = 64 * 1024
    recovery_docs_est = 64 * 1024
    expected_final = (
        payload_allocated
        + meta_bytes
        + membership_est
        + tar_overhead_est
        + checksum_overhead_est
        + recovery_docs_est
    )
    # Peak ≈ final (stream direct to C:); allow small partial overhead
    expected_peak = expected_final + PACKAGE_TARGET_BYTES // 8

    c_free = free_bytes("C:/")
    d_free = free_bytes("D:/")
    problems: list[str] = []
    if missing:
        problems.append(f"missing_cas_objects={missing}")
    if expected_final > auth.max_package_bytes:
        problems.append("expected_final_exceeds_ceiling")
    if expected_peak > auth.max_package_bytes:
        problems.append("expected_peak_exceeds_ceiling")
    if c_free - expected_peak < C_OPERATING_RESERVE:
        problems.append("c_reserve_threatened")
    if d_free < D_RESERVE:
        problems.append("d_reserve_insufficient")
    if n != 65889:
        problems.append(f"unexpected_digest_count={n}")

    return {
        "schema": "kel_du1b3_preflight_v1",
        "ok": not problems,
        "problems": problems,
        "unique_digests": n,
        "missing_cas_objects": missing,
        "unique_evidence_payload_logical_bytes": payload_logical,
        "unique_evidence_payload_allocated_bytes": payload_allocated,
        "required_manifest_bytes": meta_bytes,
        "required_membership_bytes_est": membership_est,
        "expected_tar_overhead_bytes_est": tar_overhead_est,
        "expected_checksum_overhead_bytes_est": checksum_overhead_est,
        "expected_recovery_docs_bytes_est": recovery_docs_est,
        "expected_temporary_c_overhead_bytes_est": PACKAGE_TARGET_BYTES // 8,
        "expected_final_c_allocated_bytes": expected_final,
        "expected_peak_c_allocated_bytes": expected_peak,
        "required_d_construction_workspace_bytes_est": 64 * 1024**2,
        "c_free_bytes": c_free,
        "d_free_bytes": d_free,
        "max_package_bytes": auth.max_package_bytes,
        "c_operating_reserve": C_OPERATING_RESERVE,
        "d_reserve": D_RESERVE,
        "seed_sha256": sealed["seed_sha256"],
        "priority_sha256": sealed["priority_sha256"],
        "projected_retirement_benefit_bytes": int(
            sealed["priority_meta"].get("total_potential_allocated_recovery_bytes") or 0
        ),
    }


def _cas_arcname(digest: str, encoding: str) -> str:
    suffix = ".gz" if encoding == "gzip" else ""
    return _arc_ok(f"cas/sha256/{digest[:2]}/{digest}{suffix}")


def _scope_document(
    *,
    auth: Du1b3Authorization,
    sealed: dict[str, Any],
    counts: dict[str, Any],
    physical: PhysicalIndependence,
) -> dict[str, Any]:
    return {
        "schema": SCOPE_SCHEMA,
        "created_at": _iso(),
        "covers": [
            "evidence_byte_recovery_for_du1b2_priority_cohort",
            "evidence_reference_recovery_via_sealed_source_to_digest_mappings",
        ],
        "does_not_cover": [
            "full_research_system_disaster_recovery",
            "predictions_journals",
            "normalized_history_and_crosswalk",
            "weather_phase7",
            "frozen_application_source_tree",
            "credentials_and_secrets",
            "original_raw_body_files_on_c",
        ],
        "recovery_tiers": {
            "evidence_byte_recovery": "included_and_verified",
            "evidence_reference_recovery": "included_via_sealed_manifests",
            "research_replay_recovery": "partial_requires_frozen_code_and_normalized_deps_elsewhere",
            "full_research_system_disaster_recovery": "not_claimed",
        },
        "cohort_manifest_id": auth.cohort_manifest_id,
        "cohort_manifest_sha256": auth.cohort_manifest_sha256,
        "seed_manifest_sha256": auth.seed_manifest_sha256,
        "counts": counts,
        "physical_independence": physical.to_dict(),
        "authorized_recovery_root": str(auth.recovery_root),
        "package_root": str(auth.package_root),
        "max_package_bytes": auth.max_package_bytes,
        "seed_meta_summary": {
            "batch_id": sealed["seed_meta"].get("batch_id"),
            "file_count": sealed["seed_meta"].get("file_count"),
            "manifest_file_sha256": sealed["seed_sha256"],
        },
        "priority_meta_summary": {
            "batch_id": sealed["priority_meta"].get("batch_id"),
            "file_count": sealed["priority_meta"].get("file_count"),
            "manifest_file_sha256": sealed["priority_sha256"],
            "total_potential_allocated_recovery_bytes": sealed["priority_meta"].get(
                "total_potential_allocated_recovery_bytes"
            ),
        },
        "note": (
            "Restore compressed CAS representations and sealed manifests from this package. "
            "Do not extract over the authoritative D: archive. Logical reconstruction "
            "must verify against package contents only."
        ),
    }


def _readme() -> str:
    token = "AUTHORIZE_DU1B3_BOUNDED_RECOVERY"
    return "\n".join(
        [
            "Kalshi Edge Lab — DU-1B.3 bounded independent recovery package",
            f"Schema: {PACKAGE_SCHEMA}",
            "",
            "Scope: verified DU-1B.2 priority cohort unique CAS + sealed manifests.",
            "This is NOT a full research-system backup.",
            "",
            "Independent verification:",
            "  python -m research.storage.du1b3_backup verify --package-root <this-directory> \\",
            f"    --authorize {token}",
            "",
            "If D: authoritative CAS is lost after C: raw bodies are retired:",
            "  1. Keep this package intact on C: (or a verified copy).",
            "  2. Initialize a replacement evidence store on a new volume.",
            "  3. Extract CAS members from packages/ into the new store layout.",
            "  4. Restore sealed manifests / membership indexes for source→digest maps.",
            "  5. Verify logical sha256 for every required digest from package bytes only.",
            "",
            "Do not restore over the live authoritative archive without a separate plan.",
            "Physical independence protects against individual drive failure only.",
            "",
        ]
    )


def create_bounded_recovery_package(
    *,
    auth: Du1b3Authorization,
    artifact_root: Path | str = DU1B2_ARTIFACT_ROOT,
    digest_db: Path | None = None,
    package_target_bytes: int = PACKAGE_TARGET_BYTES,
    progress_every: int = 500,
) -> dict[str, Any]:
    """Stream cohort CAS + metadata into an authorized C: recovery package."""
    artifact_root = Path(artifact_root)
    digest_db = digest_db or (artifact_root / "indexes" / "digest_verify.sqlite")
    sealed = load_sealed_manifests(artifact_root)
    pre = preflight_package(artifact_root=artifact_root, auth=auth, digest_db=digest_db)
    if not pre["ok"]:
        raise Du1b3PackageError("preflight_blocked: " + "; ".join(pre["problems"]))

    dest = Path(auth.package_root)
    dest.mkdir(parents=True, exist_ok=True)
    packages_dir = dest / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)

    # Refuse if destination somehow escaped C:
    ident = volume_identity(dest)
    if not str(ident.get("anchor") or "").upper().startswith("C"):
        raise Du1b3PackageError("package destination not on C:")

    ckpt_path = dest / CHECKPOINT_NAME
    ckpt: dict[str, Any] = {
        "schema": "kel_du1b3_backup_checkpoint_v1",
        "next_index": 0,
        "next_package": 1,
        "packages": [],
        "counts": {},
        "logical_verified_at_pack": 0,
        "peak_c_allocated_bytes": 0,
    }
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
    if ckpt.get("complete") and (dest / MANIFEST_NAME).is_file():
        return json.loads((dest / MANIFEST_NAME).read_text(encoding="utf-8"))

    membership_path = dest / MEMBERSHIP_NAME
    start = int(ckpt.get("next_index") or 0)
    pkg_i = int(ckpt.get("next_package") or 1)
    packages: list[dict] = list(ckpt.get("packages") or [])
    counts: dict[str, int] = dict(ckpt.get("counts") or {})
    logical_verified = int(ckpt.get("logical_verified_at_pack") or 0)
    peak_c = int(ckpt.get("peak_c_allocated_bytes") or 0)
    start_holder = [start]

    def _namespace_bytes() -> int:
        return tree_allocated_bytes(auth.recovery_root if auth.recovery_root.exists() else dest)

    def _enforce_ceilings() -> None:
        nonlocal peak_c
        used = _namespace_bytes()
        peak_c = max(peak_c, used)
        if used > auth.max_package_bytes:
            raise Du1b3PackageError(
                f"c_package_ceiling_exceeded used={used} max={auth.max_package_bytes}"
            )
        if free_bytes("C:/") < C_OPERATING_RESERVE:
            raise Du1b3PackageError("c_operating_reserve_breached")
        if free_bytes("D:/") < D_RESERVE:
            raise Du1b3PackageError("d_reserve_breached")

    def _save() -> None:
        ckpt.update(
            {
                "next_index": start_holder[0],
                "next_package": pkg_i,
                "packages": packages,
                "counts": counts,
                "logical_verified_at_pack": logical_verified,
                "peak_c_allocated_bytes": peak_c,
                "updated_at": _iso(),
            }
        )
        atomic_write_text(ckpt_path, json.dumps(ckpt, indent=2, sort_keys=True) + "\n")

    tar: tarfile.TarFile | None = None
    partial: Path | None = None
    written = 0
    entries = 0
    seen: set[str] = set()

    def _roll() -> None:
        nonlocal tar, partial, written, entries, pkg_i
        if tar is None or partial is None:
            return
        closed = tar
        tar = None  # clear before finalize so a failed roll cannot leave a closed handle
        closed.close()
        try:
            with open(partial, "rb") as handle:
                os.fsync(handle.fileno())
        except OSError:
            pass
        digest = sha_file(partial)
        final = packages_dir / f"volume-{pkg_i:04d}.tar"
        os.replace(partial, final)
        side = {
            "schema": PACKAGE_VOLUME_SCHEMA,
            "name": final.name,
            "sha256": digest,
            "bytes": final.stat().st_size,
            "entries": entries,
            "role": "cas",
        }
        atomic_write_text(Path(str(final) + ".sha256"), digest + "\n")
        atomic_write_text(Path(str(final) + ".complete"), json.dumps(side, sort_keys=True) + "\n")
        packages.append(side)
        pkg_i += 1
        written = 0
        entries = 0
        partial = None
        _enforce_ceilings()
        _save()

    def _open() -> None:
        nonlocal tar, partial
        partial = packages_dir / f"volume-{pkg_i:04d}.tar.partial"
        if partial.exists():
            partial.unlink()
        tar = tarfile.open(partial, "w")

    if start == 0 and membership_path.exists():
        membership_path.unlink()

    t0 = time.monotonic()
    idx = 0
    try:
        for row in iter_digest_objects(digest_db):
            if idx < start:
                idx += 1
                continue
            digest = row["sha256"]
            enc = row["encoding"]
            src = Path(row["path"])
            if digest in seen:
                raise Du1b3PackageError(f"duplicate digest {digest}")
            seen.add(digest)
            if not src.is_file():
                raise Du1b3PackageError(f"missing CAS object for {digest}: {src}")
            # Spot-check identity: filename digest must match; for gzip verify logical at pack time
            # for every object (required for acceptance). Stream decompress for hash only.
            if enc == "gzip":
                with gzip.open(src, "rb") as handle:
                    h = hashlib.sha256()
                    while True:
                        chunk = handle.read(1024 * 1024)
                        if not chunk:
                            break
                        h.update(chunk)
                got = h.hexdigest()
            else:
                got = sha_file(src)
            if got != digest:
                raise Du1b3PackageError(f"logical sha mismatch at pack for {src}: {got} != {digest}")
            logical_verified += 1

            arc = _cas_arcname(digest, enc)
            if tar is None:
                _open()
            assert tar is not None
            info = tar.gettarinfo(str(src), arcname=arc)
            if info.issym() or info.islnk() or not info.isfile():
                raise Du1b3PackageError(f"refusing non-regular file {src}")
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            with open(src, "rb") as handle:
                tar.addfile(info, handle)
            written += info.size
            entries += 1
            counts["cas_blob"] = counts.get("cas_blob", 0) + 1
            with open(membership_path, "a", encoding="utf-8") as mh:
                mh.write(
                    json.dumps(
                        {
                            "sha256": digest,
                            "arcname": arc,
                            "encoding": enc,
                            "stored_bytes": info.size,
                            "source_location": row["location"],
                            "package": f"volume-{pkg_i:04d}.tar",
                        },
                        sort_keys=True,
                    )
                    + "\n"
                )
            idx += 1
            start_holder[0] = idx
            if idx % progress_every == 0:
                _enforce_ceilings()
                _save()
                print(
                    json.dumps(
                        {
                            "event": "du1b3_backup_progress",
                            "members": idx,
                            "logical_verified": logical_verified,
                            "package": pkg_i,
                            "package_bytes": written,
                            "namespace_bytes": _namespace_bytes(),
                            "elapsed_s": round(time.monotonic() - t0, 1),
                        }
                    ),
                    flush=True,
                )
            if written >= package_target_bytes:
                _roll()
        if tar is not None:
            _roll()
    except Exception:
        if tar is not None:
            tar.close()
        raise

    # Metadata volume
    scope = _scope_document(
        auth=auth,
        sealed=sealed,
        counts={
            **counts,
            "unique_digests": logical_verified,
            "source_bodies": sealed["priority_meta"].get("file_count"),
            "seed_bodies": sealed["seed_meta"].get("file_count"),
        },
        physical=auth.physical,
    )
    scope_path = dest / "SCOPE.json"
    readme_path = dest / "RECOVERY.txt"
    atomic_write_text(scope_path, json.dumps(scope, indent=2, sort_keys=True) + "\n")
    atomic_write_text(readme_path, _readme())

    cohort_dir = dest / "cohort_manifests"
    cohort_dir.mkdir(exist_ok=True)
    for label, src in (
        ("du1b2_seed_initial.manifest.jsonl", sealed["seed_path"]),
        ("du1b2_seed_initial.meta.json", sealed["seed_meta_path"]),
        ("du1b2_priority_target_20gib.manifest.jsonl", sealed["priority_path"]),
        ("du1b2_priority_target_20gib.meta.json", sealed["priority_meta_path"]),
    ):
        target = cohort_dir / label
        if not target.exists():
            shutil.copy2(src, target)
            # verify copy
            if sha_file(target) != sha_file(src):
                raise Du1b3PackageError(f"manifest copy checksum mismatch: {label}")

    auth_path = dest / "authorization_record.json"
    atomic_write_text(auth_path, json.dumps(auth.to_dict(), indent=2, sort_keys=True) + "\n")
    pre_path = dest / "preflight.json"
    atomic_write_text(pre_path, json.dumps(pre, indent=2, sort_keys=True) + "\n")

    meta_members = [
        ("recovery/SCOPE.json", scope_path),
        ("recovery/README.txt", readme_path),
        ("recovery/authorization_record.json", auth_path),
        ("recovery/preflight.json", pre_path),
        ("recovery/membership_index.jsonl", membership_path),
        ("recovery/cohort_manifests/du1b2_seed_initial.manifest.jsonl", cohort_dir / "du1b2_seed_initial.manifest.jsonl"),
        ("recovery/cohort_manifests/du1b2_seed_initial.meta.json", cohort_dir / "du1b2_seed_initial.meta.json"),
        (
            "recovery/cohort_manifests/du1b2_priority_target_20gib.manifest.jsonl",
            cohort_dir / "du1b2_priority_target_20gib.manifest.jsonl",
        ),
        (
            "recovery/cohort_manifests/du1b2_priority_target_20gib.meta.json",
            cohort_dir / "du1b2_priority_target_20gib.meta.json",
        ),
    ]
    partial = packages_dir / f"volume-{pkg_i:04d}.tar.partial"
    with tarfile.open(partial, "w") as meta_tar:
        for arc, src in meta_members:
            _arc_ok(arc)
            info = meta_tar.gettarinfo(str(src), arcname=arc)
            with open(src, "rb") as handle:
                meta_tar.addfile(info, handle)
            entries += 1
            counts["metadata"] = counts.get("metadata", 0) + 1
    digest = sha_file(partial)
    final = packages_dir / f"volume-{pkg_i:04d}.tar"
    os.replace(partial, final)
    side = {
        "schema": PACKAGE_VOLUME_SCHEMA,
        "name": final.name,
        "sha256": digest,
        "bytes": final.stat().st_size,
        "entries": len(meta_members),
        "role": "metadata",
    }
    atomic_write_text(Path(str(final) + ".sha256"), digest + "\n")
    atomic_write_text(Path(str(final) + ".complete"), json.dumps(side, sort_keys=True) + "\n")
    packages.append(side)

    _enforce_ceilings()
    final_alloc = _namespace_bytes()
    peak_c = max(peak_c, final_alloc)

    manifest = {
        "schema": PACKAGE_SCHEMA,
        "created_at": _iso(),
        "research_only": True,
        "no_bet": True,
        "dest": str(dest),
        "recovery_root": str(auth.recovery_root),
        "cohort_manifest_id": auth.cohort_manifest_id,
        "cohort_manifest_sha256": auth.cohort_manifest_sha256,
        "seed_manifest_sha256": auth.seed_manifest_sha256,
        "unique_digests": logical_verified,
        "source_bodies": sealed["priority_meta"].get("file_count"),
        "logical_blobs_verified_at_pack": logical_verified,
        "counts": counts,
        "packages": packages,
        "package_sha256": {p["name"]: p["sha256"] for p in packages},
        "independent_backup": True,
        "physical_independence_status": auth.physical.status,
        "c_volume": auth.physical.c_volume,
        "d_volume": auth.physical.d_volume,
        "c_disk": auth.physical.c_disk,
        "d_disk": auth.physical.d_disk,
        "final_allocated_bytes": final_alloc,
        "peak_c_allocated_bytes": peak_c,
        "max_package_bytes": auth.max_package_bytes,
        "scope": SCOPE_SCHEMA,
        "preflight": pre,
        "durability_notes": [
            "Files are fsynced where practical before rename publication.",
            "Rename alone does not guarantee power-loss-safe publication on all filesystems.",
            "Completion requires package checksums, membership, and independent logical verification.",
        ],
        "completion_requires": [
            "expected_membership_present",
            "package_checksum_verified",
            "logical_evidence_digest_verification",
            "required_metadata_present",
            "scope_recorded",
            "physical_volume_identity_recorded",
            "recovery_validation_completed",
            "final_completion_state_written",
        ],
        "recovery_validation_completed": False,
        "complete": False,
    }
    blob = json.dumps(
        {k: v for k, v in manifest.items() if k != "manifest_sha256"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(blob).hexdigest()
    atomic_write_text(dest / MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    ckpt["complete"] = True
    ckpt["packages"] = packages
    ckpt["peak_c_allocated_bytes"] = peak_c
    _save()
    return manifest
