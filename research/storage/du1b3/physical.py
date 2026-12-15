"""Physical failure-domain independence for DU-1B.3.

Drive letters, volume labels, filesystem type, and volume serials alone are
insufficient. This module maps volumes to physical disks via Windows partition
and disk inspection.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from research.storage.volume import volume_identity

PhysicalProbeFn = Callable[[], dict[str, Any]]


class PhysicalIndependenceError(RuntimeError):
    def __init__(self, reason: str, *, details: dict[str, Any] | None = None):
        super().__init__(reason)
        self.reason = reason
        self.details = details or {}


@dataclass
class PhysicalIndependence:
    status: str  # VERIFIED | UNVERIFIABLE | NOT_INDEPENDENT
    ok: bool
    reason: str
    c_disk: dict[str, Any] = field(default_factory=dict)
    d_disk: dict[str, Any] = field(default_factory=dict)
    c_volume: dict[str, Any] = field(default_factory=dict)
    d_volume: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "kel_du1b3_physical_independence_v1",
            "status": self.status,
            "ok": self.ok,
            "reason": self.reason,
            "c_disk": self.c_disk,
            "d_disk": self.d_disk,
            "c_volume": self.c_volume,
            "d_volume": self.d_volume,
            "notes": list(self.notes),
            "limitations": list(self.limitations),
        }


_DEFAULT_LIMITATIONS = [
    "Physical disk independence protects against individual drive failure.",
    "It does not necessarily protect against theft, fire, ransomware, "
    "simultaneous device failure, or loss of the entire computer.",
    "Virtual disks, Storage Spaces, and other abstractions can obscure "
    "true physical independence; treat UNVERIFIABLE as a hard stop.",
]


def _powershell_disk_map() -> dict[str, Any]:
    script = r"""
$ErrorActionPreference = 'Stop'
$letters = @('C','D')
$out = @{}
foreach ($letter in $letters) {
  $part = Get-Partition -DriveLetter $letter -ErrorAction Stop
  $disk = Get-Disk -Number $part.DiskNumber -ErrorAction Stop
  $vol = Get-Volume -DriveLetter $letter -ErrorAction Stop
  $out[$letter] = @{
    drive_letter = $letter
    disk_number = [int]$part.DiskNumber
    partition_number = [int]$part.PartitionNumber
    partition_type = [string]$part.Type
    partition_size = [int64]$part.Size
    disk_friendly_name = [string]$disk.FriendlyName
    disk_model = [string]$disk.Model
    disk_serial = [string]$disk.SerialNumber
    bus_type = [string]$disk.BusType
    disk_size = [int64]$disk.Size
    partition_style = [string]$disk.PartitionStyle
    health_status = [string]$disk.HealthStatus
    volume_unique_id = [string]$vol.UniqueId
    volume_filesystem = [string]$vol.FileSystem
    volume_label = [string]$vol.FileSystemLabel
    volume_size = [int64]$vol.Size
    volume_size_remaining = [int64]$vol.SizeRemaining
  }
}
$out | ConvertTo-Json -Compress -Depth 6
"""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        raise PhysicalIndependenceError(
            "physical_disk_probe_failed",
            details={"stderr": (completed.stderr or "")[:2000], "stdout": (completed.stdout or "")[:500]},
        )
    raw = (completed.stdout or "").strip()
    if not raw:
        raise PhysicalIndependenceError("physical_disk_probe_empty")
    data = json.loads(raw)
    if not isinstance(data, dict) or "C" not in data or "D" not in data:
        raise PhysicalIndependenceError(
            "physical_disk_probe_incomplete",
            details={"keys": list(data.keys()) if isinstance(data, dict) else type(data).__name__},
        )
    return data


def assess_physical_independence(
    *,
    probe_fn: PhysicalProbeFn | None = None,
    c_path: Path | str = "C:/",
    d_path: Path | str = "D:/",
) -> PhysicalIndependence:
    """Classify C:/D: physical independence. Fail closed on ambiguity."""
    notes: list[str] = []
    try:
        mapping = (probe_fn or _powershell_disk_map)()
    except PhysicalIndependenceError as exc:
        return PhysicalIndependence(
            status="UNVERIFIABLE",
            ok=False,
            reason=exc.reason,
            notes=notes + [str(exc.details)],
            limitations=list(_DEFAULT_LIMITATIONS),
        )
    except Exception as exc:  # noqa: BLE001 — fail closed
        return PhysicalIndependence(
            status="UNVERIFIABLE",
            ok=False,
            reason=f"physical_disk_probe_exception: {exc}",
            limitations=list(_DEFAULT_LIMITATIONS),
        )

    c_disk = dict(mapping.get("C") or {})
    d_disk = dict(mapping.get("D") or {})
    c_vol = volume_identity(Path(c_path))
    d_vol = volume_identity(Path(d_path))

    c_num = c_disk.get("disk_number")
    d_num = d_disk.get("disk_number")
    if c_num is None or d_num is None:
        return PhysicalIndependence(
            status="UNVERIFIABLE",
            ok=False,
            reason="disk_number_missing",
            c_disk=c_disk,
            d_disk=d_disk,
            c_volume=c_vol,
            d_volume=d_vol,
            notes=notes,
            limitations=list(_DEFAULT_LIMITATIONS),
        )

    # Ambiguity heuristics
    for label, info in (("C", c_disk), ("D", d_disk)):
        bus = str(info.get("bus_type") or "").upper()
        name = f"{info.get('disk_friendly_name') or ''} {info.get('disk_model') or ''}".upper()
        if "VIRTUAL" in name or "VHD" in name or bus in {"FILE BACKED VIRTUAL", "SPACES"}:
            notes.append(f"{label}_may_be_virtual_or_spaces")
            return PhysicalIndependence(
                status="UNVERIFIABLE",
                ok=False,
                reason="virtual_or_storage_spaces_ambiguity",
                c_disk=c_disk,
                d_disk=d_disk,
                c_volume=c_vol,
                d_volume=d_vol,
                notes=notes,
                limitations=list(_DEFAULT_LIMITATIONS),
            )

    if int(c_num) == int(d_num):
        return PhysicalIndependence(
            status="NOT_INDEPENDENT",
            ok=False,
            reason="same_physical_disk_number",
            c_disk=c_disk,
            d_disk=d_disk,
            c_volume=c_vol,
            d_volume=d_vol,
            notes=notes + [f"shared_disk_number={c_num}"],
            limitations=list(_DEFAULT_LIMITATIONS),
        )

    c_serial = str(c_disk.get("disk_serial") or "").strip()
    d_serial = str(d_disk.get("disk_serial") or "").strip()
    if c_serial and d_serial and c_serial == d_serial:
        return PhysicalIndependence(
            status="NOT_INDEPENDENT",
            ok=False,
            reason="same_physical_disk_serial",
            c_disk=c_disk,
            d_disk=d_disk,
            c_volume=c_vol,
            d_volume=d_vol,
            notes=notes,
            limitations=list(_DEFAULT_LIMITATIONS),
        )

    notes.append(
        f"C: disk {c_num} ({c_disk.get('bus_type')}/{c_disk.get('disk_model')}); "
        f"D: disk {d_num} ({d_disk.get('bus_type')}/{d_disk.get('disk_model')})"
    )
    return PhysicalIndependence(
        status="VERIFIED",
        ok=True,
        reason="distinct_physical_disk_numbers",
        c_disk=c_disk,
        d_disk=d_disk,
        c_volume=c_vol,
        d_volume=d_vol,
        notes=notes,
        limitations=list(_DEFAULT_LIMITATIONS),
    )


def require_physical_independence(**kwargs: Any) -> PhysicalIndependence:
    result = assess_physical_independence(**kwargs)
    if not result.ok:
        raise PhysicalIndependenceError(result.reason, details=result.to_dict())
    return result
