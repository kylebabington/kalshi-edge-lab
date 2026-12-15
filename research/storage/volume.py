"""Fail-closed volume identity and destination validation.

Injectable probes keep failure cases testable without disconnecting hardware.
Volume *label* alone is never sufficient identity.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

VolumeIdentityFn = Callable[[Path], dict[str, Any]]
DiskUsageFn = Callable[[str], Any]
WritableProbeFn = Callable[[Path], bool]
ResolvePathFn = Callable[[Path], Path]
IsReparseFn = Callable[[Path], bool]
ReparseTargetFn = Callable[[Path], Path | None]


@dataclass(frozen=True)
class ExpectedVolume:
    """Explicit identity for an approved bulk volume. Label is advisory only."""

    drive_letter: str | None = None  # e.g. "D"
    volume_serial: int | None = None
    filesystem: str | None = None  # e.g. "exFAT"
    # Optional UniqueId / volume GUID string when available from config
    unique_id: str | None = None


@dataclass
class VolumeValidation:
    ok: bool
    reason: str
    path: str | None = None
    resolved_path: str | None = None
    identity: dict[str, Any] = field(default_factory=dict)
    free_bytes: int | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "path": self.path,
            "resolved_path": self.resolved_path,
            "identity": self.identity,
            "free_bytes": self.free_bytes,
            "notes": list(self.notes),
        }


def volume_identity(path: Path) -> dict[str, Any]:
    """Best-effort device identity via GetVolumeInformationW (Windows)."""
    anchor = Path(path).resolve().anchor  # 'D:\\'
    if os.name != "nt":
        return {
            "anchor": anchor,
            "volume_serial": None,
            "volume_label": None,
            "filesystem": None,
            "path": str(Path(path).resolve()),
            "probe_ok": False,
            "reason": "volume identity probe is Windows-only",
        }
    import ctypes

    serial = ctypes.c_uint(0)
    name_buf = ctypes.create_unicode_buffer(256)
    fs_buf = ctypes.create_unicode_buffer(256)
    ok = bool(
        ctypes.windll.kernel32.GetVolumeInformationW(
            anchor, name_buf, 256, ctypes.byref(serial), None, None, fs_buf, 256
        )
    )
    return {
        "anchor": anchor,
        "volume_serial": int(serial.value) if ok else None,
        "volume_label": name_buf.value if ok else None,
        "filesystem": fs_buf.value if ok else None,
        "path": str(Path(path).resolve()),
        "probe_ok": ok,
        "reason": "ok" if ok else "GetVolumeInformationW failed",
    }


def same_failure_domain(a: Path, b: Path, *, identity_fn: VolumeIdentityFn = volume_identity) -> bool:
    ia, ib = identity_fn(a), identity_fn(b)
    if ia.get("anchor") and ia.get("anchor") == ib.get("anchor"):
        return True
    if ia.get("volume_serial") and ia.get("volume_serial") == ib.get("volume_serial"):
        return True
    return False


def _norm_key(path: Path) -> str:
    """Case-insensitive comparable absolute path string for Windows."""
    text = str(path)
    try:
        text = str(path.resolve())
    except OSError:
        pass
    if os.name == "nt":
        return os.path.normcase(text)
    return text


def path_under_root(path: Path, root: Path) -> bool:
    """True if path is root or a descendant (Windows-safe, no silent escape)."""
    try:
        p = Path(path)
        r = Path(root)
        # Reject UNC / device paths for bulk roots unless they match literally.
        p_s = str(p)
        if p_s.startswith("\\\\") or p_s.startswith("//"):
            return False
        pr = Path(_norm_key(p))
        rr = Path(_norm_key(r))
        return pr == rr or rr in pr.parents
    except (OSError, ValueError):
        return False


def is_reparse_point(path: Path) -> bool:
    if os.name != "nt" or not path.exists():
        return False
    try:
        attrs = path.lstat().st_file_attributes  # type: ignore[attr-defined]
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except (OSError, AttributeError):
        try:
            return bool(path.is_symlink())
        except OSError:
            return False


def reparse_target(path: Path) -> Path | None:
    """Return junction/symlink target when resolvable; None if not a reparse or unknown."""
    try:
        if path.is_symlink():
            return Path(os.readlink(path))
    except OSError:
        pass
    if os.name == "nt":
        try:
            # pathlib may expose junction targets via resolve(strict=False) differently;
            # prefer Win32 when available through Path.readlink on 3.12+ junctions.
            target = os.readlink(path)
            if target:
                return Path(target)
        except (OSError, ValueError):
            return None
    return None


def default_writable_probe(path: Path) -> bool:
    """Attempt a tiny create/delete under path (or parent if path missing)."""
    probe_dir = path if path.is_dir() else path.parent
    if not probe_dir.exists():
        return False
    name = probe_dir / f".kel_write_probe_{os.getpid()}.tmp"
    try:
        name.write_bytes(b"0")
        name.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            name.unlink(missing_ok=True)
        except OSError:
            pass
        return False


@dataclass
class VolumeProbes:
    identity_fn: VolumeIdentityFn = volume_identity
    disk_usage_fn: DiskUsageFn = shutil.disk_usage
    writable_fn: WritableProbeFn = default_writable_probe
    resolve_fn: ResolvePathFn = lambda p: Path(p).resolve()
    is_reparse_fn: IsReparseFn = is_reparse_point
    reparse_target_fn: ReparseTargetFn = reparse_target


def validate_bulk_destination(
    path: Path | str,
    *,
    approved_roots: list[Path],
    expected: ExpectedVolume | None,
    require_exists: bool = False,
    min_free_bytes: int = 0,
    allow_create_under_validated_root: bool = True,
    probes: VolumeProbes | None = None,
) -> VolumeValidation:
    """Fail-closed validation before permitting a bulk write destination."""
    probes = probes or VolumeProbes()
    notes: list[str] = []
    raw = Path(path)
    raw_s = str(raw)
    if raw_s.startswith("\\\\") or raw_s.startswith("//") or raw_s.startswith("\\\\?\\"):
        # Allow \\?\ only when it maps to a normal drive path we already know; otherwise refuse.
        if not (raw_s.startswith("\\\\?\\") and len(raw_s) > 6 and raw_s[4].isalpha() and raw_s[5] == ":"):
            return VolumeValidation(False, "unsupported_unc_or_device_path", path=raw_s, notes=notes)

    if not approved_roots:
        return VolumeValidation(False, "no_approved_bulk_roots", path=raw_s, notes=notes)

    # Reject path traversal segments before resolve where possible.
    parts = raw.parts
    if ".." in parts:
        notes.append("path contains parent-directory segment")

    try:
        resolved = probes.resolve_fn(raw)
    except OSError as exc:
        return VolumeValidation(
            False, f"path_resolve_failed: {exc}", path=raw_s, notes=notes
        )

    under = [r for r in approved_roots if path_under_root(resolved, r)]
    if not under:
        # Also check unresolved logical containment against each root's norm key.
        under = [r for r in approved_roots if path_under_root(raw, r)]
    if not under:
        return VolumeValidation(
            False,
            "destination_outside_approved_roots",
            path=raw_s,
            resolved_path=str(resolved),
            notes=notes,
        )

    # Reparse escape: if any path component under the destination is a reparse
    # whose target leaves approved roots, refuse.
    cursor = resolved
    chain: list[Path] = []
    while True:
        chain.append(cursor)
        if probes.is_reparse_fn(cursor):
            target = probes.reparse_target_fn(cursor)
            notes.append(f"reparse_at={cursor}")
            if target is None:
                return VolumeValidation(
                    False,
                    "reparse_target_unresolvable",
                    path=raw_s,
                    resolved_path=str(resolved),
                    notes=notes,
                )
            try:
                t_res = probes.resolve_fn(target if target.is_absolute() else cursor.parent / target)
            except OSError as exc:
                return VolumeValidation(
                    False,
                    f"reparse_resolve_failed: {exc}",
                    path=raw_s,
                    resolved_path=str(resolved),
                    notes=notes,
                )
            if not any(path_under_root(t_res, r) for r in approved_roots):
                # Target may still be on the approved *volume* as a sibling root —
                # require containment in approved roots, not merely same drive.
                return VolumeValidation(
                    False,
                    "junction_or_symlink_escapes_approved_roots",
                    path=raw_s,
                    resolved_path=str(resolved),
                    identity=probes.identity_fn(t_res),
                    notes=notes + [f"reparse_target={t_res}"],
                )
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent

    exists = resolved.exists()
    if not exists:
        if require_exists:
            return VolumeValidation(
                False,
                "destination_missing",
                path=raw_s,
                resolved_path=str(resolved),
                notes=notes,
            )
        if not allow_create_under_validated_root:
            return VolumeValidation(
                False,
                "destination_missing_create_disabled",
                path=raw_s,
                resolved_path=str(resolved),
                notes=notes,
            )
        # Parent must exist under an approved root (no auto-create of volume roots).
        parent = resolved.parent
        if not parent.exists():
            return VolumeValidation(
                False,
                "parent_directory_missing",
                path=raw_s,
                resolved_path=str(resolved),
                notes=notes,
            )
        if not any(path_under_root(parent, r) for r in approved_roots):
            return VolumeValidation(
                False,
                "parent_outside_approved_roots",
                path=raw_s,
                resolved_path=str(resolved),
                notes=notes,
            )

    identity = probes.identity_fn(resolved if exists else resolved.parent)
    if not identity.get("probe_ok", True) and identity.get("volume_serial") is None:
        return VolumeValidation(
            False,
            "volume_identity_unverifiable",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            notes=notes,
        )

    if expected is None:
        return VolumeValidation(
            False,
            "expected_volume_identity_not_configured",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            notes=notes + ["refuse bulk write without explicit volume identity"],
        )

    if expected.volume_serial is None and expected.unique_id is None:
        return VolumeValidation(
            False,
            "expected_volume_serial_or_unique_id_required",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            notes=notes + ["volume label alone is not sufficient"],
        )

    if expected.drive_letter:
        want = expected.drive_letter.rstrip(":").upper()
        anchor = str(identity.get("anchor") or "")
        got = anchor[:1].upper() if anchor else ""
        if got != want:
            return VolumeValidation(
                False,
                "drive_letter_mismatch",
                path=raw_s,
                resolved_path=str(resolved),
                identity=identity,
                notes=notes + [f"expected={want}: got_anchor={anchor}"],
            )

    if expected.volume_serial is not None:
        got_serial = identity.get("volume_serial")
        if got_serial is None or int(got_serial) != int(expected.volume_serial):
            return VolumeValidation(
                False,
                "volume_serial_mismatch",
                path=raw_s,
                resolved_path=str(resolved),
                identity=identity,
                notes=notes,
            )

    if expected.filesystem:
        got_fs = (identity.get("filesystem") or "").upper()
        if got_fs != expected.filesystem.upper():
            return VolumeValidation(
                False,
                "filesystem_mismatch",
                path=raw_s,
                resolved_path=str(resolved),
                identity=identity,
                notes=notes,
            )

    if expected.unique_id:
        # Optional; only enforced when the probe surfaces unique_id.
        got_uid = identity.get("unique_id")
        if got_uid and str(got_uid) != str(expected.unique_id):
            return VolumeValidation(
                False,
                "volume_unique_id_mismatch",
                path=raw_s,
                resolved_path=str(resolved),
                identity=identity,
                notes=notes,
            )

    probe_path = resolved if exists else resolved.parent
    try:
        usage = probes.disk_usage_fn(str(probe_path))
        free_bytes = int(usage.free)
    except OSError as exc:
        return VolumeValidation(
            False,
            f"disk_usage_failed: {exc}",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            notes=notes,
        )

    if free_bytes < min_free_bytes:
        return VolumeValidation(
            False,
            "insufficient_free_space",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            free_bytes=free_bytes,
            notes=notes + [f"need>={min_free_bytes} have={free_bytes}"],
        )

    if not probes.writable_fn(probe_path):
        return VolumeValidation(
            False,
            "destination_not_writable",
            path=raw_s,
            resolved_path=str(resolved),
            identity=identity,
            free_bytes=free_bytes,
            notes=notes,
        )

    # Refuse if approved root itself resolves onto C: when expected drive is not C.
    if expected.drive_letter and expected.drive_letter.rstrip(":").upper() != "C":
        for r in under:
            try:
                r_id = probes.identity_fn(r if r.exists() else r.anchor)
                r_anchor = str(r_id.get("anchor") or "").upper()
                if r_anchor.startswith("C"):
                    return VolumeValidation(
                        False,
                        "approved_root_on_prohibited_c_volume",
                        path=raw_s,
                        resolved_path=str(resolved),
                        identity=identity,
                        free_bytes=free_bytes,
                        notes=notes,
                    )
            except OSError:
                return VolumeValidation(
                    False,
                    "approved_root_identity_failed",
                    path=raw_s,
                    resolved_path=str(resolved),
                    identity=identity,
                    free_bytes=free_bytes,
                    notes=notes,
                )

    return VolumeValidation(
        True,
        "ok",
        path=raw_s,
        resolved_path=str(resolved),
        identity=identity,
        free_bytes=free_bytes,
        notes=notes,
    )


def refuse_c_bulk_fallback(path: Path | str, *, expected_drive: str = "D") -> VolumeValidation:
    """Explicit refusal helper when a bulk path would land on C:."""
    p = Path(path)
    try:
        anchor = p.resolve().anchor.upper()
    except OSError:
        anchor = str(p).upper()[:3]
    if anchor.startswith("C"):
        return VolumeValidation(
            False,
            "bulk_write_to_c_refused",
            path=str(p),
            notes=[f"expected drive {expected_drive}:; no silent C: fallback"],
        )
    return VolumeValidation(True, "ok", path=str(p))
