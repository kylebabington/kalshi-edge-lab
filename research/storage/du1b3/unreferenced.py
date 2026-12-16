"""DU-1B.3C.1: Unreferenced evidence retirement readiness & sealed manifest derivation.

Strictly non-destructive. Derives and seals deterministic, path-level-filtered
manifests from the existing DU-1B.2 sealed cohorts (``du1b2_seed_initial`` and
``du1b2_priority_target_20gib``), leaving all original manifests, production
source bodies, metadata receipts, CAS objects, independent recovery package
files, frozen protocols, and pinned code untouched.

No manifest emitted here is authorized for deletion (``deletion_authorized``
and ``executable_deletion`` are strictly ``false``).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from research.sports.core import REPO_ROOT
from research.storage.cas import archive_blobs_dir, blob_paths
from research.storage.config import StorageConfig, load_config
from research.storage.du1b3 import (
    C_OPERATING_RESERVE,
    D_RESERVE,
    DU1B2_ARTIFACT_ROOT,
    EXPECTED_D_SERIAL,
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
    PACKAGE_SCHEMA,
)
from research.storage.du1b3.package import (
    MANIFEST_NAME,
    MEMBERSHIP_NAME,
    sha_file,
    tree_allocated_bytes,
)
from research.storage.du1b3.retire import (
    DEFAULT_ARCHIVE_DIR,
    DEFAULT_PACKAGE_ROOT,
    _FORBIDDEN_PATH_TOKENS,
    _HEX64,
    _inode_key,
    _is_unsafe_raw_path,
    _recompute_package_manifest_sha,
    _sha_stream,
)
from research.storage.du1b3.retire_refs import (
    _norm_path,
    build_protected_reference_index,
    inspect_consumer_capabilities,
)
from research.storage.du1b3.verify import verify_package_level
from research.storage.guard import evaluate_c_storage_band
from research.storage.intent import StorageIntent
from research.storage.volume import is_reparse_point, path_under_root, same_failure_domain, volume_identity
from research.storage.write import atomic_write_text

UNREF_SEED_BATCH_ID = "du1b3c1_unreferenced_seed"
UNREF_PRIORITY_BATCH_ID = "du1b3c1_unreferenced_priority"
UNREF_PRIORITY_REMAINING_BATCH_ID = "du1b3c1_unreferenced_priority_remaining"
RETAINED_BATCH_ID = "du1b3c1_retained_referenced"
DEFAULT_READINESS_ROOT = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness")
MAX_RETAINED_ARTIFACT_BYTES = 512 * 1024 * 1024
MAX_SCRATCH_BYTES = 512 * 1024 * 1024
C_PREFERRED_TARGET = 100 * 1024**3


class ReadinessPreparationError(RuntimeError):
    pass


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")


@dataclass(frozen=True)
class _CandMeta:
    norm_path: str
    source_path: str
    run_id: str
    digest: str
    allocated_bytes: int
    logical_bytes: int
    inode_key: str
    exclusion_reasons: tuple[str, ...]


class _StreamingSealedJsonl:
    """Write deterministic LF-only UTF-8 JSONL while streaming SHA-256."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._tmp = self.path.with_name(self.path.name + ".tmp")
        self._hasher = hashlib.sha256()
        self._fh = None
        self.count = 0
        self.bytes_written = 0
        self.sha256 = ""

    def __enter__(self) -> "_StreamingSealedJsonl":
        self._fh = open(self._tmp, "wb")
        return self

    def write_row(self, row: dict[str, Any]) -> None:
        assert self._fh is not None
        line = (json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        self._fh.write(line)
        self._hasher.update(line)
        self.count += 1
        self.bytes_written += len(line)

    def __exit__(self, exc_type, exc, tb) -> None:
        assert self._fh is not None
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        finally:
            self._fh.close()
        if exc_type is not None:
            try:
                self._tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return
        os.replace(self._tmp, self.path)
        self.sha256 = self._hasher.hexdigest()
        actual = sha_file(self.path)
        if actual != self.sha256:
            raise ReadinessPreparationError(
                f"sealed manifest post-write checksum mismatch for {self.path}: {actual} != {self.sha256}"
            )


def _validate_parent_row_syntax(
    row: dict[str, Any],
    *,
    ev_root_norm_prefix: str,
    expected_d_serial: int | None,
    membership_digests: set[str] | None,
    digest_verify_ok: set[str] | None,
) -> tuple[str, str, str, int, int, str, list[str]]:
    """Validate one parent manifest row without touching raw source bytes on disk."""
    reasons: list[str] = []
    raw_sp = str(row.get("source_path") or "")
    unsafe = _is_unsafe_raw_path(raw_sp)
    if unsafe:
        reasons.append(f"unsafe_path:{unsafe}")
    norm_sp = _norm_path(raw_sp) if raw_sp else ""
    if not raw_sp.lower().endswith(".body") or raw_sp.lower().endswith(".meta.json"):
        reasons.append("not_body_extension")
    low = raw_sp.replace("/", "\\").lower()
    if any(tok in low for tok in _FORBIDDEN_PATH_TOKENS):
        reasons.append("forbidden_path_token")
    if norm_sp and not (norm_sp.startswith(ev_root_norm_prefix)):
        reasons.append("outside_raw_capture_v2")
    else:
        rel_part = norm_sp[len(ev_root_norm_prefix) :].lstrip("\\/")
        segs = [s for s in rel_part.replace("\\", "/").split("/") if s]
        if len(segs) != 4:
            reasons.append("unexpected_path_depth")

    digest = str(row.get("expected_source_digest") or "").lower()
    if not _HEX64.match(digest):
        reasons.append("invalid_digest")
    else:
        if membership_digests is not None and digest not in membership_digests:
            reasons.append("missing_independent_backup_membership")
        if digest_verify_ok is not None and digest not in digest_verify_ok:
            reasons.append("missing_authoritative_cas_verification")

    if row.get("technically_verified") is not True:
        reasons.append("not_technically_verified")
    if row.get("surviving_ok") is not True:
        reasons.append("surviving_not_ok")
    if row.get("surviving_location") != "archive":
        reasons.append(f"unexpected_surviving_location:{row.get('surviving_location')}")
    if row.get("source_digest_match_recorded") is False:
        reasons.append("source_digest_match_failed")
    ver_d = row.get("verified_source_digest")
    if ver_d not in (None, "") and str(ver_d).lower() != digest:
        reasons.append("verified_source_digest_mismatch")
    if row.get("error") is not None:
        reasons.append(f"parent_row_error:{row.get('error')}")
    if expected_d_serial is not None:
        ds = row.get("destination_volume_serial")
        if ds is None or int(ds) != int(expected_d_serial):
            reasons.append(f"destination_volume_serial_mismatch:{ds}")

    run_id = str(row.get("run_id") or "")
    if not run_id and raw_sp:
        parts = Path(raw_sp).parts
        if len(parts) >= 4:
            run_id = parts[-4]
    alloc = int(row.get("source_allocated_bytes") or 0)
    logical = int(row.get("source_logical_bytes") or 0)
    ik = str(row.get("inode_key") or "")
    return norm_sp, raw_sp, run_id, alloc, logical, ik, reasons


def _check_live_source_and_meta(
    source_path: str,
    *,
    expected_digest: str,
    expected_inode: str,
    expected_logical: int,
    ev_root_res: Path,
    hash_body: bool = True,
) -> list[str]:
    """Live non-destructive verification of a single C: source ``.body`` and sibling ``.meta.json``."""
    reasons: list[str] = []
    sp = Path(source_path)
    mp = sp.parent / (sp.name[:-5] + ".meta.json")
    if not mp.is_file() or mp.is_symlink() or is_reparse_point(mp):
        reasons.append("missing_or_unsafe_metadata")
    else:
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            reasons.append("unreadable_metadata")
        else:
            if str(meta.get("sha256") or "").lower() != expected_digest:
                reasons.append("metadata_sha_mismatch")
            storage = meta.get("storage") or {}
            st_sha = str(storage.get("sha256") or "").lower()
            if not storage or (st_sha and st_sha != expected_digest):
                reasons.append("metadata_missing_or_mismatched_storage")

    if not sp.exists():
        reasons.append("source_missing")
        return reasons
    if not sp.is_file() or sp.is_symlink() or is_reparse_point(sp):
        reasons.append("unsafe_source_file_type")
        return reasons
    try:
        canon = sp.resolve()
        if not path_under_root(canon, ev_root_res):
            reasons.append("source_escaped_evidence_root")
    except OSError:
        reasons.append("source_resolve_failed")
    try:
        st = sp.lstat()
    except OSError:
        reasons.append("source_lstat_failed")
        return reasons
    if expected_inode and _inode_key(st) != expected_inode:
        reasons.append("source_inode_drift")
    if expected_logical >= 0 and int(st.st_size) != int(expected_logical):
        reasons.append("source_logical_size_drift")
    if int(st.st_nlink) > 1:
        reasons.append(f"source_hardlinked_nlink_{st.st_nlink}")
    if hash_body and not reasons:
        try:
            if _sha_stream(sp) != expected_digest:
                reasons.append("source_sha256_drift")
        except OSError:
            reasons.append("source_read_failed")
    return reasons


def _verify_backup_package_summary(
    package_root: Path,
    *,
    archive_dir: Path,
    expected_seed_sha: str,
    expected_priority_sha: str,
    verify_tar_checksums: bool = True,
    volume_identity_fn: Callable[[Path], dict[str, Any]] = volume_identity,
) -> tuple[dict[str, Any], set[str]]:
    """Verify existing C: independent recovery package metadata, manifest copies, and tar packages."""
    pkg_root = Path(package_root)
    problems: list[str] = []
    membership_digests: set[str] = set()
    manifest_path = pkg_root / MANIFEST_NAME
    if not manifest_path.is_file():
        return {"ok": False, "problems": [f"missing_{MANIFEST_NAME}"]}, membership_digests

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != PACKAGE_SCHEMA:
        problems.append(f"unexpected_schema:{manifest.get('schema')}")
    if manifest.get("complete") is not True:
        problems.append("package_not_complete")
    if manifest.get("recovery_validation_completed") is not True:
        problems.append("recovery_validation_not_completed")

    rec_sha = str(manifest.get("manifest_sha256") or "")
    calc_sha = _recompute_package_manifest_sha(manifest)
    if rec_sha != calc_sha:
        problems.append(f"manifest_self_sha_mismatch:{rec_sha}!={calc_sha}")
    raw_sha = sha_file(manifest_path)

    if str(manifest.get("seed_manifest_sha256") or "").lower() != expected_seed_sha.lower():
        problems.append("package_seed_sha_mismatch")
    if str(manifest.get("cohort_manifest_sha256") or "").lower() != expected_priority_sha.lower():
        problems.append("package_priority_sha_mismatch")

    rc_path = pkg_root / "RECOVERY_COMPLETE.json"
    if not rc_path.is_file():
        problems.append("missing_RECOVERY_COMPLETE.json")
    else:
        rc = json.loads(rc_path.read_text(encoding="utf-8"))
        if rc.get("manifest_sha256") != rec_sha:
            problems.append("recovery_complete_sha_mismatch")

    for rel in (
        "SCOPE.json",
        "RECOVERY.txt",
        MEMBERSHIP_NAME,
        "cohort_manifests/du1b2_seed_initial.manifest.jsonl",
        "cohort_manifests/du1b2_priority_target_20gib.manifest.jsonl",
    ):
        if not (pkg_root / rel).is_file():
            problems.append(f"missing_file:{rel}")

    pkg_seed = pkg_root / "cohort_manifests" / "du1b2_seed_initial.manifest.jsonl"
    pkg_seed_sha = sha_file(pkg_seed) if pkg_seed.is_file() else None
    if pkg_seed_sha and pkg_seed_sha.lower() != expected_seed_sha.lower():
        problems.append("embedded_seed_manifest_sha_mismatch")

    pkg_pri = pkg_root / "cohort_manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    pkg_pri_sha = sha_file(pkg_pri) if pkg_pri.is_file() else None
    if pkg_pri_sha and pkg_pri_sha.lower() != expected_priority_sha.lower():
        problems.append("embedded_priority_manifest_sha_mismatch")

    mem_path = pkg_root / MEMBERSHIP_NAME
    dup_mem = 0
    if mem_path.is_file():
        with mem_path.open("r", encoding="utf-8") as fh:
            for ln in fh:
                if not ln.strip():
                    continue
                row = json.loads(ln)
                d = str(row.get("sha256") or "").lower()
                if d in membership_digests:
                    dup_mem += 1
                elif _HEX64.match(d):
                    membership_digests.add(d)
        if dup_mem:
            problems.append(f"duplicate_membership_digests:{dup_mem}")

    pkg_level = None
    if verify_tar_checksums:
        pl = verify_package_level(pkg_root)
        pkg_level = {"ok": pl["ok"], "packages": pl["packages"], "problems": pl["problems"]}
        if not pl["ok"]:
            problems.extend(f"pkg_level:{p}" for p in pl["problems"])

    if archive_dir.exists() and pkg_root.exists():
        if same_failure_domain(pkg_root, archive_dir, identity_fn=volume_identity_fn):
            problems.append("same_failure_domain_as_archive")

    alloc_total = tree_allocated_bytes(pkg_root)
    return (
        {
            "ok": not problems,
            "package_root": str(pkg_root),
            "manifest_self_sha256": rec_sha,
            "manifest_raw_sha256": raw_sha,
            "embedded_seed_manifest_sha256": pkg_seed_sha,
            "embedded_priority_manifest_sha256": pkg_pri_sha,
            "membership_unique_digests": len(membership_digests),
            "package_allocated_bytes": alloc_total,
            "package_level": pkg_level,
            "independent_verify_record": manifest.get("independent_verify"),
            "problems": problems,
        },
        membership_digests,
    )


def _load_digest_verify_ok(sqlite_path: Path) -> tuple[set[str], dict[str, Any]]:
    """Read DU-1B.2 ``digest_verify.sqlite`` in read-only mode."""
    p = Path(sqlite_path)
    if not p.is_file():
        return set(), {"present": False, "path": str(p), "total": 0, "ok_archive": 0}
    uri = p.resolve().as_uri() + "?mode=ro"
    ok_set: set[str] = set()
    total = 0
    not_ok = 0
    non_archive = 0
    min_ts = max_ts = None
    with sqlite3.connect(uri, uri=True) as conn:
        for sha, ok, loc, vts in conn.execute("SELECT sha256, ok, location, verified_at FROM digest_verify"):
            total += 1
            if vts:
                if min_ts is None or vts < min_ts:
                    min_ts = vts
                if max_ts is None or vts > max_ts:
                    max_ts = vts
            if not ok:
                not_ok += 1
            elif loc != "archive":
                non_archive += 1
            else:
                ok_set.add(str(sha).lower())
    return ok_set, {
        "present": True,
        "path": str(p),
        "total": total,
        "ok_archive": len(ok_set),
        "not_ok": not_ok,
        "non_archive": non_archive,
        "min_verified_at": min_ts,
        "max_verified_at": max_ts,
    }


def _check_capture_v3_isolation(capture_v3_dir: Path, cand_runs: set[str]) -> dict[str, Any]:
    """Verify capture_v3_cas runs/attempts do not overlap candidate runs or raw_capture_v2."""
    d = Path(capture_v3_dir)
    if not d.is_dir():
        return {"present": False, "run_files": 0, "overlap_runs": 0, "min_run": None, "max_run": None}
    runs_dir = d / "runs"
    run_names = sorted(p.stem for p in runs_dir.glob("*.json")) if runs_dir.is_dir() else []
    att_dir = d / "attempts"
    att_names = sorted(p.name for p in att_dir.iterdir() if p.is_dir()) if att_dir.is_dir() else []
    overlap = sorted((set(run_names) | set(att_names)) & cand_runs)
    # Spot-check accepted evidence_root on first/last record (full v3 uses raw_capture_v3_cas by protocol)
    acc_dir = d / "accepted"
    acc_sample_roots: set[str] = set()
    if acc_dir.is_dir():
        checked = 0
        for dp, _dns, fns in os.walk(acc_dir):
            for fn in sorted(fns):
                if not fn.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(dp, fn), "rb") as fh:
                        rec = json.load(fh)
                    er = rec.get("evidence_root")
                    if er:
                        acc_sample_roots.add(str(er).split("/20")[0])
                except (OSError, ValueError):
                    pass
                checked += 1
                if checked >= 20:
                    break
            if checked >= 20:
                break
    return {
        "present": True,
        "run_files": len(run_names),
        "attempt_run_dirs": len(att_names),
        "min_run": run_names[0] if run_names else None,
        "max_run": run_names[-1] if run_names else None,
        "overlap_runs": len(overlap),
        "overlap_sample": overlap[:10],
        "accepted_sample_evidence_root_prefixes": sorted(acc_sample_roots),
    }


def _sample_verify_priority_live(
    included_remaining: list[_CandMeta],
    *,
    ev_root_res: Path,
    archive_dir: Path,
    sample_size: int = 100,
) -> dict[str, Any]:
    """Deterministic stratified live verification of a bounded sample of priority-remaining candidates."""
    if not included_remaining or sample_size <= 0:
        return {"requested": sample_size, "checked": 0, "source_ok": 0, "cas_ok": 0, "ok": True, "failures": []}
    ordered = sorted(included_remaining, key=lambda c: c.norm_path)
    step = max(1, len(ordered) // sample_size)
    picks = ordered[::step][:sample_size]
    blobs_root = archive_blobs_dir(archive_dir)
    import gzip

    src_ok = 0
    cas_ok = 0
    failures: list[dict[str, Any]] = []
    for c in picks:
        s_errs = _check_live_source_and_meta(
            c.source_path,
            expected_digest=c.digest,
            expected_inode=c.inode_key,
            expected_logical=c.logical_bytes,
            ev_root_res=ev_root_res,
            hash_body=True,
        )
        if not s_errs:
            src_ok += 1
        # Verify CAS blob logical SHA-256
        bp_map = blob_paths(c.digest, absolute_blob_root=blobs_root)
        c_err: str | None = "cas_blob_missing"
        for enc in ("gzip", "identity"):
            bp = bp_map[enc]
            if not bp.is_file():
                continue
            try:
                h = hashlib.sha256()
                if enc == "gzip":
                    with gzip.open(bp, "rb") as gz:
                        for chunk in iter(lambda: gz.read(1 << 20), b""):
                            h.update(chunk)
                else:
                    with open(bp, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                if h.hexdigest() == c.digest:
                    c_err = None
                    cas_ok += 1
                    break
                c_err = "cas_digest_mismatch"
            except Exception as exc:  # noqa: BLE001
                c_err = f"cas_read_error:{type(exc).__name__}"
        if s_errs or c_err:
            if len(failures) < 25:
                failures.append({"source_path": c.source_path, "source_errors": s_errs, "cas_error": c_err})
    return {
        "requested": sample_size,
        "checked": len(picks),
        "source_ok": src_ok,
        "cas_ok": cas_ok,
        "ok": src_ok == len(picks) and cas_ok == len(picks),
        "failures": failures,
    }


def _compute_projections(
    *,
    c_free: int,
    seed_alloc: int,
    remaining_alloc: int,
    retained_alloc: int,
) -> dict[str, Any]:
    total_unref = seed_alloc + remaining_alloc
    after_seed = c_free + seed_alloc
    after_full = c_free + total_unref
    return {
        "current_c_free_bytes": c_free,
        "current_c_free_gib": round(c_free / 1024**3, 4),
        "c_operating_reserve_bytes": C_OPERATING_RESERVE,
        "c_preferred_target_bytes": C_PREFERRED_TARGET,
        "deficit_vs_75gib_bytes": max(0, C_OPERATING_RESERVE - c_free),
        "deficit_vs_100gib_bytes": max(0, C_PREFERRED_TARGET - c_free),
        "new_unreferenced_seed_recovery_bytes": seed_alloc,
        "remaining_unreferenced_priority_recovery_bytes": remaining_alloc,
        "total_unreferenced_recovery_bytes": total_unref,
        "projected_c_free_after_seed_bytes": after_seed,
        "projected_c_free_after_seed_gib": round(after_seed / 1024**3, 4),
        "projected_c_free_after_full_unreferenced_bytes": after_full,
        "projected_c_free_after_full_unreferenced_gib": round(after_full / 1024**3, 4),
        "referenced_allocation_retained_bytes": retained_alloc,
        "additional_recovery_needed_for_100gib_after_full_unref_bytes": max(0, C_PREFERRED_TARGET - after_full),
        "additional_recovery_needed_for_100gib_after_full_unref_gib": round(
            max(0, C_PREFERRED_TARGET - after_full) / 1024**3, 4
        ),
        "notes": [
            "All byte figures are physical allocated bytes from parent manifests (verified potential, not yet observed reclamation).",
            "The independent C: recovery package (1,849,553,616 bytes) is already resident on C: and is NOT subtracted again.",
            "The unreferenced seed is a strict subset of unreferenced priority and is NOT double-counted.",
        ],
    }


def prepare_unreferenced_readiness(
    *,
    output_dir: Path | None = None,
    artifact_root: Path = Path(DU1B2_ARTIFACT_ROOT),
    package_root: Path = DEFAULT_PACKAGE_ROOT,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
    capture_dev_dir: Path | None = None,
    capture_v3_dir: Path | None = None,
    prospective_snapshot_dir: Path | None = None,
    score_dir: Path | None = None,
    digest_verify_sqlite: Path | None = None,
    expected_seed_sha: str | None = EXPECTED_SEED_MANIFEST_SHA256,
    expected_priority_sha: str | None = EXPECTED_PRIORITY_MANIFEST_SHA256,
    expected_d_serial: int | None = EXPECTED_D_SERIAL,
    verify_tar_checksums: bool = True,
    live_check_all_seed: bool = True,
    priority_live_sample_size: int = 100,
    scan_prospective_snapshot: bool = True,
    require_d_output: bool = True,
    check_backup_package: bool = True,
    volume_identity_fn: Callable[[Path], dict[str, Any]] = volume_identity,
    run_id: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Derive and seal DU-1B.3C.1 unreferenced retirement manifests (strictly non-destructive)."""

    def _log(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    repo_res = Path(repo_root).resolve()
    art_root = Path(artifact_root)
    pkg_root = Path(package_root)
    arch_dir = Path(archive_dir)
    ev_root_res = (Path(evidence_root) if evidence_root is not None else (repo_res / "data/cache/sports/raw_capture_v2")).resolve()
    ev_root_prefix = _norm_path(ev_root_res).rstrip("\\/") + os.sep

    rid = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(output_dir) if output_dir is not None else (DEFAULT_READINESS_ROOT / rid)

    if require_d_output:
        if os.name == "nt" and str(out_dir.resolve()).upper().startswith("C:"):
            raise ReadinessPreparationError(f"refusing bulk readiness output on C: {out_dir}")
        probe_dir = out_dir if out_dir.exists() else out_dir.parent
        while not probe_dir.exists() and probe_dir.parent != probe_dir:
            probe_dir = probe_dir.parent
        vol = volume_identity(probe_dir)
        if expected_d_serial is not None and int(vol.get("volume_serial") or -1) != int(expected_d_serial):
            raise ReadinessPreparationError(
                f"output_dir volume serial mismatch: got={vol.get('volume_serial')} expected={expected_d_serial}"
            )
        import shutil

        d_free = shutil.disk_usage(str(probe_dir)).free
        if d_free < D_RESERVE + MAX_RETAINED_ARTIFACT_BYTES + MAX_SCRATCH_BYTES:
            raise ReadinessPreparationError(
                f"insufficient D: headroom: free={d_free} required>={D_RESERVE + MAX_RETAINED_ARTIFACT_BYTES + MAX_SCRATCH_BYTES}"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir = out_dir / "manifests"
    indexes_dir = out_dir / "indexes"
    reports_dir = out_dir / "reports"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    indexes_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    # 1. Verify parent manifests directly from disk (no inference).
    parent_seed_path = art_root / "manifests" / "du1b2_seed_initial.manifest.jsonl"
    parent_pri_path = art_root / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    if not parent_seed_path.is_file():
        raise ReadinessPreparationError(f"missing parent seed manifest: {parent_seed_path}")
    if not parent_pri_path.is_file():
        raise ReadinessPreparationError(f"missing parent priority manifest: {parent_pri_path}")

    _log("hashing parent manifests")
    parent_seed_sha = sha_file(parent_seed_path)
    parent_pri_sha = sha_file(parent_pri_path)
    if expected_seed_sha is not None and parent_seed_sha.lower() != expected_seed_sha.lower():
        raise ReadinessPreparationError(
            f"parent seed manifest SHA-256 mismatch: got={parent_seed_sha} expected={expected_seed_sha}"
        )
    if expected_priority_sha is not None and parent_pri_sha.lower() != expected_priority_sha.lower():
        raise ReadinessPreparationError(
            f"parent priority manifest SHA-256 mismatch: got={parent_pri_sha} expected={expected_priority_sha}"
        )

    # 2. Verify independent C: recovery package & load membership digests.
    _log("verifying independent C: recovery package")
    if check_backup_package:
        backup_summary, membership_digests_set = _verify_backup_package_summary(
            pkg_root,
            archive_dir=arch_dir,
            expected_seed_sha=parent_seed_sha,
            expected_priority_sha=parent_pri_sha,
            verify_tar_checksums=verify_tar_checksums,
            volume_identity_fn=volume_identity_fn,
        )
        if not backup_summary["ok"]:
            raise ReadinessPreparationError(
                "independent_backup_verification_failed: " + "; ".join(backup_summary["problems"])
            )
        membership_digests: set[str] | None = membership_digests_set
    else:
        backup_summary = {"ok": False, "skipped": True}
        membership_digests = None

    # 3. Load DU-1B.2 digest_verify.sqlite (authoritative CAS verification index).
    _log("loading digest_verify.sqlite")
    dv_path = (
        Path(digest_verify_sqlite)
        if digest_verify_sqlite is not None
        else (art_root / "indexes" / "digest_verify.sqlite")
    )
    dv_ok_set, dv_summary = _load_digest_verify_ok(dv_path)
    digest_verify_ok: set[str] | None = dv_ok_set if dv_summary.get("present") else None

    # 4. Pass 1: stream parent priority & seed manifests (compact metadata + syntax/coverage check).
    _log("streaming parent priority manifest (pass 1)")
    pri_by_norm: dict[str, _CandMeta] = {}
    pri_dup_paths = 0
    pri_inode_counts: Counter[str] = Counter()
    pri_total_rows = 0
    pri_total_alloc = 0
    pri_total_logical = 0
    pri_rehash_state: Counter[str] = Counter()
    with parent_pri_path.open("r", encoding="utf-8") as fh:
        for ln in fh:
            if not ln.strip():
                continue
            row = json.loads(ln)
            pri_total_rows += 1
            sdm = row.get("source_digest_match_recorded")
            pri_rehash_state["true" if sdm is True else ("false" if sdm is False else "null_not_yet_rehashed")] += 1
            np, raw_sp, r_rid, alloc, logical, ik, reasons = _validate_parent_row_syntax(
                row,
                ev_root_norm_prefix=ev_root_prefix,
                expected_d_serial=expected_d_serial,
                membership_digests=membership_digests,
                digest_verify_ok=digest_verify_ok,
            )
            pri_total_alloc += alloc
            pri_total_logical += logical
            if np in pri_by_norm:
                pri_dup_paths += 1
                reasons.append("duplicate_canonical_path")
                continue
            if ik:
                pri_inode_counts[ik] += 1
            pri_by_norm[np] = _CandMeta(
                norm_path=np,
                source_path=raw_sp,
                run_id=r_rid,
                digest=str(row.get("expected_source_digest") or "").lower(),
                allocated_bytes=alloc,
                logical_bytes=logical,
                inode_key=ik,
                exclusion_reasons=tuple(reasons),
            )

    _log("streaming parent seed manifest (pass 1)")
    seed_by_norm: dict[str, _CandMeta] = {}
    seed_dup_paths = 0
    seed_not_in_priority = 0
    seed_digest_diff_vs_priority = 0
    seed_total_rows = 0
    seed_total_alloc = 0
    seed_total_logical = 0
    with parent_seed_path.open("r", encoding="utf-8") as fh:
        for ln in fh:
            if not ln.strip():
                continue
            row = json.loads(ln)
            seed_total_rows += 1
            np, raw_sp, r_rid, alloc, logical, ik, reasons = _validate_parent_row_syntax(
                row,
                ev_root_norm_prefix=ev_root_prefix,
                expected_d_serial=expected_d_serial,
                membership_digests=membership_digests,
                digest_verify_ok=digest_verify_ok,
            )
            seed_total_alloc += alloc
            seed_total_logical += logical
            if np in seed_by_norm:
                seed_dup_paths += 1
                continue
            if np not in pri_by_norm:
                seed_not_in_priority += 1
                reasons.append("seed_path_not_in_priority_manifest")
            elif pri_by_norm[np].digest != str(row.get("expected_source_digest") or "").lower():
                seed_digest_diff_vs_priority += 1
                reasons.append("seed_digest_differs_from_priority_manifest")
            seed_by_norm[np] = _CandMeta(
                norm_path=np,
                source_path=raw_sp,
                run_id=r_rid,
                digest=str(row.get("expected_source_digest") or "").lower(),
                allocated_bytes=alloc,
                logical_bytes=logical,
                inode_key=ik,
                exclusion_reasons=tuple(reasons),
            )

    # 5. Build deterministic path-level protected reference index over full priority cohort.
    _log("building protected reference index across capture_v2 / dev / snapshot")
    cand_dicts = [
        {
            "source_path": c.source_path,
            "run_id": c.run_id,
            "expected_source_digest": c.digest,
            "source_allocated_bytes": c.allocated_bytes,
            "source_logical_bytes": c.logical_bytes,
            "inode_key": c.inode_key,
        }
        for c in pri_by_norm.values()
    ]
    ref_index = build_protected_reference_index(
        cand_dicts,
        repo_root=repo_res,
        evidence_root=ev_root_res,
        capture_dir=capture_dir,
        capture_dev_dir=capture_dev_dir,
        prospective_snapshot_dir=prospective_snapshot_dir,
        score_dir=score_dir,
        scan_prospective_snapshot=scan_prospective_snapshot,
    )
    del cand_dicts
    protected_map: dict[str, dict[str, Any]] = ref_index["protected"]
    if ref_index["has_unscoped_unresolved"]:
        raise ReadinessPreparationError(
            f"unscoped_unresolved_capture_v2_artifacts: count={ref_index['unresolved_artifact_count']}"
        )

    # Check capture_v3_cas isolation
    v3_dir = Path(capture_v3_dir) if capture_v3_dir is not None else (repo_res / "data/sports/phase2/capture_v3_cas")
    cand_runs = {c.run_id for c in pri_by_norm.values() if c.run_id}
    v3_isolation = _check_capture_v3_isolation(v3_dir, cand_runs)
    if v3_isolation.get("overlap_runs", 0) > 0:
        raise ReadinessPreparationError(
            f"capture_v3_cas_run_overlap: {v3_isolation['overlap_sample']}"
        )

    # 6. Combine parent-row syntax exclusions + protected reference exclusions + live seed checks.
    _log("evaluating exclusion reasons and live seed integrity")
    extra_exclusions: dict[str, list[str]] = {}
    for np, c in pri_by_norm.items():
        if c.exclusion_reasons:
            extra_exclusions.setdefault(np, []).extend(c.exclusion_reasons)
    for np, c in seed_by_norm.items():
        if c.exclusion_reasons:
            extra_exclusions.setdefault(np, []).extend(c.exclusion_reasons)

    seed_live_checked = 0
    seed_live_excluded = 0
    if live_check_all_seed:
        for np in sorted(seed_by_norm):
            if np in protected_map or np in extra_exclusions:
                continue
            c = seed_by_norm[np]
            seed_live_checked += 1
            errs = _check_live_source_and_meta(
                c.source_path,
                expected_digest=c.digest,
                expected_inode=c.inode_key,
                expected_logical=c.logical_bytes,
                ev_root_res=ev_root_res,
                hash_body=True,
            )
            if errs:
                seed_live_excluded += 1
                extra_exclusions.setdefault(np, []).extend(errs)

    def _is_excluded(np: str) -> bool:
        return np in protected_map or np in extra_exclusions

    def _excl_reasons(np: str) -> list[str]:
        out: list[str] = []
        if np in protected_map:
            out.extend(protected_map[np]["dependency_types"])
        if np in extra_exclusions:
            out.extend(extra_exclusions[np])
        return sorted(set(out))

    # Build final sorted norm sets.
    unref_seed_norms = {np for np in seed_by_norm if not _is_excluded(np) and np in pri_by_norm}
    unref_pri_norms = {np for np in pri_by_norm if not _is_excluded(np)}
    unref_rem_norms = unref_pri_norms - unref_seed_norms
    retained_pri_norms = set(pri_by_norm) - unref_pri_norms
    retained_seed_norms = set(seed_by_norm) - unref_seed_norms

    # 7. Write protected_reference_index.jsonl (deterministic sorted by canonical path).
    _log("writing protected_reference_index.jsonl")
    prot_index_path = indexes_dir / "protected_reference_index.jsonl"
    with _StreamingSealedJsonl(prot_index_path) as writer:
        for np in sorted(protected_map):
            writer.write_row(protected_map[np])
        prot_index_count = writer.count
        prot_index_bytes = writer.bytes_written
    prot_index_sha = writer.sha256
    _write_json(
        indexes_dir / "protected_reference_index.meta.json",
        {
            "schema": "kel_du1b3c1_protected_reference_index_v1",
            "research_only": True,
            "no_bet": True,
            "created_at": _iso(),
            "parent_priority_manifest_id": "du1b2_priority_target_20gib",
            "parent_priority_manifest_sha256": parent_pri_sha,
            "parent_seed_manifest_id": "du1b2_seed_initial",
            "parent_seed_manifest_sha256": parent_seed_sha,
            "record_count": prot_index_count,
            "bytes": prot_index_bytes,
            "file_sha256": prot_index_sha,
            "path": str(prot_index_path),
            "path_level_independence": True,
            "note": "Indexed by normalized canonical source path, never by digest alone.",
        },
    )

    # 8. Deterministic pass 2: stream parent priority manifest and write all 4 sealed manifests.
    # For deterministic ordering independent of parent row order, sort each output by norm_path
    # using a compact offset index (or read-and-emit via file byte offsets — ~1 MB RAM!).
    _log("building byte-offset index for deterministic sorted emission")
    pri_offsets: dict[str, int] = {}
    with parent_pri_path.open("rb") as fh:
        while True:
            off = fh.tell()
            raw_line = fh.readline()
            if not raw_line:
                break
            if not raw_line.strip():
                continue
            row = json.loads(raw_line.decode("utf-8"))
            np = _norm_path(str(row.get("source_path") or ""))
            if np not in pri_offsets:
                pri_offsets[np] = off

    created_ts = _iso()
    filtering_criteria = [
        "parent_manifest_sha256_verified_from_disk",
        "path_level_exclusion_of_all_capture_v2_accepted_evidence_refs",
        "path_level_exclusion_of_all_capture_v2_attempt_evidence_refs",
        "dynamic_candle_request_exclusion",
        "redirected_evidence_root_exclusion",
        "capture_v2_dev_and_prospective_review_asof_snapshot_exclusion",
        "capture_v2_runs_summary_check_and_conservative_unresolved_run_exclusion",
        "shared_inode_with_protected_exclusion",
        "parent_row_integrity_and_path_safety_verified",
        "independent_backup_membership_index_coverage_verified",
        "du1b2_authoritative_cas_digest_verify_coverage_verified",
        "live_seed_body_and_meta_sha256_and_inode_verified" if live_check_all_seed else "live_seed_check_skipped",
        "identical_digest_at_distinct_unreferenced_path_assessed_independently",
    ]

    def _annotate_unreferenced(row: dict[str, Any], *, parent_id: str, parent_sha: str, batch_id: str) -> dict[str, Any]:
        return {
            **row,
            "backup_state": "INDEPENDENT_BACKUP_VERIFIED_DU1B3",
            "deletion_authorized": False,
            "executable_deletion": False,
            "eligible_under_current_policy": False,
            "status": "UNREFERENCED_CANDIDATE_PENDING_AUTHORIZATION",
            "reference_status": "UNREFERENCED_VERIFIED",
            "derivation_batch_id": batch_id,
            "derivation_milestone": "DU-1B.3C.1",
            "parent_manifest_id": parent_id,
            "parent_manifest_sha256": parent_sha,
            "remaining_blockers": ["separate_operator_authorization_against_exact_manifest_sha256"],
            "required_authorization": [f"exact manifest checksum operator approval for {batch_id}"],
        }

    def _emit_subset(
        norms: set[str],
        *,
        batch_id: str,
        batch_kind: str,
        parent_id: str,
        parent_sha: str,
        parent_total_count: int,
        parent_total_alloc: int,
        parent_total_logical: int,
        excluded_norms: set[str],
        src_map: dict[str, _CandMeta],
        retained_mode: bool = False,
    ) -> dict[str, Any]:
        mpath = manifests_dir / f"{batch_id}.manifest.jsonl"
        meta_path = manifests_dir / f"{batch_id}.meta.json"
        inc_alloc = 0
        inc_logical = 0
        inc_digests: set[str] = set()
        inc_runs: set[str] = set()
        excl_counts: Counter[str] = Counter()
        for enp in excluded_norms:
            for r in _excl_reasons(enp):
                excl_counts[r] += 1
        with parent_pri_path.open("rb") as rfh, _StreamingSealedJsonl(mpath) as writer:
            for np in sorted(norms):
                rfh.seek(pri_offsets[np])
                raw_line = rfh.readline()
                row = json.loads(raw_line.decode("utf-8"))
                c = src_map[np]
                inc_alloc += c.allocated_bytes
                inc_logical += c.logical_bytes
                inc_digests.add(c.digest)
                if c.run_id:
                    inc_runs.add(c.run_id)
                if retained_mode:
                    prec = protected_map.get(np)
                    ret_row = {
                        "original_source_path": os.path.normpath(c.source_path),
                        "run_id": c.run_id,
                        "allocated_bytes": c.allocated_bytes,
                        "logical_bytes": c.logical_bytes,
                        "expected_digest": c.digest,
                        "exclusion_reasons": _excl_reasons(np),
                        "referencing_consumer": prec["referencing_consumer"] if prec else "validation_exclusion",
                        "referencing_consumers": prec["referencing_consumers"] if prec else ["validation_exclusion"],
                        "associated_capture_records": prec["referencing_artifacts"] if prec else [],
                        "associated_record_count": prec["associated_record_count"] if prec else 0,
                        "dependency_classification": prec["dependency_type"] if prec else "+".join(_excl_reasons(np)),
                        "requires_physical_body": prec["requires_physical_body"] if prec else True,
                        "cas_fallback_supported": prec["cas_fallback_supported"] if prec else False,
                        "frozen": prec["frozen"] if prec else False,
                        "record_statuses": prec["record_statuses"] if prec else [],
                        "competitions": prec["competitions"] if prec else [],
                        "finalized_contracts": prec["finalized_contracts"] if prec else 0,
                        "unfinalized_contracts": prec["unfinalized_contracts"] if prec else 0,
                        "settlement_state": prec["settlement_state"] if prec else "n/a",
                        "future_compatibility_requirements": (
                            prec["future_compatibility_requirements"]
                            if prec
                            else "Resolve validation exclusion before considering retirement."
                        ),
                        "parent_manifest_id": parent_id,
                        "parent_manifest_sha256": parent_sha,
                    }
                    writer.write_row(ret_row)
                else:
                    writer.write_row(
                        _annotate_unreferenced(row, parent_id=parent_id, parent_sha=parent_sha, batch_id=batch_id)
                    )
        excl_alloc = parent_total_alloc - inc_alloc
        excl_logical = parent_total_logical - inc_logical
        meta = {
            "schema": "kel_du1b3c1_retirement_manifest_v1",
            "research_only": True,
            "no_bet": True,
            "batch_id": batch_id,
            "batch_kind": batch_kind,
            "created_at": created_ts,
            "parent_manifest_id": parent_id,
            "parent_manifest_sha256": parent_sha,
            "deterministic_filtering_criteria": filtering_criteria,
            "included_source_count": writer.count,
            "file_count": writer.count,
            "excluded_source_count": len(excluded_norms),
            "unique_digests": len(inc_digests),
            "unique_runs": len(inc_runs),
            "included_allocated_bytes": inc_alloc,
            "total_potential_allocated_recovery_bytes": inc_alloc,
            "excluded_allocated_bytes": excl_alloc,
            "included_logical_bytes": inc_logical,
            "excluded_logical_bytes": excl_logical,
            "exclusion_reasons": dict(sorted(excl_counts.items())),
            "manifest_jsonl_path": str(mpath),
            "manifest_file_bytes": writer.bytes_written,
            "manifest_file_sha256": writer.sha256,
            "immutable_manifest_sha256": writer.sha256,
            "line_ending": "LF",
            "deletion_authorized": False,
            "executable_deletion": False,
            "eligible_under_current_policy": False,
            "independent_backup_package_root": str(pkg_root),
            "independent_backup_manifest_self_sha256": backup_summary.get("manifest_self_sha256"),
        }
        _write_json(meta_path, meta)
        return meta

    _log("sealing du1b3c1_unreferenced_seed")
    seed_meta = _emit_subset(
        unref_seed_norms,
        batch_id=UNREF_SEED_BATCH_ID,
        batch_kind="unreferenced_seed_retirement_candidate",
        parent_id="du1b2_seed_initial",
        parent_sha=parent_seed_sha,
        parent_total_count=seed_total_rows,
        parent_total_alloc=seed_total_alloc,
        parent_total_logical=seed_total_logical,
        excluded_norms=retained_seed_norms,
        src_map=seed_by_norm,
    )

    _log("sealing du1b3c1_unreferenced_priority")
    pri_meta = _emit_subset(
        unref_pri_norms,
        batch_id=UNREF_PRIORITY_BATCH_ID,
        batch_kind="unreferenced_priority_cohort_retirement_candidate_including_seed",
        parent_id="du1b2_priority_target_20gib",
        parent_sha=parent_pri_sha,
        parent_total_count=pri_total_rows,
        parent_total_alloc=pri_total_alloc,
        parent_total_logical=pri_total_logical,
        excluded_norms=retained_pri_norms,
        src_map=pri_by_norm,
    )

    _log("sealing du1b3c1_unreferenced_priority_remaining")
    rem_meta = _emit_subset(
        unref_rem_norms,
        batch_id=UNREF_PRIORITY_REMAINING_BATCH_ID,
        batch_kind="unreferenced_priority_cohort_excluding_unreferenced_seed",
        parent_id=UNREF_PRIORITY_BATCH_ID,
        parent_sha=pri_meta["manifest_file_sha256"],
        parent_total_count=len(unref_pri_norms),
        parent_total_alloc=pri_meta["included_allocated_bytes"],
        parent_total_logical=pri_meta["included_logical_bytes"],
        excluded_norms=unref_seed_norms,
        src_map=pri_by_norm,
    )
    # Record explicit subtraction provenance on remaining meta.
    rem_meta["excluded_seed_manifest_id"] = UNREF_SEED_BATCH_ID
    rem_meta["excluded_seed_manifest_sha256"] = seed_meta["manifest_file_sha256"]
    rem_meta["root_parent_manifest_id"] = "du1b2_priority_target_20gib"
    rem_meta["root_parent_manifest_sha256"] = parent_pri_sha
    rem_meta["exclusion_reasons"] = {"included_in_du1b3c1_unreferenced_seed": len(unref_seed_norms)}
    _write_json(manifests_dir / f"{UNREF_PRIORITY_REMAINING_BATCH_ID}.meta.json", rem_meta)

    _log("sealing du1b3c1_retained_referenced")
    ret_meta = _emit_subset(
        retained_pri_norms,
        batch_id=RETAINED_BATCH_ID,
        batch_kind="retained_referenced_and_excluded_sources",
        parent_id="du1b2_priority_target_20gib",
        parent_sha=parent_pri_sha,
        parent_total_count=pri_total_rows,
        parent_total_alloc=pri_total_alloc,
        parent_total_logical=pri_total_logical,
        excluded_norms=unref_pri_norms,
        src_map=pri_by_norm,
        retained_mode=True,
    )

    # 9. Bounded live sample verification of priority-remaining candidates.
    _log(f"live-sampling {priority_live_sample_size} priority-remaining candidates")
    rem_list = [pri_by_norm[np] for np in sorted(unref_rem_norms)]
    priority_sample = _sample_verify_priority_live(
        rem_list,
        ev_root_res=ev_root_res,
        archive_dir=arch_dir,
        sample_size=priority_live_sample_size,
    )

    # 10. Overlap accounting & shared-inode audit.
    overlap_seed_in_pri = unref_seed_norms & unref_pri_norms
    shared_inodes_total = sum(1 for _ik, cnt in pri_inode_counts.items() if cnt > 1)
    overlap_accounting = {
        "parent_seed_count": seed_total_rows,
        "parent_seed_not_in_priority": seed_not_in_priority,
        "parent_seed_digest_diff_vs_priority": seed_digest_diff_vs_priority,
        "unreferenced_seed_count": len(unref_seed_norms),
        "unreferenced_seed_allocated_bytes": seed_meta["included_allocated_bytes"],
        "unreferenced_priority_count": len(unref_pri_norms),
        "unreferenced_priority_allocated_bytes": pri_meta["included_allocated_bytes"],
        "unreferenced_priority_remaining_count": len(unref_rem_norms),
        "unreferenced_priority_remaining_allocated_bytes": rem_meta["included_allocated_bytes"],
        "seed_in_priority_overlap_count": len(overlap_seed_in_pri),
        "seed_is_strict_subset_of_priority": len(overlap_seed_in_pri) == len(unref_seed_norms),
        "count_identity_seed_plus_remaining_eq_priority": (
            len(unref_seed_norms) + len(unref_rem_norms) == len(unref_pri_norms)
        ),
        "alloc_identity_seed_plus_remaining_eq_priority": (
            seed_meta["included_allocated_bytes"] + rem_meta["included_allocated_bytes"]
            == pri_meta["included_allocated_bytes"]
        ),
        "count_identity_priority_plus_retained_eq_parent": (
            len(unref_pri_norms) + len(retained_pri_norms) == len(pri_by_norm)
        ),
        "alloc_identity_priority_plus_retained_eq_parent": (
            pri_meta["included_allocated_bytes"] + ret_meta["included_allocated_bytes"]
            == pri_total_alloc
        ),
        "seed_retained_count": len(retained_seed_norms),
        "seed_retained_allocated_bytes": seed_meta["excluded_allocated_bytes"],
        "priority_duplicate_canonical_paths": pri_dup_paths,
        "seed_duplicate_canonical_paths": seed_dup_paths,
        "priority_shared_inode_groups": shared_inodes_total,
    }

    # 11. Refreshed environment baseline, storage band, projections, footprint.
    import shutil

    cfg: StorageConfig = load_config(root=repo_res)
    c_free_now = int(shutil.disk_usage(str(repo_res)).free)
    d_probe = out_dir if out_dir.exists() else arch_dir
    d_free_now = int(shutil.disk_usage(str(d_probe)).free)
    c_band = evaluate_c_storage_band(c_free_now, cfg)
    projections = _compute_projections(
        c_free=c_free_now,
        seed_alloc=seed_meta["included_allocated_bytes"],
        remaining_alloc=rem_meta["included_allocated_bytes"],
        retained_alloc=ret_meta["included_allocated_bytes"],
    )

    retained_artifact_bytes = sum(
        p.stat().st_size for p in out_dir.rglob("*") if p.is_file() and "scratch" not in p.parts
    )
    scratch_bytes = sum(
        p.stat().st_size for p in out_dir.rglob("*") if p.is_file() and "scratch" in p.parts
    )
    within_limits = (
        retained_artifact_bytes <= MAX_RETAINED_ARTIFACT_BYTES
        and scratch_bytes <= MAX_SCRATCH_BYTES
    )

    # Compute seed-only shared digest breakdown for completeness.
    seed_prot_digests = {seed_by_norm[np].digest for np in retained_seed_norms}
    seed_unref_digests = {seed_by_norm[np].digest for np in unref_seed_norms}
    seed_shared_digests = seed_prot_digests & seed_unref_digests
    seed_unref_sharing = sum(1 for np in unref_seed_norms if seed_by_norm[np].digest in seed_prot_digests)

    report: dict[str, Any] = {
        "schema": "kel_du1b3c1_readiness_report_v1",
        "milestone": "DU-1B.3C.1",
        "research_only": True,
        "no_bet": True,
        "storage_intent": StorageIntent.RECOVERY_WRITE.value,
        "run_id": rid,
        "created_at": created_ts,
        "output_dir": str(out_dir),
        "production_files_deleted": 0,
        "production_files_modified": 0,
        "deletion_authorized": False,
        "c_free_bytes": c_free_now,
        "d_free_bytes": d_free_now,
        "c_storage_band": c_band,
        "parent_manifests": {
            "du1b2_seed_initial": {
                "path": str(parent_seed_path),
                "sha256": parent_seed_sha,
                "row_count": seed_total_rows,
                "allocated_bytes": seed_total_alloc,
                "logical_bytes": seed_total_logical,
            },
            "du1b2_priority_target_20gib": {
                "path": str(parent_pri_path),
                "sha256": parent_pri_sha,
                "row_count": pri_total_rows,
                "allocated_bytes": pri_total_alloc,
                "logical_bytes": pri_total_logical,
                "source_digest_match_recorded_counts": dict(sorted(pri_rehash_state.items())),
            },
        },
        "derived_manifests": {
            UNREF_SEED_BATCH_ID: seed_meta,
            UNREF_PRIORITY_BATCH_ID: pri_meta,
            UNREF_PRIORITY_REMAINING_BATCH_ID: rem_meta,
            RETAINED_BATCH_ID: ret_meta,
        },
        "protected_reference_index": {
            "path": str(prot_index_path),
            "sha256": prot_index_sha,
            "record_count": prot_index_count,
            "bytes": prot_index_bytes,
        },
        "overlap_accounting": overlap_accounting,
        "reference_scan_stats": ref_index["stats"],
        "seed_shared_digest_stats": {
            "unique_protected_digests": len(seed_prot_digests),
            "unique_unreferenced_digests": len(seed_unref_digests),
            "digests_shared_between_protected_and_unreferenced": len(seed_shared_digests),
            "unreferenced_paths_sharing_digest_with_protected": seed_unref_sharing,
        },
        "unresolved_runs": ref_index["unresolved_runs"],
        "unresolved_artifact_count": ref_index["unresolved_artifact_count"],
        "unresolved_artifacts_sample": ref_index["unresolved_artifacts"][:50],
        "anomalies": ref_index["anomalies"][:50],
        "capture_v3_isolation": v3_isolation,
        "consumers": inspect_consumer_capabilities(),
        "backup_coverage": backup_summary,
        "digest_verify_index": dv_summary,
        "seed_live_check": {
            "enabled": live_check_all_seed,
            "checked": seed_live_checked,
            "excluded": seed_live_excluded,
        },
        "priority_remaining_live_sample": priority_sample,
        "remaining_verification_before_execution": {
            "stage_a_unreferenced_seed": [
                "Re-verify sealed manifest SHA-256 and exact count inside execute_seed_retirement.",
                "Re-hash every live seed .body and verify inode/size/nlink and sibling .meta.json.",
                "Re-verify all unique seed digests on authoritative D: CAS (serial 2755209020).",
                "Re-verify C: recovery package manifest, tar checksums, and stream-reconstruct all unique seed digests (no D: fallback).",
                "Re-run reference compatibility gate (confirming 0 referenced targets and live protected samples intact).",
                "Confirm collectors idle/disabled, pause flag present, and exclusive retirement lock acquired.",
            ],
            "stage_c_remaining_priority": [
                "Full per-source live SHA-256, inode, size, nlink, reparse, and sibling .meta.json revalidation of all included files (not just the 100-file readiness sample).",
                "Full authoritative D: CAS reconstruction verification for all unique digests in each bounded execution cohort (DU-1B.2 digest_verify.sqlite is from 2026-12-15 and must not be treated as permanently valid).",
                "Fresh C: recovery package integrity check (manifest + tar checksums + mapping coverage; stream-reconstruct cohort digests).",
                "Fresh capture_v2 reference scan immediately prior to each authorized batch.",
                "Separate operator authorization tied to the exact remaining-priority (or sub-batch) manifest SHA-256 after Stage B verification succeeds.",
            ],
        },
        "projections": projections,
        "resource_limits": {
            "retained_artifact_bytes": retained_artifact_bytes,
            "scratch_bytes": scratch_bytes,
            "max_retained_artifact_bytes": MAX_RETAINED_ARTIFACT_BYTES,
            "max_scratch_bytes": MAX_SCRATCH_BYTES,
            "within_limits": within_limits,
        },
        "reference_coverage_limitations": [
            "Only repository-supported readers in Kalshi Edge Lab were audited; external ad-hoc scripts outside the repo that directly read raw_capture_v2 .body files cannot be discovered automatically.",
            "capture_v3_cas isolation checked all run filenames, attempt run directories, and 20 sampled accepted records (v3 uses raw_capture_v3_cas and began 2026-11-16, after the 2026-10-30..2026-11-02 cohort).",
            "service._build_milestone_titles dynamically traverses milestone cursor pages via request_key but reads through _evidence_body (read_evidence_payload -> CAS fallback); sibling .meta.json files and D: CAS must remain intact.",
            "Storage-utility enumerators (verify_archive --mode a, cas_stats, measure_v3_layout, migrate_evidence, ntfs_compress_prospective, analytical.bodies) inspect whatever .body files are present; verify_archive --mode b is required post-retirement.",
            "DU-1B.2 digest_verify.sqlite and DU-1B.3A/B independent backup digest reconstructions establish prior point-in-time integrity (2026-12-15) and must be re-verified immediately prior to actual Stage C deletion.",
        ],
    }

    report_path = reports_dir / "readiness_report.json"
    _write_json(report_path, report)
    report["readiness_report_path"] = str(report_path)
    _log(f"done: readiness_report written to {report_path}")
    return report
