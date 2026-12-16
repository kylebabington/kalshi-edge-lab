"""Manifest-scoped controlled seed evidence retirement (DU-1B.3C).

Default behavior is strictly non-destructive (preflight only). Deletion requires:
- Invocation-scoped operator token ``AUTHORIZE_DU1B3_SEED_RETIREMENT`` (never persisted)
- Confirmation token ``DELETE``
- Exact sealed manifest SHA-256 match
- ``execute=True``
- Exclusive ownership-aware retirement lock (reusing ``research.sports.ops.lock``)
- Passing complete preflight (manifest, all sources, authoritative D: CAS,
  independent C: recovery package, physical independence, reference compatibility,
  policy/lock/collector/pause checks)

If any required check fails, execution is ``BLOCKED`` and zero source files are deleted.
Bulk reports and ledgers are written strictly to a verified D: audit namespace.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from research.sports.core import REPO_ROOT, Fetcher
from research.sports.ops import lock as LK
from research.storage.admission import PAUSE_FLAG_REL
from research.storage.analytical.measure import allocated_bytes
from research.storage.cas import archive_blobs_dir, blob_paths, read_evidence_payload
from research.storage.config import StorageConfig, load_config
from research.storage.du1b3 import (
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
from research.storage.du1b3.physical import PhysicalIndependence, assess_physical_independence
from research.storage.du1b3.retire_refs import verify_reference_compatibility
from research.storage.du1b3.verify import (
    ARCHIVE_CAS_PREFIXES,
    _guard_no_archive_fallback,
    _hash_logical_stream,
    verify_package_level,
)
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.health import collector_lock_snapshot
from research.storage.portable_backup import _check_member
from research.storage.retire_bodies import DELETE_TOKEN, RetirementRefused
from research.storage.volume import is_reparse_point, path_under_root, same_failure_domain, volume_identity
from research.storage.watcher import KALSHI_TASK_NAMES
from research.storage.write import atomic_write_text

RETIRE_AUTH_TOKEN = "AUTHORIZE_DU1B3_SEED_RETIREMENT"
RETIRE_BATCH_ID = "du1b2_seed_initial"
RETIRE_EXPECTED_COUNT = 1234
RETIRE_LOCK_REL = "data/logs/storage/du1b3_retirement.lock"
DEFAULT_RETIREMENT_ROOT = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b3_retirement")
DEFAULT_PACKAGE_ROOT = Path(r"C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z")
DEFAULT_ARCHIVE_DIR = Path(r"D:\kalshi-archive")
DEFAULT_MAX_SUB_BATCH = 100

# Single source of truth for manifests currently authorized for destructive
# execution: exact (batch_id, manifest_sha256_lower, expected_count) tuples.
# Enforced identically by both the CLI (du1b3_retire.py) and the retirement
# engine (validate_authorization / execute_seed_retirement) so direct engine
# calls cannot bypass the allowlist by passing arbitrary expected_* values.
# Currently empty: du1b3c1_unreferenced_seed completed 863/863 in DU-1B.3C.2
# (run 20261216T193116Z) and its authorization was closed. No replacement
# manifest or remaining-priority cohort is authorized without separate approval.
AUTHORIZED_EXECUTION_MANIFESTS: frozenset[tuple[str, str, int]] = frozenset()

# Read-only historical registry of completed/closed seed retirement authorizations.
# Membership here does NOT authorize fresh destructive execution.
COMPLETED_EXECUTION_MANIFESTS: tuple[dict[str, Any], ...] = (
    {
        "batch_id": "du1b3c1_unreferenced_seed",
        "manifest_sha256": "46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0",
        "expected_count": 863,
        "run_id": "20261216T193116Z",
        "retired_count": 863,
        "failed_count": 0,
        "unattempted_count": 0,
        "ledger_path": r"D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T193116Z\retirement_ledger.jsonl",
        "ledger_sha256": "3aba7e3e642e367de68f5eb7dad818368a4fc7040b6fe8002354c016f15b4b11",
        "status": "COMPLETED_AND_CLOSED",
    },
)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_WILDCARDS = set("*?[]")
_FORBIDDEN_PATH_TOKENS = (
    "evidence_blobs_v1",
    "evidence_blobs_v3_cas",
    "kalshi-archive",
    "kalshirecovery",
    "raw_settlement_v1",
    "raw_challenger_itf_v1",
    "raw_capture_v3_cas",
)


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _norm_key(path: Path | str) -> str:
    text = str(path)
    return os.path.normcase(text) if os.name == "nt" else text


def _sha_stream(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _inode_key(st: os.stat_result) -> str:
    return f"{st.st_dev}:{st.st_ino}"


def _write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")


def _default_free_bytes(path: Path | str) -> int:
    return int(shutil.disk_usage(str(path)).free)


def _default_scheduled_tasks() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    script = (
        "Get-ScheduledTask | Where-Object { $_.TaskName -match 'kalshi|sport|weather|kel' } "
        "| Select-Object TaskPath, TaskName, @{n='State';e={$_.State.ToString()}} "
        "| ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        return [{"error": (res.stderr or "scheduled_task_probe_failed")[:300]}]
    data = json.loads(res.stdout)
    return data if isinstance(data, list) else [data]


def _default_active_processes() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    script = (
        f"$me = {os.getpid()}; "
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.CommandLine -match 'research\\.sports\\.(ops\\.collector|ops\\.backup|live\\.run|scoring\\.run)|migrate_evidence|migrate_prospective|portable_backup|du1b3_backup|retire_bodies' "
        "-and $_.ProcessId -ne $me -and $_.ProcessId -ne $PID } "
        "| Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        return [{"error": (res.stderr or "process_probe_failed")[:300]}]
    raw = (res.stdout or "").strip()
    if not raw:
        return []
    data = json.loads(raw)
    return data if isinstance(data, list) else [data]


@dataclass
class RetireProbes:
    """Injectable environment probes so destructive tests stay isolated in tmp_path."""

    physical_fn: Callable[[], PhysicalIndependence] = assess_physical_independence
    volume_identity_fn: Callable[[Path], dict[str, Any]] = volume_identity
    free_bytes_fn: Callable[[Path | str], int] = _default_free_bytes
    scheduled_tasks_fn: Callable[[], list[dict[str, Any]]] = _default_scheduled_tasks
    active_processes_fn: Callable[[], list[dict[str, Any]]] = _default_active_processes
    collector_locks_fn: Callable[[Path], dict[str, Any]] = collector_lock_snapshot
    is_reparse_fn: Callable[[Path], bool] = is_reparse_point
    allocated_bytes_fn: Callable[[Path], int | None] = allocated_bytes
    config_fn: Callable[[Path], StorageConfig] = lambda root: load_config(root=root)


@dataclass(frozen=True)
class RetirementAuthorization:
    """Invocation-scoped authorization tied to one exact sealed manifest checksum."""

    token: str
    batch_id: str
    manifest_sha256: str
    expected_count: int
    execute: bool
    authorized_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "kel_du1b3c_retirement_authorization_v1",
            "research_only": True,
            "no_bet": True,
            "invocation_scoped": True,
            "persisted": False,
            "token_present": bool(self.token),
            "token_matches": self.token == RETIRE_AUTH_TOKEN,
            "batch_id": self.batch_id,
            "manifest_sha256": self.manifest_sha256,
            "expected_count": self.expected_count,
            "execute_requested": self.execute,
            "authorized_at": self.authorized_at,
        }


def validate_authorization(
    *,
    token: str | None,
    confirm: str | None,
    batch_id: str,
    manifest_sha256: str,
    expected_batch_id: str = RETIRE_BATCH_ID,
    expected_manifest_sha256: str = EXPECTED_SEED_MANIFEST_SHA256,
    expected_count: int = RETIRE_EXPECTED_COUNT,
    execute: bool = False,
) -> RetirementAuthorization:
    """Validate invocation-scoped authorization. Never persists enabled flags."""
    if token != RETIRE_AUTH_TOKEN:
        raise RetirementRefused("retirement_authorization_token_rejected")
    if batch_id != expected_batch_id:
        raise RetirementRefused(f"batch_id_mismatch: got={batch_id!r} expected={expected_batch_id!r}")
    if str(manifest_sha256).lower() != str(expected_manifest_sha256).lower():
        raise RetirementRefused(
            f"manifest_sha256_mismatch: got={manifest_sha256!r} expected={expected_manifest_sha256!r}"
        )
    if execute:
        if confirm != DELETE_TOKEN:
            raise RetirementRefused("confirm_token_DELETE_required_for_execute")
        if int(expected_count) <= 0:
            raise RetirementRefused(f"invalid_expected_count: {expected_count}")
        key = (batch_id, str(manifest_sha256).lower(), int(expected_count))
        if key not in AUTHORIZED_EXECUTION_MANIFESTS:
            raise RetirementRefused(f"manifest_not_authorized_for_execute: batch_id={batch_id!r}")
    return RetirementAuthorization(
        token=token,
        batch_id=batch_id,
        manifest_sha256=str(manifest_sha256).lower(),
        expected_count=expected_count,
        execute=bool(execute),
        authorized_at=_iso(),
    )


def verify_lock_owned(lock_path: Path, payload: dict[str, Any]) -> bool:
    """Confirm the on-disk exclusive lock still belongs to this process & acquisition."""
    owner = LK.read_owner(lock_path)
    if not owner:
        return False
    return (
        owner.get("pid") == payload.get("pid")
        and owner.get("process_start_utc") == payload.get("process_start_utc")
        and owner.get("acquired_utc") == payload.get("acquired_utc")
    )


@contextmanager
def exclusive_retirement_lock(lock_path: Path, purpose: str) -> Iterator[dict[str, Any]]:
    """Acquire ownership-aware exclusive retirement lock; hold until release."""
    try:
        payload = LK.acquire(purpose, path=lock_path)
    except LK.LockBusy as exc:
        raise RetirementRefused(f"concurrent_retirement_lock_held: {exc}") from exc
    try:
        yield payload
    finally:
        LK.release(payload, path=lock_path)


class RetirementLedger:
    """Append-only durable JSONL ledger with flush+fsync per record."""

    def __init__(self, path: Path, *, manifest_id: str, manifest_sha256: str) -> None:
        self.path = Path(path)
        self.manifest_id = manifest_id
        self.manifest_sha256 = manifest_sha256.lower()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: str, record: dict[str, Any]) -> dict[str, Any]:
        row = {
            "schema": "kel_du1b3c_retirement_ledger_v1",
            "event": event,
            "ts": _iso(),
            "manifest_id": self.manifest_id,
            "manifest_sha256": self.manifest_sha256,
            **record,
        }
        line = json.dumps(row, sort_keys=True, default=str) + "\n"
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        return row


def load_ledger_state(
    path: Path | None,
    *,
    expected_manifest_id: str,
    expected_manifest_sha256: str,
) -> dict[str, Any]:
    """Read an existing retirement ledger and verify strict manifest scoping."""
    if path is None or not Path(path).is_file():
        return {"exists": False, "rows": 0, "by_path": {}, "problems": []}
    p = Path(path)
    problems: list[str] = []
    by_path: dict[str, dict[str, Any]] = {}
    row_count = 0
    for lineno, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError as exc:
            problems.append(f"ledger_corrupt_json_line_{lineno}: {exc}")
            continue
        row_count += 1
        if row.get("manifest_id") != expected_manifest_id:
            problems.append(f"ledger_manifest_id_mismatch_line_{lineno}")
            continue
        if str(row.get("manifest_sha256") or "").lower() != expected_manifest_sha256.lower():
            problems.append(f"ledger_manifest_sha_mismatch_line_{lineno}")
            continue
        ev = row.get("event")
        sp = row.get("source_path")
        if sp and ev in ("INTENT", "RESULT", "RECONCILED"):
            key = _norm_key(sp)
            cur = by_path.setdefault(
                key,
                {
                    "source_path": sp,
                    "state": "pending",
                    "intent_ts": None,
                    "result": None,
                    "digest": row.get("verified_source_digest"),
                },
            )
            if ev == "INTENT":
                if cur["state"] == "pending":
                    cur["state"] = "intent_only"
                cur["intent_ts"] = row.get("ts")
                if row.get("verified_source_digest"):
                    cur["digest"] = row.get("verified_source_digest")
            elif ev == "RESULT":
                res = row.get("retirement_result")
                cur["result"] = res
                cur["state"] = "retired" if res == "retired" else "failed"
            elif ev == "RECONCILED":
                cur["result"] = "retired_reconciled"
                cur["state"] = "retired"
    return {"exists": True, "path": str(p), "rows": row_count, "by_path": by_path, "problems": problems}


def _has_ancestor_reparse(path: Path, stop_root: Path, is_reparse_fn: Callable[[Path], bool]) -> Path | None:
    """Walk from path upward through stop_root (inclusive) checking for symlinks/reparse points."""
    cur = path
    stop_key = _norm_key(stop_root.resolve())
    for _ in range(64):
        try:
            if cur.is_symlink() or is_reparse_fn(cur):
                return cur
        except OSError:
            pass
        try:
            if _norm_key(cur.resolve()) == stop_key:
                break
        except OSError:
            pass
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _is_unsafe_raw_path(raw: str) -> str | None:
    if not raw or not isinstance(raw, str):
        return "empty_source_path"
    if raw.startswith(("\\\\", "//")):
        return "unc_or_device_path"
    if any(ch in _WILDCARDS for ch in raw):
        return "wildcard_in_path"
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        return "control_char_in_path"
    parts = re.split(r"[\\/]", raw)
    if ".." in parts:
        return "traversal_segment"
    return None


def load_and_validate_manifest(
    manifest_path: Path,
    *,
    expected_sha256: str,
    expected_count: int,
    evidence_root: Path,
    expected_c_anchor: str = "C:\\",
    expected_c_serial: int | None = None,
    probes: RetireProbes | None = None,
) -> dict[str, Any]:
    """Verify sealed manifest SHA-256 and validate every entry path against strict boundaries."""
    probes = probes or RetireProbes()
    mp = Path(manifest_path)
    problems: list[str] = []
    if not mp.is_file():
        return {"ok": False, "problems": [f"manifest_missing: {mp}"], "entries": []}
    actual_sha = sha_file(mp)
    if actual_sha.lower() != expected_sha256.lower():
        return {
            "ok": False,
            "problems": [f"manifest_sha256_mismatch: got={actual_sha} expected={expected_sha256}"],
            "actual_sha256": actual_sha,
            "expected_sha256": expected_sha256,
            "entries": [],
        }

    ev_root_res = Path(evidence_root).resolve()
    entries: list[dict[str, Any]] = []
    seen_canonical: set[str] = set()
    lines = [ln for ln in mp.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if len(lines) != expected_count:
        problems.append(f"manifest_count_mismatch: got={len(lines)} expected={expected_count}")

    for idx, line in enumerate(lines):
        try:
            row = json.loads(line)
        except ValueError as exc:
            problems.append(f"row_{idx}_invalid_json: {exc}")
            continue
        raw_path = str(row.get("source_path") or "")
        unsafe = _is_unsafe_raw_path(raw_path)
        if unsafe:
            problems.append(f"row_{idx}_{unsafe}: {raw_path!r}")
            continue
        sp = Path(raw_path)
        name = sp.name
        if not name.endswith(".body"):
            problems.append(f"row_{idx}_not_body_extension: {raw_path}")
            continue
        if name.endswith(".meta.json") or name.endswith(".json"):
            problems.append(f"row_{idx}_metadata_not_allowed: {raw_path}")
            continue
        low = raw_path.replace("/", "\\").lower()
        if any(tok in low for tok in _FORBIDDEN_PATH_TOKENS):
            problems.append(f"row_{idx}_forbidden_path_token: {raw_path}")
            continue
        try:
            canon = sp.resolve()
        except OSError as exc:
            problems.append(f"row_{idx}_resolve_failed: {exc}")
            continue
        if not path_under_root(canon, ev_root_res) or canon == ev_root_res:
            problems.append(f"row_{idx}_outside_raw_capture_v2: {raw_path}")
            continue
        try:
            rel = canon.relative_to(ev_root_res)
        except ValueError:
            problems.append(f"row_{idx}_relative_to_failed: {raw_path}")
            continue
        if len(rel.parts) != 4:
            problems.append(f"row_{idx}_unexpected_rel_depth: {rel}")
            continue
        if sp.exists() and sp.is_dir():
            problems.append(f"row_{idx}_is_directory: {raw_path}")
            continue
        rp_node = _has_ancestor_reparse(sp, ev_root_res, probes.is_reparse_fn)
        if rp_node is not None:
            problems.append(f"row_{idx}_reparse_or_symlink: {rp_node}")
            continue
        ckey = _norm_key(canon)
        if ckey in seen_canonical:
            problems.append(f"row_{idx}_duplicate_canonical_path: {canon}")
            continue
        seen_canonical.add(ckey)

        digest = str(row.get("expected_source_digest") or "").lower()
        if not _HEX64.match(digest):
            problems.append(f"row_{idx}_invalid_digest: {digest!r}")
            continue

        # Volume check (once resolved; reuse parent if file absent for resume)
        probe_target = canon if canon.exists() else ev_root_res
        vol = probes.volume_identity_fn(probe_target)
        anchor = str(vol.get("anchor") or "").upper()
        if expected_c_anchor and anchor != expected_c_anchor.upper():
            problems.append(f"row_{idx}_wrong_source_anchor: got={anchor} expected={expected_c_anchor}")
            continue
        if expected_c_serial is not None and vol.get("volume_serial") is not None:
            if int(vol["volume_serial"]) != int(expected_c_serial):
                problems.append(
                    f"row_{idx}_wrong_source_serial: got={vol.get('volume_serial')} expected={expected_c_serial}"
                )
                continue

        entries.append(
            {
                **row,
                "canonical_path": str(canon),
                "rel_posix": rel.as_posix(),
                "expected_source_digest": digest,
            }
        )

    return {
        "ok": not problems and len(entries) == expected_count,
        "manifest_path": str(mp),
        "actual_sha256": actual_sha,
        "expected_sha256": expected_sha256,
        "row_count": len(lines),
        "validated_count": len(entries),
        "unique_digests": len({e["expected_source_digest"] for e in entries}),
        "problems": problems[:50],
        "problem_count": len(problems),
        "entries": entries,
    }


def revalidate_sources(
    entries: list[dict[str, Any]],
    *,
    ledger_state: dict[str, Any],
    probes: RetireProbes | None = None,
) -> dict[str, Any]:
    """Revalidate every authorized source body before any deletion."""
    probes = probes or RetireProbes()
    by_path = ledger_state.get("by_path") or {}
    problems: list[str] = list(ledger_state.get("problems") or [])

    live_validated: list[dict[str, Any]] = []
    already_retired: list[dict[str, Any]] = []
    needs_reconcile: list[dict[str, Any]] = []
    unexpected_missing: list[str] = []

    seen_inodes: dict[str, int] = {}
    hardlink_count = 0
    total_logical = 0
    total_allocated = 0
    unique_inode_allocated = 0
    reclaimable_allocated = 0
    meta_ok_count = 0

    for row in entries:
        canon = Path(row["canonical_path"])
        key = _norm_key(canon)
        prior = by_path.get(key)
        expected_digest = row["expected_source_digest"]
        mp = canon.parent / (canon.name[:-5] + ".meta.json")

        # Sibling metadata receipt is ALWAYS required (even after retirement).
        if not mp.is_file() or mp.is_symlink() or probes.is_reparse_fn(mp):
            problems.append(f"missing_or_unsafe_metadata: {mp}")
            continue
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"unreadable_metadata: {mp}: {exc}")
            continue
        if str(meta.get("sha256") or "").lower() != expected_digest:
            problems.append(f"metadata_sha_mismatch: {mp}")
            continue
        storage = meta.get("storage") or {}
        storage_sha = str(storage.get("sha256") or "").lower()
        if not storage or (storage_sha and storage_sha != expected_digest):
            problems.append(f"metadata_missing_or_mismatched_storage_descriptor: {mp}")
            continue
        meta_ok_count += 1

        if not canon.exists():
            if prior and prior["state"] == "retired":
                already_retired.append({**row, "prior_state": "retired"})
                continue
            if prior and prior["state"] == "intent_only":
                needs_reconcile.append({**row, "prior_state": "intent_only"})
                continue
            unexpected_missing.append(str(canon))
            problems.append(f"unexpected_missing_source: {canon}")
            continue

        if not canon.is_file() or canon.is_symlink() or probes.is_reparse_fn(canon):
            problems.append(f"source_not_regular_file: {canon}")
            continue
        st = canon.lstat()
        ik = _inode_key(st)
        exp_ik = row.get("inode_key")
        if exp_ik and str(exp_ik) != ik:
            problems.append(f"inode_mismatch: {canon} got={ik} expected={exp_ik}")
            continue
        logical = int(st.st_size)
        exp_logical = row.get("source_logical_bytes")
        if exp_logical is not None and int(exp_logical) != logical:
            problems.append(f"logical_size_mismatch: {canon} got={logical} expected={exp_logical}")
            continue
        alloc = probes.allocated_bytes_fn(canon)
        if alloc is None:
            alloc = logical
        alloc = int(alloc)
        nlink = int(st.st_nlink)
        if nlink > 1:
            hardlink_count += 1

        got_digest = _sha_stream(canon)
        if got_digest != expected_digest:
            problems.append(f"source_digest_mismatch: {canon} got={got_digest} expected={expected_digest}")
            continue

        total_logical += logical
        total_allocated += alloc
        seen_inodes[ik] = seen_inodes.get(ik, 0) + 1
        if seen_inodes[ik] == 1:
            unique_inode_allocated += alloc
            if nlink == 1:
                reclaimable_allocated += alloc
        live_validated.append(
            {
                **row,
                "meta_path": str(mp),
                "verified_inode_key": ik,
                "verified_nlink": nlink,
                "verified_logical_bytes": logical,
                "verified_allocated_bytes": alloc,
                "verified_source_digest": got_digest,
                "prior_state": prior["state"] if prior else "pending",
            }
        )

    # Account for hard links whose ALL links lie inside this manifest.
    if hardlink_count > 0:
        for ik, count_in_batch in seen_inodes.items():
            # Find first live row with this inode
            sample = next((r for r in live_validated if r["verified_inode_key"] == ik), None)
            if sample and sample["verified_nlink"] > 1 and count_in_batch == sample["verified_nlink"]:
                reclaimable_allocated += sample["verified_allocated_bytes"]

    execution_mode = "resume" if ledger_state.get("exists") else "fresh"
    return {
        "ok": not problems,
        "execution_mode": execution_mode,
        "total_entries": len(entries),
        "live_validated_count": len(live_validated),
        "already_retired_count": len(already_retired),
        "needs_reconcile_count": len(needs_reconcile),
        "unexpected_missing_count": len(unexpected_missing),
        "metadata_verified_count": meta_ok_count,
        "unique_live_inodes": len(seen_inodes),
        "hardlink_entries_nlink_gt_1": hardlink_count,
        "total_live_logical_bytes": total_logical,
        "total_live_allocated_bytes": total_allocated,
        "unique_inode_allocated_bytes": unique_inode_allocated,
        "expected_reclaimable_physical_bytes": reclaimable_allocated,
        "problems": problems[:50],
        "problem_count": len(problems),
        "live_validated": live_validated,
        "already_retired": already_retired,
        "needs_reconcile": needs_reconcile,
    }


def revalidate_authoritative_cas(
    digests: set[str],
    *,
    archive_dir: Path,
    expected_d_serial: int = EXPECTED_D_SERIAL,
    sample_entries: list[dict[str, Any]] | None = None,
    probes: RetireProbes | None = None,
) -> dict[str, Any]:
    """Reconstruct and SHA-256-verify every unique seed digest on authoritative D: CAS."""
    probes = probes or RetireProbes()
    arch = Path(archive_dir)
    problems: list[str] = []
    if not arch.is_dir():
        return {"ok": False, "problems": [f"archive_dir_missing: {arch}"], "refs": {}}

    d_vol = probes.volume_identity_fn(arch)
    if not d_vol.get("probe_ok", False):
        problems.append("d_volume_probe_failed")
    got_serial = d_vol.get("volume_serial")
    if expected_d_serial is not None and (got_serial is None or int(got_serial) != int(expected_d_serial)):
        problems.append(f"d_volume_serial_mismatch: got={got_serial} expected={expected_d_serial}")

    blobs_root = archive_blobs_dir(arch)
    if not blobs_root.is_dir():
        return {"ok": False, "problems": problems + [f"archive_blobs_missing: {blobs_root}"], "refs": {}}

    refs: dict[str, dict[str, Any]] = {}
    ok_n = 0
    fail_n = 0
    for digest in sorted(digests):
        paths = blob_paths(digest, absolute_blob_root=blobs_root)
        matched = False
        last_err = "missing"
        for enc in ("gzip", "identity"):
            p = paths[enc]
            if not p.is_file():
                continue
            if p.is_symlink() or probes.is_reparse_fn(p):
                last_err = f"reparse_blob:{p}"
                continue
            b_vol = probes.volume_identity_fn(p)
            if expected_d_serial is not None and int(b_vol.get("volume_serial") or -1) != int(expected_d_serial):
                last_err = f"blob_wrong_volume:{b_vol}"
                continue
            try:
                with open(p, "rb") as handle:
                    got = _hash_logical_stream(handle, encoding=enc)
            except Exception as exc:  # noqa: BLE001
                last_err = f"read_error:{exc}"[:160]
                continue
            if got != digest:
                last_err = f"digest_mismatch:{got}"
                continue
            refs[digest] = {
                "path": str(p),
                "encoding": enc,
                "stored_bytes": int(p.stat().st_size),
                "volume_serial": b_vol.get("volume_serial"),
            }
            ok_n += 1
            matched = True
            break
        if not matched:
            fail_n += 1
            problems.append(f"cas_failed_{digest[:16]}: {last_err}")

    # Confirm readability via intended evidence resolver (simulated absent body path).
    resolver_ok = 0
    resolver_checked = 0
    for row in (sample_entries or [])[:8]:
        mp = Path(row["canonical_path"]).parent / (Path(row["canonical_path"]).name[:-5] + ".meta.json")
        if not mp.is_file():
            continue
        fake_missing = mp.parent / "__nonexistent_simulated_absent__.body"
        resolver_checked += 1
        try:
            data = read_evidence_payload(
                fake_missing,
                mp,
                expected_sha256=row["expected_source_digest"],
                absolute_blob_root=blobs_root,
            )
            if hashlib.sha256(data).hexdigest() == row["expected_source_digest"]:
                resolver_ok += 1
            else:
                problems.append(f"resolver_hash_mismatch:{row['expected_source_digest'][:16]}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"resolver_error:{row['expected_source_digest'][:16]}:{exc}"[:160])

    return {
        "ok": not problems and ok_n == len(digests) and fail_n == 0,
        "archive_dir": str(arch),
        "blobs_root": str(blobs_root),
        "d_volume": d_vol,
        "unique_digests_required": len(digests),
        "unique_digests_verified_ok": ok_n,
        "unique_digests_failed": fail_n,
        "resolver_checked": resolver_checked,
        "resolver_ok": resolver_ok,
        "problems": problems[:50],
        "problem_count": len(problems),
        "refs": refs,
    }


def _recompute_package_manifest_sha(manifest: dict[str, Any]) -> str:
    blob = json.dumps(
        {k: v for k, v in manifest.items() if k != "manifest_sha256"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def revalidate_independent_backup(
    package_root: Path,
    *,
    archive_dir: Path,
    seed_digests: set[str],
    seed_source_paths: set[str],
    expected_seed_manifest_sha256: str,
    expected_priority_manifest_sha256: str | None = None,
    seed_source_digests: dict[str, str] | None = None,
    physical: PhysicalIndependence,
    probes: RetireProbes | None = None,
) -> dict[str, Any]:
    """Verify completed C: recovery package & stream-reconstruct every required seed digest.

    Never reads authoritative D: CAS/archive paths. Does not extract all bodies to disk.
    """
    probes = probes or RetireProbes()
    pkg_root = Path(package_root)
    problems: list[str] = []

    if not physical.ok or physical.status != "VERIFIED":
        problems.append(f"physical_independence_not_verified: {physical.status}")

    try:
        _guard_no_archive_fallback(pkg_root)
    except Exception as exc:  # noqa: BLE001
        problems.append(str(exc))

    arch_low = str(Path(archive_dir).resolve()).replace("/", "\\").lower()
    pkg_low = str(pkg_root.resolve()).replace("/", "\\").lower() if pkg_root.exists() else str(pkg_root).lower()
    if pkg_low.startswith(arch_low) or any(pkg_low.startswith(p) for p in ARCHIVE_CAS_PREFIXES):
        problems.append("package_root_inside_archive_path")

    if same_failure_domain(pkg_root, Path(archive_dir), identity_fn=probes.volume_identity_fn):
        problems.append("backup_same_failure_domain_as_archive")

    manifest_path = pkg_root / MANIFEST_NAME
    if not manifest_path.is_file():
        return {"ok": False, "problems": problems + [f"missing_{MANIFEST_NAME}"], "refs": {}}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != PACKAGE_SCHEMA:
        problems.append(f"unexpected_package_schema: {manifest.get('schema')}")
    if manifest.get("complete") is not True:
        problems.append("package_manifest_not_complete")
    if manifest.get("recovery_validation_completed") is not True:
        problems.append("package_recovery_validation_not_completed")

    rec_sha = str(manifest.get("manifest_sha256") or "")
    calc_sha = _recompute_package_manifest_sha(manifest)
    if rec_sha != calc_sha:
        problems.append(f"package_manifest_self_sha_mismatch: {rec_sha} != {calc_sha}")

    if str(manifest.get("seed_manifest_sha256") or "").lower() != expected_seed_manifest_sha256.lower():
        problems.append("package_manifest_seed_sha_mismatch")
    if expected_priority_manifest_sha256 is not None:
        if (
            str(manifest.get("cohort_manifest_sha256") or "").lower()
            != expected_priority_manifest_sha256.lower()
        ):
            problems.append("package_manifest_priority_sha_mismatch")

    complete_path = pkg_root / "RECOVERY_COMPLETE.json"
    if not complete_path.is_file():
        problems.append("missing_RECOVERY_COMPLETE.json")
    else:
        comp = json.loads(complete_path.read_text(encoding="utf-8"))
        if comp.get("manifest_sha256") != rec_sha:
            problems.append("recovery_complete_manifest_sha_mismatch")

    for rel in (
        "SCOPE.json",
        "RECOVERY.txt",
        MEMBERSHIP_NAME,
        "cohort_manifests/du1b2_seed_initial.manifest.jsonl",
        "cohort_manifests/du1b2_priority_target_20gib.manifest.jsonl",
    ):
        if not (pkg_root / rel).is_file():
            problems.append(f"missing_recovery_metadata: {rel}")

    pkg_seed_path = pkg_root / "cohort_manifests" / "du1b2_seed_initial.manifest.jsonl"
    if pkg_seed_path.is_file():
        if sha_file(pkg_seed_path).lower() != expected_seed_manifest_sha256.lower():
            problems.append("package_seed_manifest_copy_sha_mismatch")

    # Confirm all seed source mappings are present in the priority manifest copy.
    pkg_pri_path = pkg_root / "cohort_manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    if expected_priority_manifest_sha256 is not None and pkg_pri_path.is_file():
        if sha_file(pkg_pri_path).lower() != expected_priority_manifest_sha256.lower():
            problems.append("package_priority_manifest_copy_sha_mismatch")
    covered_mappings = 0
    mapping_digest_mismatches = 0
    if pkg_pri_path.is_file():
        want = {_norm_key(os.path.normpath(p)) for p in seed_source_paths}
        want_digests = (
            {_norm_key(os.path.normpath(k)): str(v).lower() for k, v in seed_source_digests.items()}
            if seed_source_digests
            else None
        )
        found_map: set[str] = set()
        with pkg_pri_path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                sp = row.get("source_path")
                if sp:
                    nk = _norm_key(os.path.normpath(sp))
                    if nk in want:
                        found_map.add(nk)
                        if want_digests is not None:
                            got_d = str(row.get("expected_source_digest") or "").lower()
                            if got_d != want_digests.get(nk):
                                mapping_digest_mismatches += 1
        covered_mappings = len(found_map)
        if covered_mappings != len(want):
            problems.append(f"missing_seed_source_mappings_in_backup: {len(want) - covered_mappings}")
        if mapping_digest_mismatches:
            problems.append(f"backup_source_mapping_digest_mismatch: {mapping_digest_mismatches}")

    pkg_level = verify_package_level(pkg_root)
    if not pkg_level.get("ok"):
        problems.extend(f"pkg_level:{p}" for p in pkg_level.get("problems") or [])

    # Stream-reconstruct ONLY required seed digests from CAS tar packages (no D: fallback).
    refs: dict[str, dict[str, Any]] = {}
    ok_n = 0
    fail_n = 0
    total_cas_members = 0
    if pkg_level.get("ok"):
        for pkg in manifest.get("packages") or []:
            if pkg.get("role") == "metadata":
                continue
            tpath = pkg_root / "packages" / pkg["name"]
            with tarfile.open(tpath, "r") as tar:
                for member in tar:
                    arc = _check_member(member)
                    if not member.isfile() or not arc.startswith("cas/sha256/"):
                        continue
                    total_cas_members += 1
                    name = Path(arc).name
                    if name.endswith(".gz"):
                        digest, enc = name[:-3], "gzip"
                    else:
                        digest, enc = name, "identity"
                    if digest not in seed_digests or digest in refs:
                        continue
                    handle = tar.extractfile(member)
                    if handle is None:
                        fail_n += 1
                        problems.append(f"backup_member_unreadable: {arc}")
                        continue
                    try:
                        got = _hash_logical_stream(handle, encoding=enc)
                    except Exception as exc:  # noqa: BLE001
                        fail_n += 1
                        problems.append(f"backup_reconstruct_failed_{digest[:16]}: {exc}"[:160])
                        continue
                    if got != digest:
                        fail_n += 1
                        problems.append(f"backup_logical_mismatch_{digest[:16]}")
                        continue
                    refs[digest] = {"package": pkg["name"], "arcname": arc, "encoding": enc}
                    ok_n += 1

    missing = sorted(seed_digests - set(refs))
    for d in missing[:20]:
        problems.append(f"backup_missing_seed_digest_{d[:16]}")

    return {
        "ok": not problems and ok_n == len(seed_digests) and fail_n == 0 and not missing,
        "package_root": str(pkg_root),
        "package_manifest_sha256": rec_sha,
        "package_manifest_file_sha256": sha_file(manifest_path),
        "package_allocated_bytes": tree_allocated_bytes(pkg_root),
        "package_level": {
            "ok": pkg_level.get("ok"),
            "packages": pkg_level.get("packages"),
            "problems": pkg_level.get("problems"),
        },
        "total_cas_members_in_package": total_cas_members,
        "seed_source_mappings_expected": len(seed_source_paths),
        "seed_source_mappings_covered": covered_mappings,
        "seed_unique_digests_required": len(seed_digests),
        "seed_unique_digests_reconstructed_ok": ok_n,
        "seed_unique_digests_failed": fail_n,
        "seed_unique_digests_missing": len(missing),
        "fallback_guard": "d_cas_paths_refused",
        "problems": problems[:50],
        "problem_count": len(problems),
        "refs": refs,
    }


def _check_migrate_lock(repo_root: Path) -> dict[str, Any]:
    lp = repo_root / "data/logs/storage/migrate_evidence.lock"
    if not lp.is_file():
        return {"present": False, "alive": False}
    owner = LK.read_owner(lp) or {}
    pid = owner.get("pid")
    started = LK.process_start_time(int(pid)) if isinstance(pid, int) else None
    return {
        "present": True,
        "path": str(lp),
        "pid": pid,
        "acquired_at": owner.get("acquired_at"),
        "alive": started is not None,
    }


def capture_baseline(
    *,
    repo_root: Path = REPO_ROOT,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    package_root: Path = DEFAULT_PACKAGE_ROOT,
    probes: RetireProbes | None = None,
) -> dict[str, Any]:
    probes = probes or RetireProbes()
    cfg = probes.config_fn(repo_root)
    locks = probes.collector_locks_fn(repo_root)
    pause_path = repo_root / PAUSE_FLAG_REL
    proposal_path = repo_root / "data/logs/storage/source_retirement_proposal.json"
    proposal_auth = None
    if proposal_path.is_file():
        try:
            proposal_auth = json.loads(proposal_path.read_text(encoding="utf-8")).get(
                "authorized_to_delete_bodies_now"
            )
        except (OSError, ValueError):
            proposal_auth = "unreadable"

    try:
        require_bulk_execution_authorized(repo_root=repo_root, cfg=cfg, purpose="du1b3c_preflight")
        collector_guard_blocks = False
    except BulkExecutionBlocked:
        collector_guard_blocks = True

    c_probe = repo_root if repo_root.exists() else Path("C:/")
    d_probe = archive_dir if archive_dir.exists() else Path("D:/")
    physical = probes.physical_fn()
    return {
        "captured_at": _iso(),
        "c_free_bytes": probes.free_bytes_fn(c_probe),
        "d_free_bytes": probes.free_bytes_fn(d_probe),
        "c_volume": probes.volume_identity_fn(c_probe),
        "d_volume": probes.volume_identity_fn(d_probe),
        "physical_independence": physical.to_dict(),
        "_physical_obj": physical,
        "scheduled_tasks": probes.scheduled_tasks_fn(),
        "active_conflicting_processes": probes.active_processes_fn(),
        "collector_locks": locks,
        "migrate_evidence_lock": _check_migrate_lock(repo_root),
        "pause_flag_present": pause_path.is_file(),
        "pause_flag_path": str(pause_path),
        "config_flags": {
            "production_bulk_writes_enabled": cfg.production_bulk_writes_enabled,
            "bulk_writes_authorized": cfg.bulk_writes_authorized,
            "analytical_writes_authorized": cfg.analytical_writes_authorized,
            "test_bulk_writes_authorized": cfg.test_bulk_writes_authorized,
        },
        "collector_guard_blocks": collector_guard_blocks,
        "general_retirement_authorized": bool(proposal_auth) if isinstance(proposal_auth, bool) else False,
        "proposal_authorized_to_delete_bodies_now": proposal_auth,
        "legacy_retirement_journal_present": (repo_root / "data/logs/storage/retirement_journal.jsonl").is_file(),
        "package_root_exists": Path(package_root).is_dir(),
    }


def _policy_gate_problems(baseline: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    flags = baseline["config_flags"]
    if flags["production_bulk_writes_enabled"]:
        problems.append("production_bulk_writes_enabled_is_true")
    if flags["bulk_writes_authorized"]:
        problems.append("bulk_writes_authorized_is_true")
    if flags["analytical_writes_authorized"]:
        problems.append("analytical_writes_authorized_is_true")
    if not baseline["collector_guard_blocks"]:
        problems.append("collector_guard_did_not_block")
    if baseline["collector_locks"].get("any_busy"):
        problems.append("collector_lock_held")
    if not baseline["pause_flag_present"]:
        problems.append("sports_storage_pause_flag_missing")
    if baseline["migrate_evidence_lock"].get("alive"):
        problems.append("migrate_evidence_lock_alive")
    for proc in baseline.get("active_conflicting_processes") or []:
        if "error" in proc:
            problems.append(f"process_probe_error: {proc['error']}")
        else:
            problems.append(f"conflicting_process_active: pid={proc.get('ProcessId')} {proc.get('Name')}")
    for task in baseline.get("scheduled_tasks") or []:
        if "error" in task:
            problems.append(f"scheduled_task_probe_error: {task['error']}")
            continue
        tname = str(task.get("TaskName") or "")
        state = str(task.get("State") or "")
        if tname in KALSHI_TASK_NAMES and state.lower() != "disabled":
            problems.append(f"scheduled_task_not_disabled: {tname}={state}")
    if baseline.get("d_free_bytes", 0) < D_RESERVE:
        problems.append("d_below_reserve")
    return problems


def demonstrate_bounded_recovery(
    entries: list[dict[str, Any]],
    *,
    archive_dir: Path,
    package_root: Path,
    scratch_dir: Path,
    max_samples: int = 5,
) -> dict[str, Any]:
    """Demonstrate bounded recovery from (A) D: CAS and (B) C: recovery package into scratch."""
    scratch = Path(scratch_dir)
    cas_dir = scratch / "from_d_cas"
    pkg_dir = scratch / "from_c_backup"
    for d in (cas_dir, pkg_dir):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)

    picks: list[dict[str, Any]] = []
    seen: set[str] = set()
    step = max(1, len(entries) // max_samples)
    for row in entries[::step]:
        d = str(row["expected_source_digest"]).lower()
        if d in seen:
            continue
        seen.add(d)
        picks.append(row)
        if len(picks) >= max_samples:
            break

    blobs_root = archive_blobs_dir(archive_dir)
    cas_results = []
    for row in picks:
        digest = row["expected_source_digest"]
        mp = Path(row["canonical_path"]).parent / (Path(row["canonical_path"]).name[:-5] + ".meta.json")
        fake_missing = mp.parent / "__absent__.body"
        data = read_evidence_payload(fake_missing, mp, expected_sha256=digest, absolute_blob_root=blobs_root)
        got = hashlib.sha256(data).hexdigest()
        out = cas_dir / row["rel_posix"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        cas_results.append(
            {
                "rel_posix": row["rel_posix"],
                "sha256": digest,
                "ok": got == digest,
                "logical_bytes": len(data),
                "restored_path": str(out),
            }
        )

    # (B) Independent C: recovery package only — no D: CAS reads.
    needed = {r["expected_source_digest"] for r in picks}
    _guard_no_archive_fallback(package_root)
    manifest = json.loads((Path(package_root) / MANIFEST_NAME).read_text(encoding="utf-8"))
    extracted: dict[str, bytes] = {}
    for pkg in manifest.get("packages") or []:
        if pkg.get("role") == "metadata":
            continue
        with tarfile.open(Path(package_root) / "packages" / pkg["name"], "r") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                arc = _check_member(member)
                if not arc.startswith("cas/sha256/"):
                    continue
                name = Path(arc).name
                digest, enc = (name[:-3], "gzip") if name.endswith(".gz") else (name, "identity")
                if digest not in needed or digest in extracted:
                    continue
                raw = tar.extractfile(member).read()  # type: ignore[union-attr]
                extracted[digest] = gzip.decompress(raw) if enc == "gzip" else raw

    pkg_results = []
    for row in picks:
        digest = row["expected_source_digest"]
        data = extracted.get(digest)
        ok = data is not None and hashlib.sha256(data).hexdigest() == digest
        out = pkg_dir / row["rel_posix"]
        if data is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
        pkg_results.append(
            {
                "rel_posix": row["rel_posix"],
                "sha256": digest,
                "ok": ok,
                "logical_bytes": len(data) if data is not None else 0,
                "restored_path": str(out) if data is not None else None,
            }
        )

    return {
        "schema": "kel_du1b3c_recovery_demo_v1",
        "ok": (
            len(cas_results) == len(picks)
            and all(r["ok"] for r in cas_results)
            and len(pkg_results) == len(picks)
            and all(r["ok"] for r in pkg_results)
        ),
        "samples_requested": len(picks),
        "from_d_cas": cas_results,
        "from_c_backup": pkg_results,
        "scratch_dir": str(scratch),
        "fallback_guard": "d_cas_paths_refused_for_c_backup_branch",
        "production_bodies_restored": 0,
    }


def verify_post_retirement(
    entries: list[dict[str, Any]],
    *,
    retired_paths: set[str],
    manifest_path: Path,
    expected_manifest_sha256: str,
    package_root: Path,
    expected_package_manifest_sha256: str,
    archive_dir: Path,
    expected_d_serial: int,
    evidence_root: Path,
    repo_root: Path,
    probes: RetireProbes,
) -> dict[str, Any]:
    """Verify post-retirement state: retired absent, meta intact, CAS & backup verified."""
    problems: list[str] = []
    retired_absent = 0
    meta_present = 0
    retired_digests: set[str] = set()
    for row in entries:
        canon = Path(row["canonical_path"])
        mp = canon.parent / (canon.name[:-5] + ".meta.json")
        if mp.is_file():
            meta_present += 1
        else:
            problems.append(f"post_meta_missing: {mp}")
        if _norm_key(canon) in retired_paths:
            if canon.exists():
                problems.append(f"post_retired_still_exists: {canon}")
            else:
                retired_absent += 1
                retired_digests.add(row["expected_source_digest"])

    if sha_file(manifest_path).lower() != expected_manifest_sha256.lower():
        problems.append("post_sealed_manifest_changed")

    pkg_manifest = json.loads((Path(package_root) / MANIFEST_NAME).read_text(encoding="utf-8"))
    if _recompute_package_manifest_sha(pkg_manifest) != expected_package_manifest_sha256:
        problems.append("post_recovery_package_manifest_changed")

    cas_check = revalidate_authoritative_cas(
        retired_digests,
        archive_dir=archive_dir,
        expected_d_serial=expected_d_serial,
        sample_entries=[r for r in entries if _norm_key(r["canonical_path"]) in retired_paths][:8],
        probes=probes,
    )
    if not cas_check["ok"]:
        problems.extend(f"post_cas:{p}" for p in cas_check["problems"])

    # Live Fetcher.cached check against actual retired paths (with .body now absent).
    fetcher_ok = 0
    fetcher_checked = 0
    ev_root_res = Path(evidence_root).resolve()
    old_env = os.environ.get("KALSHI_ARCHIVE_DIR")
    try:
        os.environ["KALSHI_ARCHIVE_DIR"] = str(Path(archive_dir).resolve())
        for row in [r for r in entries if _norm_key(r["canonical_path"]) in retired_paths][:8]:
            canon = Path(row["canonical_path"])
            mp = canon.parent / (canon.name[:-5] + ".meta.json")
            meta = json.loads(mp.read_text(encoding="utf-8"))
            url = meta.get("url")
            if not url:
                continue
            rel = canon.relative_to(ev_root_res)
            run_id, source = rel.parts[0], rel.parts[1]
            fetcher_checked += 1
            raw = Fetcher(root=ev_root_res / run_id, cache_only=True).cached(
                source, url, meta.get("params") or None
            )
            if raw is not None and hashlib.sha256(raw.body).hexdigest() == row["expected_source_digest"]:
                fetcher_ok += 1
            else:
                problems.append(f"post_fetcher_cached_failed: {canon}")
    finally:
        if old_env is None:
            os.environ.pop("KALSHI_ARCHIVE_DIR", None)
        else:
            os.environ["KALSHI_ARCHIVE_DIR"] = old_env

    cfg_after = probes.config_fn(repo_root)
    if cfg_after.production_bulk_writes_enabled or cfg_after.bulk_writes_authorized:
        problems.append("post_production_flags_enabled")

    return {
        "ok": not problems,
        "retired_expected": len(retired_paths),
        "retired_confirmed_absent": retired_absent,
        "meta_confirmed_present": meta_present,
        "meta_expected": len(entries),
        "retired_unique_digests_verified": cas_check["unique_digests_verified_ok"],
        "retired_unique_digests_required": len(retired_digests),
        "live_fetcher_cached_ok": fetcher_ok,
        "live_fetcher_cached_checked": fetcher_checked,
        "problems": problems[:50],
    }


def execute_seed_retirement(
    *,
    authorize_token: str | None,
    confirm: str | None = None,
    execute: bool = False,
    batch_id: str = RETIRE_BATCH_ID,
    expected_batch_id: str | None = None,
    manifest_sha256: str = EXPECTED_SEED_MANIFEST_SHA256,
    expected_manifest_sha256: str = EXPECTED_SEED_MANIFEST_SHA256,
    package_seed_manifest_sha256: str | None = None,
    package_priority_manifest_sha256: str | None = None,
    manifest_path: Path | None = None,
    expected_count: int = RETIRE_EXPECTED_COUNT,
    artifact_root: Path = Path(DU1B2_ARTIFACT_ROOT),
    package_root: Path = DEFAULT_PACKAGE_ROOT,
    archive_dir: Path = DEFAULT_ARCHIVE_DIR,
    output_dir: Path | None = None,
    prior_ledger_path: Path | None = None,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
    prospective_snapshot_dir: Path | None = None,
    lock_path: Path | None = None,
    expected_d_serial: int = EXPECTED_D_SERIAL,
    expected_c_anchor: str = "C:\\",
    expected_c_serial: int | None = None,
    max_sub_batch: int = DEFAULT_MAX_SUB_BATCH,
    run_recovery_demo: bool = True,
    probes: RetireProbes | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
    _inject_after_intent: Callable[[int, Path], None] | None = None,
) -> dict[str, Any]:
    """Run complete preflight and (only if ``execute=True`` and preflight PASS) retire seed."""
    probes = probes or RetireProbes()
    exp_batch = RETIRE_BATCH_ID if expected_batch_id is None else expected_batch_id
    auth = validate_authorization(
        token=authorize_token,
        confirm=confirm,
        batch_id=batch_id,
        manifest_sha256=manifest_sha256,
        expected_batch_id=exp_batch,
        expected_manifest_sha256=expected_manifest_sha256,
        expected_count=expected_count,
        execute=execute,
    )
    if execute and (int(max_sub_batch) < 1 or int(max_sub_batch) > DEFAULT_MAX_SUB_BATCH):
        raise RetirementRefused(
            f"max_sub_batch_out_of_range: got={max_sub_batch} allowed=1..{DEFAULT_MAX_SUB_BATCH}"
        )

    mpath = Path(manifest_path) if manifest_path is not None else (
        Path(artifact_root) / "manifests" / f"{batch_id}.manifest.jsonl"
    )
    ev_root = Path(evidence_root) if evidence_root is not None else (
        Path(repo_root) / "data/cache/sports/raw_capture_v2"
    )
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(output_dir) if output_dir is not None else (DEFAULT_RETIREMENT_ROOT / run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    scratch_dir = out_dir / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    lpath = Path(lock_path) if lock_path is not None else (Path(repo_root) / RETIRE_LOCK_REL)
    ledger_path = Path(prior_ledger_path) if prior_ledger_path is not None else (out_dir / "retirement_ledger.jsonl")

    def _emit(ev: dict[str, Any]) -> None:
        if on_progress:
            on_progress(ev)

    with exclusive_retirement_lock(lpath, f"du1b3c_{'execute' if execute else 'preflight'}_{run_id}") as lock_payload:
        baseline = capture_baseline(
            repo_root=Path(repo_root),
            archive_dir=Path(archive_dir),
            package_root=Path(package_root),
            probes=probes,
        )
        physical: PhysicalIndependence = baseline.pop("_physical_obj")
        c_serial = expected_c_serial
        if c_serial is None:
            c_serial = baseline["c_volume"].get("volume_serial")

        blockers: list[str] = []
        blockers.extend(_policy_gate_problems(baseline))

        manifest_res = load_and_validate_manifest(
            mpath,
            expected_sha256=auth.manifest_sha256,
            expected_count=expected_count,
            evidence_root=ev_root,
            expected_c_anchor=expected_c_anchor,
            expected_c_serial=c_serial,
            probes=probes,
        )
        entries = manifest_res.pop("entries")
        if not manifest_res["ok"]:
            blockers.append("manifest_validation_failed")

        ledger_state = load_ledger_state(
            prior_ledger_path,
            expected_manifest_id=auth.batch_id,
            expected_manifest_sha256=auth.manifest_sha256,
        )
        if ledger_state["problems"]:
            blockers.append("prior_ledger_integrity_failed")

        if entries:
            src_res = revalidate_sources(entries, ledger_state=ledger_state, probes=probes)
            live_validated = src_res.pop("live_validated")
            already_retired = src_res.pop("already_retired")
            needs_reconcile = src_res.pop("needs_reconcile")
            if not src_res["ok"]:
                blockers.append("source_revalidation_failed")
            if execute and src_res.get("hardlink_entries_nlink_gt_1", 0) > 0:
                blockers.append("hardlink_ambiguity_present")
            unique_digests = {e["expected_source_digest"] for e in entries}
            cas_res = revalidate_authoritative_cas(
                unique_digests,
                archive_dir=Path(archive_dir),
                expected_d_serial=expected_d_serial,
                sample_entries=entries[:8],
                probes=probes,
            )
            cas_refs = cas_res.pop("refs")
            if not cas_res["ok"]:
                blockers.append("authoritative_cas_revalidation_failed")
            pkg_seed_sha = (
                package_seed_manifest_sha256
                if package_seed_manifest_sha256 is not None
                else (auth.manifest_sha256 if auth.batch_id == RETIRE_BATCH_ID else EXPECTED_SEED_MANIFEST_SHA256)
            )
            pkg_pri_sha = (
                package_priority_manifest_sha256
                if package_priority_manifest_sha256 is not None
                else (None if auth.batch_id == RETIRE_BATCH_ID else EXPECTED_PRIORITY_MANIFEST_SHA256)
            )
            bk_res = revalidate_independent_backup(
                Path(package_root),
                archive_dir=Path(archive_dir),
                seed_digests=unique_digests,
                seed_source_paths={e["canonical_path"] for e in entries},
                seed_source_digests={e["canonical_path"]: e["expected_source_digest"] for e in entries},
                expected_seed_manifest_sha256=pkg_seed_sha,
                expected_priority_manifest_sha256=pkg_pri_sha,
                physical=physical,
                probes=probes,
            )
            bk_refs = bk_res.pop("refs")
            if not bk_res["ok"]:
                blockers.append("independent_backup_revalidation_failed")
            refs_res = verify_reference_compatibility(
                entries,
                repo_root=Path(repo_root),
                evidence_root=ev_root,
                capture_dir=capture_dir,
                prospective_snapshot_dir=prospective_snapshot_dir,
                archive_blobs_root=archive_blobs_dir(Path(archive_dir)),
                scratch_dir=scratch_dir,
                max_samples=8,
            )
            if not refs_res["ok"]:
                blockers.append("REFERENCE_BLOCKED")
        else:
            live_validated, already_retired, needs_reconcile = [], [], []
            cas_refs, bk_refs = {}, {}
            src_res = {"ok": False, "skipped": True}
            cas_res = {"ok": False, "skipped": True}
            bk_res = {"ok": False, "skipped": True}
            refs_res = {"ok": False, "skipped": True, "classification": "UNKNOWN"}

        preflight_ok = not blockers
        preflight_report: dict[str, Any] = {
            "schema": "kel_du1b3c_preflight_report_v1",
            "research_only": True,
            "no_bet": True,
            "run_id": run_id,
            "decision": "PASS" if preflight_ok else "BLOCKED",
            "classification": (
                "ELIGIBLE_FOR_SEED_EXECUTION"
                if preflight_ok
                else ("REFERENCE_BLOCKED" if "REFERENCE_BLOCKED" in blockers else "BLOCKED")
            ),
            "blockers": blockers,
            "authorization": auth.to_dict(),
            "lock": {"path": str(lpath), "owner": lock_payload},
            "baseline": baseline,
            "manifest": manifest_res,
            "prior_ledger": {k: v for k, v in ledger_state.items() if k != "by_path"},
            "sources": src_res,
            "authoritative_cas": cas_res,
            "independent_backup": bk_res,
            "reference_compatibility": refs_res,
            "expected_gross_physical_recovery_bytes": src_res.get("expected_reclaimable_physical_bytes", 0),
            "exclusions": [
                "metadata_and_receipts_meta_json",
                "capture_records_and_scores",
                "cas_and_archive_objects",
                "independent_recovery_package",
                "directories_and_empty_dirs",
                "remaining_priority_cohort_outside_seed",
            ],
            "finished_at": _iso(),
        }
        preflight_path = out_dir / "preflight_report.json"
        _write_json(preflight_path, preflight_report)
        _emit({"event": "preflight_done", "decision": preflight_report["decision"], "blockers": blockers})

        result: dict[str, Any] = {
            "schema": "kel_du1b3c_execution_report_v1",
            "research_only": True,
            "no_bet": True,
            "run_id": run_id,
            "overall": "BLOCKED" if not preflight_ok else ("PREFLIGHT_PASS_NO_EXECUTE" if not execute else "PASS"),
            "preflight_decision": preflight_report["decision"],
            "classification": preflight_report["classification"],
            "blockers": blockers,
            "output_dir": str(out_dir),
            "preflight_report_path": str(preflight_path),
            "ledger_path": str(ledger_path),
            "manifest_id": auth.batch_id,
            "manifest_sha256": auth.manifest_sha256,
            "authorized_count": expected_count,
            "retired_count": len(already_retired),
            "retired_this_run": 0,
            "reconciled_count": 0,
            "failed_count": 0,
            "unattempted_count": len(live_validated),
            "logical_bytes_retired": 0,
            "allocated_bytes_retired": 0,
            "before_free": {"c_free_bytes": baseline["c_free_bytes"], "d_free_bytes": baseline["d_free_bytes"]},
            "after_free": {"c_free_bytes": baseline["c_free_bytes"], "d_free_bytes": baseline["d_free_bytes"]},
            "files_deleted_outside_manifest": 0,
            "execute_requested": bool(execute),
            "finished_at": _iso(),
        }

        if run_recovery_demo and entries and src_res.get("ok") and cas_res.get("ok") and bk_res.get("ok"):
            result["recovery_demo"] = demonstrate_bounded_recovery(
                entries,
                archive_dir=Path(archive_dir),
                package_root=Path(package_root),
                scratch_dir=scratch_dir / "recovery_demo",
            )

        if not preflight_ok or not execute:
            _write_json(out_dir / "execution_report.json", result)
            return result

        # --- Execute controlled sub-batch retirement ---
        ledger = RetirementLedger(ledger_path, manifest_id=auth.batch_id, manifest_sha256=auth.manifest_sha256)
        ledger.append("PREFLIGHT", {"decision": "PASS", "run_id": run_id, "preflight_report": str(preflight_path)})

        retired_paths: set[str] = {_norm_key(r["canonical_path"]) for r in already_retired}
        reconciled_n = 0
        for row in needs_reconcile:
            # Safe reconciliation: prior INTENT exists, file is absent, surviving CAS & backup verified.
            d = row["expected_source_digest"]
            ledger.append(
                "RECONCILED",
                {
                    "source_path": row["canonical_path"],
                    "verified_source_digest": d,
                    "authoritative_cas_ref": cas_refs.get(d),
                    "independent_backup_ref": bk_refs.get(d),
                    "post_retirement_path_state": "absent",
                    "retirement_result": "retired_reconciled",
                },
            )
            retired_paths.add(_norm_key(row["canonical_path"]))
            reconciled_n += 1

        ev_root_res = ev_root.resolve()
        before_exec_c = probes.free_bytes_fn(ev_root_res)
        before_exec_d = probes.free_bytes_fn(archive_dir)
        retired_this_run = 0
        failed_n = 0
        logical_retired = 0
        allocated_retired = 0
        errors: list[str] = []
        sub_batches: list[dict[str, Any]] = []
        stopped = False

        for start in range(0, len(live_validated), max(1, int(max_sub_batch))):
            chunk = live_validated[start : start + max(1, int(max_sub_batch))]
            sb_ok = 0
            for offset, row in enumerate(chunk):
                idx = start + offset
                canon = Path(row["canonical_path"])
                d = row["expected_source_digest"]
                cas_ref = cas_refs.get(d)
                bk_ref = bk_refs.get(d)

                # Pre-unlink individual revalidation
                pre_err: str | None = None
                if not verify_lock_owned(lpath, lock_payload):
                    pre_err = "retirement_lock_lost"
                elif probes.collector_locks_fn(Path(repo_root)).get("any_busy"):
                    pre_err = "collector_lock_acquired_mid_run"
                elif not (Path(repo_root) / PAUSE_FLAG_REL).is_file():
                    pre_err = "pause_flag_removed_mid_run"
                elif not path_under_root(canon, ev_root_res):
                    pre_err = "path_escaped_root"
                elif not canon.is_file() or canon.is_symlink() or probes.is_reparse_fn(canon):
                    pre_err = "source_changed_or_unsafe"
                else:
                    st = canon.lstat()
                    if _inode_key(st) != row["verified_inode_key"] or int(st.st_size) != row["verified_logical_bytes"]:
                        pre_err = "source_identity_changed_pre_unlink"
                    else:
                        v = probes.volume_identity_fn(canon)
                        if c_serial is not None and v.get("volume_serial") is not None and int(v["volume_serial"]) != int(c_serial):
                            pre_err = "source_volume_serial_changed"
                        elif not cas_ref or not Path(cas_ref["path"]).is_file():
                            pre_err = "authoritative_cas_disappeared"

                if pre_err:
                    failed_n += 1
                    errors.append(f"{canon}: {pre_err}")
                    ledger.append(
                        "RESULT",
                        {
                            "source_path": str(canon),
                            "verified_source_digest": d,
                            "retirement_result": "failed",
                            "post_retirement_path_state": "present" if canon.exists() else "absent",
                            "error": pre_err,
                        },
                    )
                    stopped = True
                    break

                ledger.append(
                    "INTENT",
                    {
                        "source_path": str(canon),
                        "physical_file_identity": row["verified_inode_key"],
                        "verified_source_digest": d,
                        "logical_bytes": row["verified_logical_bytes"],
                        "allocated_bytes_before": row["verified_allocated_bytes"],
                        "authoritative_cas_ref": cas_ref,
                        "independent_backup_ref": bk_ref,
                        "preflight_state": "PASS",
                        "retirement_intention_recorded": True,
                    },
                )
                if _inject_after_intent is not None:
                    _inject_after_intent(idx, canon)
                try:
                    os.unlink(canon)
                except OSError as exc:
                    failed_n += 1
                    errors.append(f"{canon}: unlink_error: {exc}")
                    ledger.append(
                        "RESULT",
                        {
                            "source_path": str(canon),
                            "verified_source_digest": d,
                            "retirement_result": "failed",
                            "post_retirement_path_state": "present" if canon.exists() else "absent",
                            "error": str(exc),
                        },
                    )
                    stopped = True
                    break

                absent = not canon.exists()
                if not absent:
                    failed_n += 1
                    errors.append(f"{canon}: still_exists_after_unlink")
                    ledger.append(
                        "RESULT",
                        {
                            "source_path": str(canon),
                            "verified_source_digest": d,
                            "retirement_result": "failed",
                            "post_retirement_path_state": "present",
                            "error": "still_exists_after_unlink",
                        },
                    )
                    stopped = True
                    break

                ledger.append(
                    "RESULT",
                    {
                        "source_path": str(canon),
                        "physical_file_identity": row["verified_inode_key"],
                        "verified_source_digest": d,
                        "logical_bytes": row["verified_logical_bytes"],
                        "allocated_bytes_before": row["verified_allocated_bytes"],
                        "authoritative_cas_ref": cas_ref,
                        "independent_backup_ref": bk_ref,
                        "preflight_state": "PASS",
                        "retirement_result": "retired",
                        "post_retirement_path_state": "absent",
                    },
                )
                retired_paths.add(_norm_key(canon))
                retired_this_run += 1
                sb_ok += 1
                logical_retired += int(row["verified_logical_bytes"])
                allocated_retired += int(row["verified_allocated_bytes"])

            # Post-sub-batch consistency check
            sb_info = {
                "sub_batch_index": len(sub_batches),
                "retired_in_batch": sb_ok,
                "c_free_bytes": probes.free_bytes_fn(ev_root_res),
                "d_free_bytes": probes.free_bytes_fn(archive_dir),
                "collector_any_busy": probes.collector_locks_fn(Path(repo_root)).get("any_busy"),
                "pause_present": (Path(repo_root) / PAUSE_FLAG_REL).is_file(),
                "lock_owned": verify_lock_owned(lpath, lock_payload),
            }
            ledger.append("SUBBATCH", sb_info)
            sub_batches.append(sb_info)
            _emit({"event": "sub_batch_done", **sb_info})
            if stopped:
                break

        after_exec_c = probes.free_bytes_fn(ev_root_res)
        after_exec_d = probes.free_bytes_fn(archive_dir)
        unattempted = len(live_validated) - retired_this_run - failed_n
        post_verify = verify_post_retirement(
            entries,
            retired_paths=retired_paths,
            manifest_path=mpath,
            expected_manifest_sha256=auth.manifest_sha256,
            package_root=Path(package_root),
            expected_package_manifest_sha256=bk_res["package_manifest_sha256"],
            archive_dir=Path(archive_dir),
            expected_d_serial=expected_d_serial,
            evidence_root=ev_root,
            repo_root=Path(repo_root),
            probes=probes,
        )
        after_c = probes.free_bytes_fn(ev_root_res)
        after_d = probes.free_bytes_fn(archive_dir)
        overall = "PASS" if (not stopped and failed_n == 0 and unattempted == 0 and post_verify["ok"]) else "PARTIAL"
        ledger.append(
            "COMPLETE",
            {
                "overall": overall,
                "retired_this_run": retired_this_run,
                "reconciled_count": reconciled_n,
                "failed_count": failed_n,
                "unattempted_count": unattempted,
                "post_verify_ok": post_verify["ok"],
            },
        )
        result.update(
            {
                "overall": overall,
                "retired_count": len(retired_paths),
                "retired_this_run": retired_this_run,
                "reconciled_count": reconciled_n,
                "failed_count": failed_n,
                "unattempted_count": unattempted,
                "logical_bytes_retired": logical_retired,
                "allocated_bytes_retired": allocated_retired,
                "before_execute_free": {"c_free_bytes": before_exec_c, "d_free_bytes": before_exec_d},
                "after_execute_free": {"c_free_bytes": after_exec_c, "d_free_bytes": after_exec_d},
                "after_free": {"c_free_bytes": after_c, "d_free_bytes": after_d},
                "observed_execute_c_free_change_bytes": after_exec_c - before_exec_c,
                "observed_c_free_change_bytes": after_c - baseline["c_free_bytes"],
                "observed_d_free_change_bytes": after_d - baseline["d_free_bytes"],
                "sub_batches": sub_batches,
                "errors": errors,
                "post_retirement_verification": post_verify,
                "ledger_integrity": {
                    k: v
                    for k, v in load_ledger_state(
                        ledger_path,
                        expected_manifest_id=auth.batch_id,
                        expected_manifest_sha256=auth.manifest_sha256,
                    ).items()
                    if k != "by_path"
                },
                "finished_at": _iso(),
            }
        )
        _write_json(out_dir / "execution_report.json", result)
        return result
