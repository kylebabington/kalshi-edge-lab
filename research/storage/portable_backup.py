"""Portable historical-evidence backup and restore.

Scope is historical sports evidence recovery, not a full research-system backup.
Packages are streaming tar volumes staged on a caller-chosen directory (default
``D:\\kalshi-archive-backup``). The authoritative archive is only read.

A package set that lives on the same physical disk as the archive is staging,
not an independent backup.

RESEARCH_ONLY / NO_BET. Never deletes source bodies or archive blobs.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from research.sports.core import REPO_ROOT

from .cas import ARCHIVE_BLOBS_REL, archive_blobs_dir, read_blob, sha256_bytes
from .inventory import ARCHIVE_INV_NAME, ARCHIVE_META_NAME, LOCAL_META_REL, load_baseline_runs
from .migrate_evidence import CAPTURE_REL, CHECKPOINT_REL
from .roots import load_roots
from .write import atomic_write_text

BACKUP_SCHEMA = "kel_archive_backup_v1"
PACKAGE_SCHEMA = "kel_archive_backup_package_v1"
SCOPE_SCHEMA = "kel_historical_evidence_backup_scope_v1"
PACKAGE_TARGET_BYTES = 1024 ** 3
MAX_EXTRACT_ENTRIES = 800_000
MAX_EXTRACT_BYTES = 20 * 1024 ** 3
CHECKPOINT_NAME = "backup_checkpoint.json"
MANIFEST_NAME = "backup_manifest_v1.json"

# Included (historical evidence recovery):
#   sports/evidence_blobs_v1/**          archived CAS blobs
#   manifests/**                         inventory, CAS manifest, inventory meta
#   data/cache/sports/raw_capture_v2/<baseline>/**/*.meta.json
#   data/sports/phase2/capture_v2/**     capture records (evidence refs, pins)
#   data/sports/phase2/capture_v2_scores/**  settlement score records
#   recovery/SCOPE.json, recovery/README.txt, recovery/record_index.jsonl
#
# Not included (document in SCOPE): .body sources, predictions, normalized
# history, weather Phase 7, regenerable HTTP caches, credentials.


class BackupError(RuntimeError):
    pass


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _secretish(path: Path) -> bool:
    name = path.name.lower()
    if name in {".env", "credentials.json", "secrets.json"} or name.endswith(".pem"):
        return True
    return "credential" in name or "secret" in name


def _arc_ok(arcname: str) -> str:
    name = arcname.replace("\\", "/")
    if not name or name.startswith("/") or name.startswith("../") or "/../" in f"/{name}/":
        raise BackupError(f"refusing unsafe archive path {arcname!r}")
    if len(name) >= 2 and name[1] == ":":
        raise BackupError(f"refusing absolute archive path {arcname!r}")
    parts = Path(name).parts
    if ".." in parts:
        raise BackupError(f"refusing parent traversal {arcname!r}")
    return name


def _check_member(member: tarfile.TarInfo) -> str:
    if member.issym() or member.islnk() or member.isdev() or member.isfifo() or member.ischr():
        raise BackupError(f"refusing special tar entry {member.name!r} type={member.type}")
    if not (member.isfile() or member.isdir()):
        raise BackupError(f"refusing unexpected tar type {member.name!r} type={member.type!r}")
    return _arc_ok(member.name)


def logical_blob_sha(path: Path) -> str:
    """SHA-256 of logical bytes; digest must match the CAS filename."""
    name = path.name
    if name.endswith(".gz"):
        digest = name[: -len(".gz")]
        data = gzip.decompress(path.read_bytes())
    else:
        digest = name
        data = path.read_bytes()
    got = sha256_bytes(data)
    if got != digest:
        raise BackupError(f"logical sha mismatch for {path}: {got} != {digest}")
    return got


def volume_identity(path: Path) -> dict[str, Any]:
    """Best-effort device identity. Same serial+drive means same failure domain."""
    import ctypes
    anchor = Path(path).resolve().anchor  # 'D:\\'
    serial = ctypes.c_uint(0)
    name_buf = ctypes.create_unicode_buffer(256)
    fs_buf = ctypes.create_unicode_buffer(256)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        anchor, name_buf, 256, ctypes.byref(serial), None, None, fs_buf, 256
    )
    return {
        "anchor": anchor,
        "volume_serial": int(serial.value) if ok else None,
        "volume_label": name_buf.value if ok else None,
        "filesystem": fs_buf.value if ok else None,
        "path": str(Path(path).resolve()),
    }


def same_failure_domain(a: Path, b: Path) -> bool:
    ia, ib = volume_identity(a), volume_identity(b)
    if ia.get("anchor") and ia.get("anchor") == ib.get("anchor"):
        return True
    if ia.get("volume_serial") and ia.get("volume_serial") == ib.get("volume_serial"):
        return True
    return False


def _baseline(repo_root: Path) -> list[str]:
    runs = load_baseline_runs(repo_root)
    if not runs:
        raise BackupError("missing migrate baseline; refuse an unbounded backup")
    return runs


def iter_backup_members(*, repo_root: Path, archive_dir: Path) -> Iterator[tuple[str, Path, str]]:
    """Yield (arcname, source, kind) in a stable order. Reads only."""
    blobs = archive_blobs_dir(archive_dir)
    if blobs.is_dir():
        for dirpath, dirnames, files in os.walk(blobs):
            dirnames.sort()
            for name in sorted(files):
                src = Path(dirpath) / name
                if _secretish(src) or not src.is_file() or src.is_symlink():
                    continue
                rel = src.relative_to(archive_dir).as_posix()
                yield _arc_ok(rel), src, "cas_blob"
    man = archive_dir / "manifests"
    if man.is_dir():
        for dirpath, dirnames, files in os.walk(man):
            dirnames.sort()
            for name in sorted(files):
                src = Path(dirpath) / name
                if _secretish(src) or not src.is_file() or src.is_symlink():
                    continue
                rel = src.relative_to(archive_dir).as_posix()
                yield _arc_ok(rel), src, "manifest"
    runs = _baseline(repo_root)
    source_root = repo_root / CAPTURE_REL
    for run_id in runs:
        run_dir = source_root / run_id
        if not run_dir.is_dir():
            continue
        metas: list[Path] = []
        for dirpath, dirnames, files in os.walk(run_dir):
            dirnames.sort()
            for name in files:
                if name.endswith(".meta.json"):
                    metas.append(Path(dirpath) / name)
        for src in sorted(metas):
            if _secretish(src) or src.is_symlink():
                continue
            rel = src.relative_to(repo_root).as_posix()
            yield _arc_ok(rel), src, "capture_receipt"
    for kind, rel_root in (
        ("capture_record", "data/sports/phase2/capture_v2"),
        ("settlement_record", "data/sports/phase2/capture_v2_scores"),
    ):
        root = repo_root / rel_root
        if not root.is_dir():
            continue
        files: list[Path] = []
        for dirpath, dirnames, names in os.walk(root):
            dirnames.sort()
            for name in names:
                files.append(Path(dirpath) / name)
        for src in sorted(files):
            if _secretish(src) or not src.is_file() or src.is_symlink():
                continue
            rel = src.relative_to(repo_root).as_posix()
            yield _arc_ok(rel), src, kind


def _verify_receipt(path: Path) -> str | None:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError(f"unreadable capture receipt {path}: {exc}") from exc
    digest = meta.get("sha256") or (meta.get("storage") or {}).get("sha256")
    if not digest:
        raise BackupError(f"capture receipt missing sha256: {path}")
    storage = meta.get("storage") or {}
    if storage.get("sha256") and storage["sha256"] != meta.get("sha256", storage["sha256"]):
        raise BackupError(f"receipt storage sha != meta sha: {path}")
    return digest


def _scope_document(*, repo_root: Path, archive_dir: Path) -> dict[str, Any]:
    proto_ids: dict[str, Any] = {}
    try:
        from research.sports.live import config as LC
        from research.sports.live.pins import global_pins, protocol_path
        proto_ids = {
            "capture_protocol": LC.PROTOCOL,
            "capture_schema": LC.SCHEMA,
            "protocol_path": str(protocol_path()),
            "pins": global_pins(),
        }
    except Exception as exc:  # identification only
        proto_ids = {"error": str(exc)}
    return {
        "schema": SCOPE_SCHEMA,
        "created_at": _iso_now(),
        "covers": "historical_sports_evidence_recovery",
        "does_not_cover": [
            "original .body files (reconstruct from CAS logical bytes)",
            "data/sports/predictions",
            "data/sports/normalized",
            "data/sports/crosswalk",
            "weather Phase 7 records, receipts, and scores",
            "regenerable HTTP caches",
            "credentials and .env files",
            "the full research codebase",
        ],
        "included": [
            "archived CAS blobs (sports/evidence_blobs_v1)",
            "archive manifests and permanent evidence inventory",
            "baseline-run .meta.json capture receipts",
            "sports phase2 capture_v2 records (evidence references, pins, hashes)",
            "sports phase2 capture_v2_scores settlement records",
            "migration checkpoint and this scope document",
        ],
        "separate_protection_required": [
            "data/sports/predictions (prediction journals)",
            "data/sports/normalized and crosswalk (replay dependencies)",
            "data/weather/phase7 and phase7_historical_replay",
            "git repository / frozen protocol JSON under research/sports/protocols",
        ],
        "authoritative_archive": str(archive_dir),
        "repo_root_recorded_for_provenance_only": str(repo_root),
        "protocol_identifiers": proto_ids,
        "note": (
            "This backup restores historical evidence bytes, receipts, and the "
            "capture/score records that reference them. Replay still needs the "
            "frozen code and normalized dependencies, which are not in this package."
        ),
    }


def _readme() -> str:
    return "\n".join([
        "Kalshi Edge Lab — historical evidence recovery package",
        "Schema: kel_archive_backup_v1",
        "",
        "This package restores historical sports evidence:",
        "  CAS blobs, inventory, manifests, per-run .meta.json receipts,",
        "  phase2 capture records, and settlement score records.",
        "",
        "It does NOT restore prediction journals, normalized history,",
        "weather Phase 7 evidence, or the application source tree.",
        "",
        "Restore:",
        "  python -m research.storage.run backup-restore --packages <this-directory> --dest <empty-archive-dir>",
        "",
        "Then run verify-archive --mode b --archive-dir <dest>.",
        "Do not extract over the authoritative archive.",
        "A copy that remains on the same physical disk as the archive",
        "is not an independent backup.",
        "",
    ])


def create_backup(
    *,
    repo_root: Path = REPO_ROOT,
    archive_dir: Path | None = None,
    dest: Path,
    package_target_bytes: int = PACKAGE_TARGET_BYTES,
) -> dict[str, Any]:
    """Build resumable tar packages under ``dest``. Never writes into the archive."""
    roots = load_roots(repo_root, archive_dir_override=archive_dir)
    archive_dir = archive_dir or roots.archive_dir
    if archive_dir is None:
        raise BackupError("archive not configured")
    archive_dir = Path(archive_dir).resolve()
    dest = Path(dest).resolve()
    if dest == archive_dir or archive_dir in dest.parents or dest in archive_dir.parents:
        raise BackupError("backup dest must not be inside or contain the authoritative archive")
    if os.name == "nt":
        # Staging multi-gigabyte packages on C: is refused when the archive is elsewhere.
        dest_c = (volume_identity(dest).get("anchor") or "").upper().startswith("C")
        arch_c = (volume_identity(archive_dir).get("anchor") or "").upper().startswith("C")
        if dest_c and not arch_c:
            raise BackupError("refusing to stage backup packages on C:")
    dest.mkdir(parents=True, exist_ok=True)
    packages_dir = dest / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)

    inv = archive_dir / ARCHIVE_INV_NAME
    inv_meta_path = archive_dir / ARCHIVE_META_NAME
    if not inv.is_file():
        raise BackupError(f"inventory missing: {inv}")
    inv_sha = _sha_file(inv)
    inv_meta = json.loads(inv_meta_path.read_text(encoding="utf-8")) if inv_meta_path.is_file() else {}
    if inv_meta.get("inventory_sha256") and inv_meta["inventory_sha256"] != inv_sha:
        raise BackupError("inventory checksum does not match inventory meta")
    expected_rows = int(inv_meta.get("rows") or 0)
    expected_runs = int(inv_meta.get("runs") or 0)

    ckpt_path = dest / CHECKPOINT_NAME
    ckpt: dict[str, Any] = {
        "schema": "kel_archive_backup_checkpoint_v1",
        "next_index": 0,
        "next_package": 1,
        "packages": [],
        "counts": {},
        "logical_verified": 0,
        "receipts_verified": 0,
    }
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
    if ckpt.get("complete") and (dest / MANIFEST_NAME).is_file():
        return json.loads((dest / MANIFEST_NAME).read_text(encoding="utf-8"))

    seen_arcs: set[str] = set()
    # seen_arcs for completed prefix only; we don't persist every name (too big).
    # Duplicate detection is within the current run's remaining members plus a
    # streaming set. Persist is impractical at 360k; detect duplicates in one pass
    # of the full iterator while skipping already packaged indexes.
    seen_arcs = set()
    counts: dict[str, int] = dict(ckpt.get("counts") or {})
    logical_verified = int(ckpt.get("logical_verified") or 0)
    receipts_verified = int(ckpt.get("receipts_verified") or 0)
    start = int(ckpt.get("next_index") or 0)
    pkg_i = int(ckpt.get("next_package") or 1)
    packages: list[dict] = list(ckpt.get("packages") or [])

    def _save() -> None:
        ckpt.update({
            "next_index": start_holder[0],
            "next_package": pkg_i,
            "packages": packages,
            "counts": counts,
            "logical_verified": logical_verified,
            "receipts_verified": receipts_verified,
            "updated_at": _iso_now(),
        })
        atomic_write_text(ckpt_path, json.dumps(ckpt, indent=2, sort_keys=True) + "\n")

    start_holder = [start]
    tar: tarfile.TarFile | None = None
    partial: Path | None = None
    written = 0
    entries = 0
    record_index = dest / "recovery_record_index.jsonl"
    if start == 0 and record_index.exists():
        record_index.unlink()

    def _roll() -> None:
        nonlocal tar, partial, written, entries, pkg_i, logical_verified, receipts_verified
        if tar is None or partial is None:
            return
        tar.close()
        tar = None
        digest = _sha_file(partial)
        final = packages_dir / f"volume-{pkg_i:04d}.tar"
        os.replace(partial, final)
        side = {
            "schema": PACKAGE_SCHEMA,
            "name": final.name,
            "sha256": digest,
            "bytes": final.stat().st_size,
            "entries": entries,
        }
        atomic_write_text(Path(str(final) + ".sha256"), digest + "\n")
        atomic_write_text(Path(str(final) + ".complete"), json.dumps(side, sort_keys=True) + "\n")
        packages.append(side)
        pkg_i += 1
        written = 0
        entries = 0
        partial = None
        _save()

    def _open() -> None:
        nonlocal tar, partial
        partial = packages_dir / f"volume-{pkg_i:04d}.tar.partial"
        if partial.exists():
            partial.unlink()
        tar = tarfile.open(partial, "w")

    idx = 0
    try:
        for arc, src, kind in iter_backup_members(repo_root=repo_root, archive_dir=archive_dir):
            if idx < start:
                idx += 1
                continue
            if arc in seen_arcs:
                raise BackupError(f"duplicate backup entry {arc}")
            seen_arcs.add(arc)
            if kind == "cas_blob":
                logical_blob_sha(src)
                logical_verified += 1
            elif kind == "capture_receipt":
                _verify_receipt(src)
                receipts_verified += 1
            elif kind in ("capture_record", "settlement_record"):
                digest = _sha_file(src)
                with open(record_index, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"path": arc, "sha256": digest, "kind": kind}) + "\n")
            if tar is None:
                _open()
            assert tar is not None
            info = tar.gettarinfo(str(src), arcname=arc)
            if info.issym() or info.islnk() or not info.isfile():
                raise BackupError(f"refusing to archive non-regular file {src}")
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            with open(src, "rb") as handle:
                tar.addfile(info, handle)
            written += info.size
            entries += 1
            counts[kind] = counts.get(kind, 0) + 1
            idx += 1
            start_holder[0] = idx
            if idx % 500 == 0:
                print(json.dumps({
                    "event": "backup_progress",
                    "members": idx,
                    "kind": kind,
                    "logical_verified": logical_verified,
                    "receipts_verified": receipts_verified,
                    "package": pkg_i,
                    "package_bytes": written,
                }), flush=True)
            if written >= package_target_bytes:
                _roll()
        if tar is not None:
            _roll()
    except Exception:
        if tar is not None:
            tar.close()
        raise

    entries = 0
    # Metadata volume: scope, readme, record index, checkpoint copy, policy archive_dir only.
    scope = _scope_document(repo_root=repo_root, archive_dir=archive_dir)
    scope["counts"] = counts
    scope["logical_blobs_verified"] = logical_verified
    scope["receipts_verified"] = receipts_verified
    scope["inventory_sha256"] = inv_sha
    scope["inventory_rows"] = expected_rows
    scope["inventory_runs"] = expected_runs
    scope_path = dest / "SCOPE.json"
    readme_path = dest / "RECOVERY.txt"
    atomic_write_text(scope_path, json.dumps(scope, indent=2, sort_keys=True) + "\n")
    atomic_write_text(readme_path, _readme())
    meta_members = [
        ("recovery/SCOPE.json", scope_path),
        ("recovery/README.txt", readme_path),
    ]
    if record_index.is_file():
        meta_members.append(("recovery/record_index.jsonl", record_index))
    ckpt_src = repo_root / CHECKPOINT_REL
    if ckpt_src.is_file():
        meta_members.append(("recovery/migrate_evidence_checkpoint.json", ckpt_src))
    base = repo_root / "data/logs/storage/migrate_baseline_runs.json"
    if base.is_file():
        meta_members.append(("recovery/migrate_baseline_runs.json", base))
    policy = repo_root / "data/logs/storage/storage_policy.local.json"
    if policy.is_file():
        # Copy only non-secret keys.
        raw = json.loads(policy.read_text(encoding="utf-8"))
        safe = {k: raw[k] for k in ("schema", "archive_dir") if k in raw}
        safe_path = dest / "storage_policy.public.json"
        atomic_write_text(safe_path, json.dumps(safe, indent=2, sort_keys=True) + "\n")
        meta_members.append(("recovery/storage_policy.public.json", safe_path))

    partial = packages_dir / f"volume-{pkg_i:04d}.tar.partial"
    with tarfile.open(partial, "w") as meta_tar:
        for arc, src in meta_members:
            _arc_ok(arc)
            info = meta_tar.gettarinfo(str(src), arcname=arc)
            with open(src, "rb") as handle:
                meta_tar.addfile(info, handle)
            entries += 1
    digest = _sha_file(partial)
    final = packages_dir / f"volume-{pkg_i:04d}.tar"
    os.replace(partial, final)
    side = {
        "schema": PACKAGE_SCHEMA,
        "name": final.name,
        "sha256": digest,
        "bytes": final.stat().st_size,
        "entries": entries,
        "role": "metadata",
    }
    atomic_write_text(Path(str(final) + ".sha256"), digest + "\n")
    atomic_write_text(Path(str(final) + ".complete"), json.dumps(side, sort_keys=True) + "\n")
    packages.append(side)

    manifest = {
        "schema": BACKUP_SCHEMA,
        "created_at": _iso_now(),
        "archive_dir": str(archive_dir),
        "dest": str(dest),
        "inventory_sha256": inv_sha,
        "inventory_rows": expected_rows,
        "inventory_runs": expected_runs,
        "logical_blobs_verified": logical_verified,
        "receipts_verified": receipts_verified,
        "counts": counts,
        "packages": packages,
        "package_sha256": {p["name"]: p["sha256"] for p in packages},
        "scope": SCOPE_SCHEMA,
        "independent_backup": False,
        "independent_backup_note": "Staging location is not a separate failure domain until copied and re-verified elsewhere.",
    }
    # Manifest checksum over canonical package list.
    blob = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["manifest_sha256"] = hashlib.sha256(blob).hexdigest()
    atomic_write_text(dest / MANIFEST_NAME, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    ckpt["complete"] = True
    ckpt["packages"] = packages
    _save()
    return manifest


def verify_packages(dest: Path) -> dict[str, Any]:
    dest = Path(dest)
    manifest_path = dest / MANIFEST_NAME
    if not manifest_path.is_file():
        raise BackupError(f"missing {MANIFEST_NAME}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != BACKUP_SCHEMA:
        raise BackupError(f"unexpected backup schema {manifest.get('schema')}")
    problems = []
    names = []
    for pkg in manifest.get("packages") or []:
        name = pkg["name"]
        names.append(name)
        path = dest / "packages" / name
        complete = Path(str(path) + ".complete")
        side = dest / "packages" / (name + ".sha256")
        if not path.is_file():
            problems.append(f"missing package {name}")
            continue
        if not complete.is_file():
            problems.append(f"missing completion marker {name}")
        digest = _sha_file(path)
        if digest != pkg.get("sha256"):
            problems.append(f"checksum mismatch {name}")
        if side.is_file() and side.read_text(encoding="utf-8").strip() != digest:
            problems.append(f"sidecar mismatch {name}")
    if len(names) != len(set(names)):
        problems.append("duplicate package names in manifest")
    # Sequence gaps
    expected = [f"volume-{i:04d}.tar" for i in range(1, len(names) + 1)]
    if sorted(names) != sorted(expected):
        problems.append(f"package sequence gap or extra: {names}")
    return {"ok": not problems, "problems": problems, "packages": len(names), "manifest": manifest}


def _safe_extract(tar: tarfile.TarFile, dest: Path, *, counters: dict[str, int]) -> None:
    dest = dest.resolve()
    for member in tar:
        arc = _check_member(member)
        counters["entries"] = counters.get("entries", 0) + 1
        if counters["entries"] > MAX_EXTRACT_ENTRIES:
            raise BackupError("extraction entry limit exceeded")
        target = (dest / arc).resolve()
        if dest != target and dest not in target.parents:
            raise BackupError(f"entry escapes destination: {arc}")
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        counters["bytes"] = counters.get("bytes", 0) + int(member.size)
        if counters["bytes"] > MAX_EXTRACT_BYTES:
            raise BackupError("extraction byte limit exceeded")
        if target.exists():
            raise BackupError(f"duplicate or conflicting path on extract: {arc}")
        target.parent.mkdir(parents=True, exist_ok=True)
        src = tar.extractfile(member)
        if src is None:
            raise BackupError(f"unreadable member {arc}")
        partial = target.with_suffix(target.suffix + ".partial")
        with open(partial, "wb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(partial, target)


def restore_backup(
    *,
    packages_dir: Path,
    dest: Path,
    authoritative_archive: Path | None = None,
    approve_overwrite: bool = False,
) -> dict[str, Any]:
    """Restore into ``dest``. Refuses the authoritative archive."""
    packages_dir = Path(packages_dir).resolve()
    dest = Path(dest).resolve()
    report = verify_packages(packages_dir)
    if not report["ok"]:
        raise BackupError("package verification failed: " + "; ".join(report["problems"]))
    roots = load_roots()
    auth = Path(authoritative_archive or roots.archive_dir or "").resolve() if (authoritative_archive or (roots.archive_dir)) else None
    if auth is not None and dest == auth:
        raise BackupError("refusing to restore over the authoritative archive")
    if dest.exists() and any(dest.iterdir()) and not approve_overwrite:
        raise BackupError(f"{dest} is not empty; refusing overwrite")
    dest.mkdir(parents=True, exist_ok=True)
    ckpt_path = dest / ".restore_checkpoint.json"
    done = set()
    if ckpt_path.is_file():
        done = set(json.loads(ckpt_path.read_text(encoding="utf-8")).get("packages") or [])
    manifest = report["manifest"]
    counters = {"entries": 0, "bytes": 0}
    for pkg in manifest["packages"]:
        name = pkg["name"]
        if name in done:
            continue
        path = packages_dir / "packages" / name
        digest = _sha_file(path)
        if digest != pkg["sha256"]:
            raise BackupError(f"checksum changed before extract: {name}")
        with tarfile.open(path, "r") as tar:
            _safe_extract(tar, dest, counters=counters)
        done.add(name)
        atomic_write_text(ckpt_path, json.dumps({"packages": sorted(done)}) + "\n")
    return {
        "schema": "kel_archive_backup_restore_v1",
        "dest": str(dest),
        "packages": len(done),
        "entries": counters["entries"],
        "bytes": counters["bytes"],
        "inventory_sha256": manifest.get("inventory_sha256"),
        "inventory_rows": manifest.get("inventory_rows"),
        "inventory_runs": manifest.get("inventory_runs"),
    }


def assess_independent_backup(*, backup_dest: Path, archive_dir: Path) -> dict[str, Any]:
    """True only when a verified copy exists on a different failure domain.

    This function never treats a Boolean in a status file as proof. It records
    that staging on the archive volume is not independent. An off-domain copy
    is not created here.
    """
    ident_backup = volume_identity(backup_dest) if Path(backup_dest).exists() else {}
    ident_archive = volume_identity(archive_dir)
    same = same_failure_domain(backup_dest, archive_dir) if Path(backup_dest).exists() else True
    return {
        "schema": "kel_independent_backup_status_v1",
        "assessed_at": _iso_now(),
        "independent_backup_verified": False,
        "reason": (
            "backup packages share the archive volume failure domain"
            if same else
            "an off-domain copy was not created or re-verified in this run"
        ),
        "same_failure_domain_as_archive": same,
        "archive_volume": ident_archive,
        "staging_volume": ident_backup,
        "requirements": [
            "copy packages to a different physical device or remote store",
            "recompute every package sha256 at that destination",
            "confirm manifest match, required files, and a Mode B restore there",
            "record destination identity and verification time",
            "re-check checksums again at retirement preflight (status files are not proof)",
        ],
        "uploaded": False,
        "copied_off_domain": False,
    }
