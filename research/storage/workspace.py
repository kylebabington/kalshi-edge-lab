"""Bounded workspace admission and reservations for Kalshi bulk operations.

Coordinates Kalshi jobs only — does not protect against unrelated external
disk consumers. TTL expiry alone never auto-reclaims a reservation.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT
from research.sports.ops.lock import owner_state, process_start_time

from .config import StorageConfig, load_config
from .intent import StorageIntent
from .roots import load_isolation_roots
from .volume import ExpectedVolume, VolumeProbes, volume_identity


class WorkspaceAdmissionError(RuntimeError):
    def __init__(self, reason: str, *, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class WorkspaceRequest:
    estimated_output_bytes: int = 0
    estimated_temp_bytes: int = 0
    estimated_spill_bytes: int = 0
    safety_margin_bytes: int = 0
    destination_root: Path | None = None
    expected_memory_bytes: int | None = None
    intent: StorageIntent = StorageIntent.TEMPORARY_PROCESSING
    operation: str = "workspace"
    already_materialized_bytes: int = 0  # bytes already on disk for this op

    @property
    def total_new_bytes(self) -> int:
        return max(
            0,
            int(self.estimated_output_bytes)
            + int(self.estimated_temp_bytes)
            + int(self.estimated_spill_bytes)
            + int(self.safety_margin_bytes),
        )


@dataclass
class WorkspaceReservation:
    reservation_id: str
    operation: str
    intent: str
    pid: int
    process_start_utc: str | None
    host: str
    destination_root: str
    volume_serial: int | None
    volume_anchor: str | None
    reserved_bytes: int
    already_materialized_bytes: int
    created_at: str
    last_heartbeat_at: str
    released: bool = False
    released_at: str | None = None
    orphan_candidate: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkspaceReservation:
        return cls(
            reservation_id=str(raw["reservation_id"]),
            operation=str(raw.get("operation") or ""),
            intent=str(raw.get("intent") or ""),
            pid=int(raw["pid"]),
            process_start_utc=raw.get("process_start_utc"),
            host=str(raw.get("host") or ""),
            destination_root=str(raw["destination_root"]),
            volume_serial=raw.get("volume_serial"),
            volume_anchor=raw.get("volume_anchor"),
            reserved_bytes=int(raw.get("reserved_bytes") or 0),
            already_materialized_bytes=int(raw.get("already_materialized_bytes") or 0),
            created_at=str(raw.get("created_at") or ""),
            last_heartbeat_at=str(raw.get("last_heartbeat_at") or ""),
            released=bool(raw.get("released")),
            released_at=raw.get("released_at"),
            orphan_candidate=bool(raw.get("orphan_candidate")),
            notes=list(raw.get("notes") or []),
        )


def _ops_dir(repo_root: Path) -> Path:
    roots = load_isolation_roots(repo_root)
    return roots.ops_state_root or (repo_root / "data" / "logs" / "storage")


def _ledger_path(repo_root: Path, cfg: StorageConfig) -> Path:
    return _ops_dir(repo_root) / cfg.workspace_reservation_rel


def _lock_path(repo_root: Path, cfg: StorageConfig) -> Path:
    return _ops_dir(repo_root) / cfg.workspace_lock_rel


def _acquire_file_lock(lock_path: Path, *, timeout_s: float = 30.0) -> int:
    """Exclusive lock via O_CREAT|O_EXCL spin (Windows-safe, no extra deps)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(
                fd,
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "process_start_utc": process_start_time(os.getpid()),
                        "acquired_utc": _iso_now(),
                    }
                ).encode("utf-8"),
            )
            return fd
        except FileExistsError:
            # Stale lock reclaim only when owner process is confirmed dead.
            try:
                owner = json.loads(lock_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                owner = None
            state = owner_state(owner)
            if state == "dead":
                try:
                    lock_path.unlink()
                    continue
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                raise WorkspaceAdmissionError(
                    "workspace_lock_timeout",
                    details={"lock": str(lock_path), "owner": owner},
                )
            time.sleep(0.05)


def _release_file_lock(lock_path: Path, fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        lock_path.unlink()
    except OSError:
        pass


def _load_ledger(path: Path) -> list[WorkspaceReservation]:
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = raw.get("reservations") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return []
    out: list[WorkspaceReservation] = []
    for item in rows:
        if isinstance(item, dict):
            try:
                out.append(WorkspaceReservation.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _save_ledger(path: Path, reservations: list[WorkspaceReservation]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": "kel_workspace_reservations_v1",
        "research_only": True,
        "no_bet": True,
        "updated_at": _iso_now(),
        "reservations": [r.to_dict() for r in reservations],
        "accounting_note": (
            "Active reserved capacity counts outstanding reserved_bytes. "
            "already_materialized_bytes are informational and must not be "
            "double-counted against free space (disk_usage already reflects them)."
        ),
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def annotate_orphans(reservations: list[WorkspaceReservation]) -> list[WorkspaceReservation]:
    """Mark confirmed-dead owners as orphan_candidate; never auto-release on TTL."""
    out: list[WorkspaceReservation] = []
    for r in reservations:
        if r.released:
            out.append(r)
            continue
        state = owner_state(
            {"pid": r.pid, "process_start_utc": r.process_start_utc}
        )
        if state == "dead":
            r.orphan_candidate = True
            note = "owner_process_confirmed_dead"
            if note not in r.notes:
                r.notes.append(note)
        elif state == "unknown":
            note = "owner_identity_ambiguous_retain_conservatively"
            if note not in r.notes:
                r.notes.append(note)
            r.orphan_candidate = False
        else:
            r.orphan_candidate = False
        out.append(r)
    return out


def active_reserved_bytes(
    reservations: list[WorkspaceReservation],
    *,
    destination_root: Path | None = None,
    volume_serial: int | None = None,
) -> int:
    """Sum outstanding reserved capacity for the destination volume/root.

    Orphan candidates remain counted until an operator explicitly releases them
    (conservative). Materialized bytes are NOT added here.
    """
    total = 0
    dest_key = str(destination_root.resolve()) if destination_root else None
    for r in reservations:
        if r.released:
            continue
        if dest_key and str(Path(r.destination_root)) != dest_key:
            # Still count same-volume reservations via serial when available.
            if volume_serial is None or r.volume_serial != volume_serial:
                continue
        elif volume_serial is not None and r.volume_serial is not None:
            if r.volume_serial != volume_serial and not dest_key:
                continue
        total += max(0, int(r.reserved_bytes))
    return total


def admit_workspace(
    request: WorkspaceRequest,
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
    free_bytes: int | None = None,
    probes: VolumeProbes | None = None,
    d_reserve_bytes: int | None = None,
) -> WorkspaceReservation:
    """Admit and persist a workspace reservation under exclusive lock."""
    cfg = cfg or load_config(root=repo_root)
    if request.destination_root is None:
        raise WorkspaceAdmissionError("destination_root_required")
    dest = Path(request.destination_root).resolve()
    probes = probes or VolumeProbes()
    identity = probes.identity_fn(dest)
    serial = identity.get("volume_serial")
    anchor = identity.get("anchor")

    if free_bytes is None:
        usage = probes.disk_usage_fn(str(dest if dest.exists() else dest.anchor))
        free_bytes = int(usage.free)

    reserve = int(d_reserve_bytes if d_reserve_bytes is not None else cfg.d_reserve_bytes)
    need = reserve + request.total_new_bytes

    lock = _lock_path(repo_root, cfg)
    ledger = _ledger_path(repo_root, cfg)
    fd = _acquire_file_lock(lock)
    try:
        rows = annotate_orphans(_load_ledger(ledger))
        outstanding = active_reserved_bytes(
            rows, destination_root=dest, volume_serial=int(serial) if serial is not None else None
        )
        # free_bytes already reflects materialized data; do not subtract
        # already_materialized_bytes again. Only outstanding reservations.
        available_for_new = free_bytes - outstanding
        if available_for_new < need:
            raise WorkspaceAdmissionError(
                "insufficient_workspace_capacity",
                details={
                    "free_bytes": free_bytes,
                    "outstanding_reserved_bytes": outstanding,
                    "available_for_new": available_for_new,
                    "required_bytes": need,
                    "d_reserve_bytes": reserve,
                    "request_bytes": request.total_new_bytes,
                },
            )

        reservation = WorkspaceReservation(
            reservation_id=str(uuid.uuid4()),
            operation=request.operation,
            intent=request.intent.value,
            pid=os.getpid(),
            process_start_utc=process_start_time(os.getpid()),
            host=os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "",
            destination_root=str(dest),
            volume_serial=int(serial) if serial is not None else None,
            volume_anchor=str(anchor) if anchor else None,
            reserved_bytes=request.total_new_bytes,
            already_materialized_bytes=int(request.already_materialized_bytes),
            created_at=_iso_now(),
            last_heartbeat_at=_iso_now(),
            notes=[
                "external_processes_may_still_consume_free_space",
                "ttl_expiry_does_not_auto_reclaim",
            ],
        )
        rows.append(reservation)
        _save_ledger(ledger, rows)
        return reservation
    finally:
        _release_file_lock(lock, fd)


def heartbeat_reservation(
    reservation_id: str,
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
) -> WorkspaceReservation:
    cfg = cfg or load_config(root=repo_root)
    lock = _lock_path(repo_root, cfg)
    ledger = _ledger_path(repo_root, cfg)
    fd = _acquire_file_lock(lock)
    try:
        rows = _load_ledger(ledger)
        for r in rows:
            if r.reservation_id == reservation_id and not r.released:
                if r.pid != os.getpid():
                    raise WorkspaceAdmissionError(
                        "heartbeat_pid_mismatch",
                        details={"reservation_id": reservation_id, "owner_pid": r.pid},
                    )
                r.last_heartbeat_at = _iso_now()
                _save_ledger(ledger, rows)
                return r
        raise WorkspaceAdmissionError(
            "reservation_not_found", details={"reservation_id": reservation_id}
        )
    finally:
        _release_file_lock(lock, fd)


def release_reservation(
    reservation_id: str,
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
    force_orphan: bool = False,
) -> WorkspaceReservation:
    """Release a reservation. force_orphan allows operator release of confirmed orphans."""
    cfg = cfg or load_config(root=repo_root)
    lock = _lock_path(repo_root, cfg)
    ledger = _ledger_path(repo_root, cfg)
    fd = _acquire_file_lock(lock)
    try:
        rows = annotate_orphans(_load_ledger(ledger))
        for r in rows:
            if r.reservation_id != reservation_id:
                continue
            if r.released:
                return r
            if r.pid != os.getpid() and not (force_orphan and r.orphan_candidate):
                raise WorkspaceAdmissionError(
                    "release_not_owner",
                    details={
                        "reservation_id": reservation_id,
                        "owner_pid": r.pid,
                        "orphan_candidate": r.orphan_candidate,
                    },
                )
            r.released = True
            r.released_at = _iso_now()
            r.last_heartbeat_at = r.released_at
            _save_ledger(ledger, rows)
            return r
        raise WorkspaceAdmissionError(
            "reservation_not_found", details={"reservation_id": reservation_id}
        )
    finally:
        _release_file_lock(lock, fd)


def checkpoint_workspace_capacity(
    reservation: WorkspaceReservation,
    *,
    min_free_bytes: int,
    probes: VolumeProbes | None = None,
) -> dict[str, Any]:
    """Runtime free-space checkpoint. Abort signal only — does not delete sources."""
    probes = probes or VolumeProbes()
    dest = Path(reservation.destination_root)
    try:
        identity = probes.identity_fn(dest)
        if (
            reservation.volume_serial is not None
            and identity.get("volume_serial") is not None
            and int(identity["volume_serial"]) != int(reservation.volume_serial)
        ):
            return {
                "ok": False,
                "reason": "destination_volume_changed",
                "identity": identity,
                "action": "abort_without_publishing_incomplete_outputs",
            }
        usage = probes.disk_usage_fn(str(dest if dest.exists() else dest.anchor))
        free_bytes = int(usage.free)
    except OSError as exc:
        return {
            "ok": False,
            "reason": f"checkpoint_probe_failed: {exc}",
            "action": "abort_without_publishing_incomplete_outputs",
        }
    if free_bytes < min_free_bytes:
        return {
            "ok": False,
            "reason": "runtime_insufficient_free_space",
            "free_bytes": free_bytes,
            "min_free_bytes": min_free_bytes,
            "action": "abort_without_publishing_incomplete_outputs",
        }
    return {"ok": True, "reason": "ok", "free_bytes": free_bytes}


def list_reservations(
    *,
    repo_root: Path = REPO_ROOT,
    cfg: StorageConfig | None = None,
) -> list[dict[str, Any]]:
    cfg = cfg or load_config(root=repo_root)
    rows = annotate_orphans(_load_ledger(_ledger_path(repo_root, cfg)))
    return [r.to_dict() for r in rows]
