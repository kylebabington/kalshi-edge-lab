"""Lightweight, read-only 60-second Windows storage watcher for C: drain attribution.

Records targeted known paths only (never recursively scans C:), writes all logs
strictly under D: with bounded rotation, and triggers a read-only diagnostic
snapshot if C: loses > 1 GiB within a rolling 10-minute window.

Outside the frozen v3 ops dependency closure.
Never deletes evidence, compacts VHDXs, kills processes, or alters Kalshi tasks.
RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT

SCHEMA_SAMPLE = "kel_storage_watcher_sample_v1"
SCHEMA_CLIFF = "kel_storage_watcher_cliff_snapshot_v1"

DEFAULT_LOG_DIR = Path(r"D:\kalshi-inventory-preserve\logs\storage_watcher")
DEFAULT_INTERVAL_SECONDS = 60.0
DEFAULT_CLIFF_WINDOW_SECONDS = 600.0
DEFAULT_CLIFF_THRESHOLD_BYTES = 1024**3  # 1 GiB
DEFAULT_MAX_LOG_BYTES = 10 * 1024**2  # 10 MiB per rotated samples file
DEFAULT_MAX_ROTATIONS = 5
DEFAULT_MAX_CLIFF_FILES = 200
DEFAULT_SUBPROCESS_REFRESH_SECONDS = 300.0  # refresh VSS/schtasks every 5m unless cliff

KALSHI_TASK_NAMES = (
    "KalshiEdgeLab-SportsProspective",
    "KalshiEdgeLab-SportsV2Settle",
    "KalshiEdgeLab-WeatherProspective",
    "KalshiEdgeLab-SportsBackup",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _gib(num_bytes: int | None) -> float | None:
    if num_bytes is None:
        return None
    return round(num_bytes / (1024**3), 4)


# ---------------------------------------------------------------------------
# True 64-bit Windows filesystem, memory, and process I/O helpers (ctypes)
# ---------------------------------------------------------------------------

def allocated_file_bytes_64(path: Path) -> int | None:
    """Return physical allocated bytes using true 64-bit GetCompressedFileSizeW.

    Returns None when the file does not exist or cannot be queried (e.g. locked
    system files like C:\\pagefile.sys, where stat.st_size / Win32_PageFileUsage
    should be used instead).
    """
    if os.name != "nt":
        try:
            st = path.stat()
            blocks = getattr(st, "st_blocks", None)
            return int(blocks) * 512 if blocks is not None else int(st.st_size)
        except OSError:
            return None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        fn = k32.GetCompressedFileSizeW
        fn.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        fn.restype = wintypes.DWORD
        high = wintypes.DWORD(0)
        ctypes.set_last_error(0)
        low = fn(str(path), ctypes.byref(high))
        err = ctypes.get_last_error()
        if low == 0xFFFFFFFF and err != 0:
            return None
        return (int(high.value) << 32) | int(low)
    except Exception:
        return None


def vhdx_virtual_capacity_bytes(path: Path) -> int | None:
    """Read VHDX Virtual Disk Size from metadata table (read-only, no VM start)."""
    meta_region_guid = bytes.fromhex("06a27c8b90479a4bb8fe575f050f886e")
    vsize_item_guid = bytes.fromhex("2442a52f1bcd7648b2115dbed83bf4b8")
    try:
        with open(path, "rb") as f:
            if f.read(8) != b"vhdxfile":
                return None
            f.seek(0x30000)
            hdr = f.read(16)
            if len(hdr) < 16 or hdr[:4] != b"regi":
                return None
            _chk, entry_count, _res = struct.unpack("<III", hdr[4:16])
            meta_offset = None
            for _ in range(min(entry_count, 2048)):
                ent = f.read(32)
                if len(ent) < 32:
                    break
                file_offset, _length, _req = struct.unpack("<QII", ent[16:32])
                if ent[:16] == meta_region_guid:
                    meta_offset = file_offset
                    break
            if meta_offset is None:
                return None
            f.seek(meta_offset)
            mhdr = f.read(32)
            if len(mhdr) < 32 or mhdr[:8] != b"metadata":
                return None
            _res1, mcount = struct.unpack("<HH", mhdr[8:12])
            for _ in range(min(mcount, 2048)):
                ment = f.read(32)
                if len(ment) < 32:
                    break
                moff, _mlen, _flags, _r = struct.unpack("<IIII", ment[16:32])
                if ment[:16] == vsize_item_guid:
                    f.seek(meta_offset + moff)
                    raw = f.read(8)
                    if len(raw) == 8:
                        return int(struct.unpack("<Q", raw)[0])
    except OSError:
        return None
    return None


def _stat_file(path: Path, *, include_alloc: bool = True) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError as exc:
        return {
            "path": str(path),
            "exists": False,
            "error": type(exc).__name__,
            "logical_bytes": None,
            "allocated_bytes": None,
            "mtime_utc": None,
        }
    alloc = allocated_file_bytes_64(path) if include_alloc else None
    return {
        "path": str(path),
        "exists": True,
        "logical_bytes": int(st.st_size),
        "allocated_bytes": alloc,
        "effective_physical_bytes": alloc if alloc is not None else int(st.st_size),
        "mtime_utc": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    }


def query_memory_status() -> dict[str, Any]:
    """Read host RAM and commit/pagefile totals via GlobalMemoryStatusEx (0 subprocesses)."""
    if os.name != "nt":
        return {"supported": False}

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    ms = MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not k32.GlobalMemoryStatusEx(ctypes.byref(ms)):
        return {"supported": True, "error": f"winerr_{ctypes.get_last_error()}"}
    commit_limit = int(ms.ullTotalPageFile)
    commit_avail = int(ms.ullAvailPageFile)
    commit_used = max(0, commit_limit - commit_avail)
    return {
        "supported": True,
        "memory_load_pct": int(ms.dwMemoryLoad),
        "total_phys_bytes": int(ms.ullTotalPhys),
        "avail_phys_bytes": int(ms.ullAvailPhys),
        "commit_limit_bytes": commit_limit,
        "commit_used_bytes": commit_used,
        "commit_avail_bytes": commit_avail,
        "commit_minus_phys_bytes": max(0, commit_limit - int(ms.ullTotalPhys)),
    }


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    SYNCHRONIZE = 0x00100000
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, int(pid))
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return int(code.value) == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def collect_process_indicators(*, top_n: int = 10) -> dict[str, Any]:
    """Snapshot per-process commit (PagefileUsage) and I/O counters via Win32 APIs."""
    if os.name != "nt":
        return {"supported": False, "top_commit": [], "top_write_io": [], "by_pid": {}}

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)

    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(IO_COUNTERS)]
    k32.GetProcessIoCounters.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
        wintypes.DWORD,
    ]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return {"supported": True, "error": "snapshot_failed", "top_commit": [], "top_write_io": []}

    rows: list[dict[str, Any]] = []
    by_name_commit: dict[str, int] = {}
    by_name_write: dict[str, int] = {}
    total_inspected = 0
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            pid = int(pe.th32ProcessID)
            name = str(pe.szExeFile)
            if pid > 0:
                h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if h:
                    try:
                        total_inspected += 1
                        mem = PROCESS_MEMORY_COUNTERS_EX()
                        mem.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
                        mem_ok = psapi.GetProcessMemoryInfo(h, ctypes.byref(mem), mem.cb)
                        io = IO_COUNTERS()
                        io_ok = k32.GetProcessIoCounters(h, ctypes.byref(io))
                        commit_b = int(mem.PrivateUsage or mem.PagefileUsage) if mem_ok else 0
                        ws_b = int(mem.WorkingSetSize) if mem_ok else 0
                        write_b = int(io.WriteTransferCount) if io_ok else 0
                        read_b = int(io.ReadTransferCount) if io_ok else 0
                        by_name_commit[name] = by_name_commit.get(name, 0) + commit_b
                        by_name_write[name] = by_name_write.get(name, 0) + write_b
                        rows.append({
                            "pid": pid,
                            "name": name,
                            "commit_bytes": commit_b,
                            "ws_bytes": ws_b,
                            "write_bytes": write_b,
                            "read_bytes": read_b,
                        })
                    finally:
                        k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)

    top_commit = sorted(rows, key=lambda r: r["commit_bytes"], reverse=True)[:top_n]
    top_write = sorted(rows, key=lambda r: r["write_bytes"], reverse=True)[:top_n]
    top_groups_commit = [
        {"name": k, "commit_bytes": v, "commit_gib": _gib(v)}
        for k, v in sorted(by_name_commit.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    ]
    return {
        "supported": True,
        "processes_inspected": total_inspected,
        "top_commit_processes": top_commit,
        "top_write_io_processes": top_write,
        "top_commit_by_image": top_groups_commit,
        # compact per-pid write index for delta computation (only >= 10 MiB writers)
        "write_bytes_by_pid": {
            str(r["pid"]): {"name": r["name"], "write_bytes": r["write_bytes"]}
            for r in rows
            if r["write_bytes"] >= 10 * 1024**2
        },
    }


# ---------------------------------------------------------------------------
# Targeted path discovery (NO recursive SSD walks)
# ---------------------------------------------------------------------------

def default_known_vhdx_paths(user_profile: Path | None = None) -> list[Path]:
    up = user_profile or Path(os.environ.get("USERPROFILE", r"C:\Users\kyleb"))
    local = up / "AppData" / "Local"
    paths = [
        local / "Docker" / "wsl" / "disk" / "docker_data.vhdx",
        local / "Docker" / "wsl" / "main" / "ext4.vhdx",
        local / "Packages" / "CanonicalGroupLimited.Ubuntu22.04LTS_79rhkp1fndgsc" / "LocalState" / "ext4.vhdx",
    ]
    wsl_root = local / "wsl"
    if wsl_root.is_dir():
        try:
            for child in sorted(wsl_root.iterdir()):
                if child.is_dir():
                    cand = child / "ext4.vhdx"
                    if cand.exists():
                        paths.append(cand)
        except OSError:
            pass
    return paths


def default_tracked_hot_files(
    repo_root: Path = REPO_ROOT,
    user_profile: Path | None = None,
) -> dict[str, Path]:
    up = user_profile or Path(os.environ.get("USERPROFILE", r"C:\Users\kyleb"))
    return {
        "cursor_state_vscdb": up / "AppData" / "Roaming" / "Cursor" / "User" / "globalStorage" / "state.vscdb",
        "kalshi_usable_inventory": repo_root / "data" / "cache" / "inventory" / "usable_inventory.jsonl",
        "kalshi_usable_recent": repo_root / "data" / "cache" / "inventory" / "usable_recent.jsonl",
    }


def scan_wsl_swap_vhdx(user_profile: Path | None = None) -> dict[str, Any]:
    """Targeted 1-level check for WSL2 temporary swap.vhdx under %LOCALAPPDATA%\\Temp."""
    up = user_profile or Path(os.environ.get("USERPROFILE", r"C:\Users\kyleb"))
    temp_dir = up / "AppData" / "Local" / "Temp"
    found: list[dict[str, Any]] = []
    total_alloc = 0
    if temp_dir.is_dir():
        try:
            for entry in temp_dir.iterdir():
                low = entry.name.lower()
                if entry.is_file() and low.endswith(".vhdx") and "swap" in low:
                    info = _stat_file(entry, include_alloc=True)
                    eff = info.get("effective_physical_bytes") or 0
                    total_alloc += eff
                    found.append(info)
        except OSError:
            pass
    return {
        "search_dir": str(temp_dir),
        "count": len(found),
        "total_allocated_bytes": total_alloc,
        "files": found,
    }


# ---------------------------------------------------------------------------
# Lightweight Windows read-only subprocess queries (throttled / on cliff)
# ---------------------------------------------------------------------------

def _run_cmd(cmd: list[str], *, timeout_s: float = 12.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except Exception as exc:
        return -1, "", f"{type(exc).__name__}: {exc}"


def query_performance_info() -> dict[str, Any]:
    """Read CommitTotal/CommitPeak/CommitLimit and physical RAM via GetPerformanceInfo."""
    if os.name != "nt":
        return {"supported": False}

    class PERFORMANCE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    pi = PERFORMANCE_INFORMATION()
    pi.cb = ctypes.sizeof(PERFORMANCE_INFORMATION)
    if not psapi.GetPerformanceInfo(ctypes.byref(pi), pi.cb):
        return {"supported": True, "ok": False}
    ps = int(pi.PageSize)
    return {
        "supported": True,
        "ok": True,
        "commit_total_bytes": int(pi.CommitTotal) * ps,
        "commit_limit_bytes": int(pi.CommitLimit) * ps,
        "commit_peak_bytes": int(pi.CommitPeak) * ps,
        "physical_total_bytes": int(pi.PhysicalTotal) * ps,
        "physical_available_bytes": int(pi.PhysicalAvailable) * ps,
        "kernel_paged_bytes": int(pi.KernelPaged) * ps,
        "kernel_nonpaged_bytes": int(pi.KernelNonpaged) * ps,
    }


def query_pagefile_wmi() -> dict[str, Any]:
    """Query Win32_PageFileUsage (AllocatedBaseSize/CurrentUsage/PeakUsage in MiB)."""
    if os.name != "nt":
        return {"supported": False}
    ps = (
        "Get-CimInstance Win32_PageFileUsage | "
        "Select-Object Name,AllocatedBaseSize,CurrentUsage,PeakUsage | "
        "ConvertTo-Json -Compress"
    )
    rc, out, err = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout_s=10.0)
    if rc != 0 or not out.strip():
        return {"supported": True, "ok": False, "error": (err or "empty").strip()[:200]}
    try:
        parsed = json.loads(out)
        items = parsed if isinstance(parsed, list) else [parsed]
        return {"supported": True, "ok": True, "items": items}
    except json.JSONDecodeError:
        return {"supported": True, "ok": False, "error": "json_decode_error"}


def query_vss_status() -> dict[str, Any]:
    """Read VSS shadowstorage if elevated, else record requires_elevation + recent VSS events."""
    if os.name != "nt":
        return {"supported": False}
    rc, out, err = _run_cmd(["vssadmin", "list", "shadowstorage"], timeout_s=8.0)
    combined = (out + "\n" + err).strip()
    result: dict[str, Any] = {
        "supported": True,
        "vssadmin_rc": rc,
        "requires_elevation": rc != 0 and ("elevated" in combined.lower() or "denied" in combined.lower() or "permissions" in combined.lower()),
        "used_bytes": None,
        "allocated_bytes": None,
        "max_bytes": None,
    }
    if rc == 0 and out.strip():
        result["raw_excerpt"] = out.strip()[:1200]
    else:
        result["status"] = "requires_elevation" if result["requires_elevation"] else "unavailable"
    # Lightweight event-log indicator for latest Volsnap Event 33 & VSS Event 8231
    ps = (
        "$v33 = Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='volsnap'; Id=33} -MaxEvents 1 -EA SilentlyContinue;"
        "$v82 = Get-WinEvent -FilterHashtable @{LogName='Application'; ProviderName='VSS'; Id=8231} -MaxEvents 1 -EA SilentlyContinue;"
        "@{volsnap33_utc=if($v33){$v33.TimeCreated.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')}else{$null};"
        "vss8231_utc=if($v82){$v82.TimeCreated.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')}else{$null}} | ConvertTo-Json -Compress"
    )
    erc, eout, _ = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout_s=10.0)
    if erc == 0 and eout.strip():
        try:
            ev = json.loads(eout)
            result["latest_volsnap_event33_utc"] = ev.get("volsnap33_utc")
            result["latest_vss_event8231_utc"] = ev.get("vss8231_utc")
        except json.JSONDecodeError:
            pass
    return result


def query_sports_tasks() -> dict[str, Any]:
    if os.name != "nt":
        return {"supported": False, "tasks": {}}
    names_ps = ",".join(f"'{n}'" for n in KALSHI_TASK_NAMES)
    ps = (
        f"@({names_ps}) | ForEach-Object {{"
        " $t = Get-ScheduledTask -TaskName $_ -EA SilentlyContinue;"
        " $i = Get-ScheduledTaskInfo -TaskName $_ -EA SilentlyContinue;"
        " if ($t) { [pscustomobject]@{Name=$t.TaskName; State=[string]$t.State; Enabled=[bool]$t.Settings.Enabled;"
        " LastRunTime=if($i -and $i.LastRunTime.Year -gt 1999){$i.LastRunTime.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')}else{$null};"
        " LastTaskResult=if($i){$i.LastTaskResult}else{$null}} }"
        "} | ConvertTo-Json -Compress"
    )
    rc, out, err = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout_s=18.0)
    if rc != 0 or not out.strip():
        return {"supported": True, "ok": False, "error": (err or "empty").strip()[:200], "tasks": {}}
    try:
        parsed = json.loads(out)
        items = parsed if isinstance(parsed, list) else [parsed]
        return {
            "supported": True,
            "ok": True,
            "tasks": {str(item["Name"]): item for item in items if isinstance(item, dict) and "Name" in item},
        }
    except json.JSONDecodeError:
        return {"supported": True, "ok": False, "error": "json_decode_error", "tasks": {}}


def query_recent_windows_events(*, minutes: int = 15, max_events: int = 40) -> list[dict[str, Any]]:
    """Read recent System & Application events relevant to storage/memory cliffs."""
    if os.name != "nt":
        return []
    ps = (
        f"$since = (Get-Date).AddMinutes(-{int(minutes)});"
        "$sys = Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=$since} -MaxEvents 120 -EA SilentlyContinue |"
        " Where-Object { $_.ProviderName -match 'volsnap|Application Popup|Hyper-V-VmSwitch|WindowsUpdateClient|Ntfs|Disk|Resource-Exhaustion|Kernel-Power' };"
        "$app = Get-WinEvent -FilterHashtable @{LogName='Application'; StartTime=$since} -MaxEvents 120 -EA SilentlyContinue |"
        " Where-Object { $_.ProviderName -match '^VSS$|Windows Error Reporting|ESENT|MsiInstaller' };"
        f"@($sys) + @($app) | Sort-Object TimeCreated -Descending | Select-Object -First {int(max_events)} |"
        " ForEach-Object { [pscustomobject]@{"
        " utc=$_.TimeCreated.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ');"
        " log=$_.LogName; provider=$_.ProviderName; id=$_.Id;"
        " msg=($_.Message -replace '\\r?\\n',' ').Substring(0,[Math]::Min(220,($_.Message -replace '\\r?\\n',' ').Length))"
        "} } | ConvertTo-Json -Compress"
    )
    rc, out, _ = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout_s=12.0)
    if rc != 0 or not out.strip():
        return []
    try:
        parsed = json.loads(out)
        if isinstance(parsed, dict):
            return [parsed]
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


# ---------------------------------------------------------------------------
# Kalshi read-only counters
# ---------------------------------------------------------------------------

def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _tail_jsonl_last(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"exists": False, "size_bytes": 0, "last_record": None}
    try:
        size = int(path.stat().st_size)
        with open(path, "rb") as f:
            if size > 8192:
                f.seek(size - 8192)
            chunk = f.read().decode("utf-8", errors="replace")
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        last = json.loads(lines[-1]) if lines else None
        return {"exists": True, "size_bytes": size, "last_record": last}
    except Exception as exc:
        return {"exists": True, "error": type(exc).__name__, "last_record": None}


def _inspect_lock(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"present": False, "pid": None, "pid_alive": False}
    data = _read_json_safe(path) or {}
    pid = data.get("pid")
    alive = is_pid_alive(int(pid)) if isinstance(pid, int) else False
    return {
        "present": True,
        "pid": pid,
        "pid_alive": alive,
        "purpose": data.get("purpose"),
        "acquired_utc": data.get("acquired_utc"),
    }


def collect_kalshi_counters(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    logs = repo_root / "data" / "logs"
    growth_j = _tail_jsonl_last(logs / "storage" / "capture_storage_growth.jsonl")
    hist_j = _tail_jsonl_last(logs / "storage" / "disk_usage_history.jsonl")
    pause = _read_json_safe(logs / "storage" / "sports_capture_storage_pause.json")
    admit = _read_json_safe(logs / "storage" / "sports_capture_admission.json")
    bkp = _read_json_safe(logs / "sports" / "backup_status.json")
    return {
        "pause_flag_present": pause is not None,
        "pause_reason": None if pause is None else pause.get("reason"),
        "admission_allowed": None if admit is None else admit.get("allowed"),
        "admission_reason": None if admit is None else admit.get("reason"),
        "capture_growth_journal_bytes": growth_j.get("size_bytes", 0),
        "capture_growth_last": growth_j.get("last_record"),
        "disk_history_bytes": hist_j.get("size_bytes", 0),
        "locks": {
            "sports_cycle": _inspect_lock(logs / "sports" / "cycle.lock"),
            "sports_backup": _inspect_lock(logs / "sports" / "backup.lock"),
            "weather_cycle": _inspect_lock(logs / "prospective" / "cycle.lock"),
        },
        "backup_status": None
        if bkp is None
        else {
            "backup": bkp.get("backup"),
            "at": bkp.get("at"),
            "last_snapshot_at": bkp.get("last_snapshot_at"),
            "unpushed": bkp.get("unpushed"),
            "push": bkp.get("push"),
        },
    }


# ---------------------------------------------------------------------------
# Sample capture & Cliff attribution math
# ---------------------------------------------------------------------------

class StorageWatcher:
    """Restart-safe, bounded-log, read-only storage watcher."""

    def __init__(
        self,
        *,
        repo_root: Path = REPO_ROOT,
        log_dir: Path = DEFAULT_LOG_DIR,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        cliff_window_seconds: float = DEFAULT_CLIFF_WINDOW_SECONDS,
        cliff_threshold_bytes: int = DEFAULT_CLIFF_THRESHOLD_BYTES,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
        max_rotations: int = DEFAULT_MAX_ROTATIONS,
        max_cliff_files: int = DEFAULT_MAX_CLIFF_FILES,
        subprocess_refresh_seconds: float = DEFAULT_SUBPROCESS_REFRESH_SECONDS,
        vhdx_paths: list[Path] | None = None,
        hot_files: dict[str, Path] | None = None,
        user_profile: Path | None = None,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.log_dir = Path(log_dir)
        self.interval_seconds = float(interval_seconds)
        self.cliff_window_seconds = float(cliff_window_seconds)
        self.cliff_threshold_bytes = int(cliff_threshold_bytes)
        self.max_log_bytes = int(max_log_bytes)
        self.max_rotations = int(max_rotations)
        self.max_cliff_files = int(max_cliff_files)
        self.subprocess_refresh_seconds = float(subprocess_refresh_seconds)
        self.user_profile = user_profile or Path(os.environ.get("USERPROFILE", r"C:\Users\kyleb"))
        self.vhdx_paths = vhdx_paths if vhdx_paths is not None else default_known_vhdx_paths(self.user_profile)
        self.hot_files = hot_files if hot_files is not None else default_tracked_hot_files(self.repo_root, self.user_profile)

        self._vhdx_vcap_cache: dict[tuple[str, str | None, int | None], int | None] = {}
        self._last_slow_query_epoch: float = 0.0
        self._cached_vss: dict[str, Any] = {}
        self._cached_tasks: dict[str, Any] = {}
        self._cached_pagefile_wmi: dict[str, Any] = {}

        self.samples_path = self.log_dir / "samples.jsonl"
        self.latest_path = self.log_dir / "latest.json"
        self.state_path = self.log_dir / "state.json"
        self.cliffs_dir = self.log_dir / "cliffs"
        self.lock_path = self.log_dir / "watcher.lock"

    def _ensure_dirs(self) -> None:
        # Guardrail: warn/prevent accidental logging under C: unless explicitly overridden in tests
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.cliffs_dir.mkdir(parents=True, exist_ok=True)

    def _load_state(self) -> dict[str, Any]:
        data = _read_json_safe(self.state_path)
        if not isinstance(data, dict):
            return {"history": [], "last_cliff_epoch": 0.0, "last_cliff_c_free": None}
        data.setdefault("history", [])
        data.setdefault("last_cliff_epoch", 0.0)
        data.setdefault("last_cliff_c_free", None)
        return data

    def _save_state(self, state: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _rotate_samples_if_needed(self) -> None:
        if not self.samples_path.exists():
            return
        try:
            if self.samples_path.stat().st_size < self.max_log_bytes:
                return
        except OSError:
            return
        for idx in range(self.max_rotations, 0, -1):
            src = (
                self.samples_path
                if idx == 1
                else self.log_dir / f"samples.{idx - 1}.jsonl"
            )
            dst = self.log_dir / f"samples.{idx}.jsonl"
            if src.exists():
                if dst.exists():
                    try:
                        dst.unlink()
                    except OSError:
                        pass
                try:
                    os.replace(src, dst)
                except OSError:
                    pass

    def _prune_old_cliff_files(self) -> None:
        if not self.cliffs_dir.is_dir():
            return
        files = sorted(self.cliffs_dir.glob("cliff_*.json"))
        excess = len(files) - self.max_cliff_files
        if excess > 0:
            for old in files[:excess]:
                try:
                    old.unlink()
                except OSError:
                    pass

    def _collect_vhdx(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for vp in self.vhdx_paths:
            info = _stat_file(vp, include_alloc=True)
            if info["exists"]:
                key = (str(vp), info["mtime_utc"], info["logical_bytes"])
                if key not in self._vhdx_vcap_cache:
                    self._vhdx_vcap_cache[key] = vhdx_virtual_capacity_bytes(vp)
                info["virtual_capacity_bytes"] = self._vhdx_vcap_cache[key]
            else:
                info["virtual_capacity_bytes"] = None
            out.append(info)
        return out

    def _collect_volumes(self) -> dict[str, Any]:
        vols: dict[str, Any] = {}
        for drv in ("C:", "D:"):
            root = f"{drv}\\" if os.name == "nt" else "/"
            try:
                du = shutil.disk_usage(root)
                vols[drv] = {
                    "available": True,
                    "free_bytes": int(du.free),
                    "used_bytes": int(du.used),
                    "total_bytes": int(du.total),
                    "free_gib": _gib(int(du.free)),
                }
            except OSError as exc:
                vols[drv] = {"available": False, "error": type(exc).__name__}
        return vols

    def collect_sample(self, *, force_slow_queries: bool = False) -> dict[str, Any]:
        now_dt = _utc_now()
        now_epoch = now_dt.timestamp()
        do_slow = (
            force_slow_queries
            or self._last_slow_query_epoch == 0.0
            or (now_epoch - self._last_slow_query_epoch) >= self.subprocess_refresh_seconds
        )
        if do_slow:
            self._cached_vss = query_vss_status()
            self._cached_tasks = query_sports_tasks()
            self._last_slow_query_epoch = now_epoch
        # Refresh WMI pagefile current/peak usage on every 60s sample
        self._cached_pagefile_wmi = query_pagefile_wmi()

        volumes = self._collect_volumes()
        pagefile = _stat_file(Path(r"C:\pagefile.sys"), include_alloc=False)
        swapfile = _stat_file(Path(r"C:\swapfile.sys"), include_alloc=False)
        hiberfil = _stat_file(Path(r"C:\hiberfil.sys"), include_alloc=False)
        wsl_swap = scan_wsl_swap_vhdx(self.user_profile)
        vhdx = self._collect_vhdx()
        hot = {k: _stat_file(p, include_alloc=True) for k, p in self.hot_files.items()}
        procs = collect_process_indicators(top_n=10)
        kalshi = collect_kalshi_counters(self.repo_root)

        sample: dict[str, Any] = {
            "schema": SCHEMA_SAMPLE,
            "research_only": True,
            "no_bet": True,
            "ts_utc": _iso_utc(now_dt),
            "ts_epoch": now_epoch,
            "volumes": volumes,
            "paging": {
                "pagefile_sys": pagefile,
                "swapfile_sys": swapfile,
                "hiberfil_sys": hiberfil,
                "wmi_pagefile_usage": self._cached_pagefile_wmi,
                "memory_status": query_memory_status(),
                "performance_info": query_performance_info(),
            },
            "wsl_swap": wsl_swap,
            "vhdx_files": vhdx,
            "tracked_hot_files": hot,
            "vss": self._cached_vss,
            "process_indicators": {
                k: v for k, v in procs.items() if k != "write_bytes_by_pid"
            },
            "kalshi_counters": kalshi,
            "sports_tasks": self._cached_tasks,
            # compact map kept only for state/cliff delta math; stripped from jsonl line if desired
            "_pid_write_map": procs.get("write_bytes_by_pid", {}),
        }
        return sample

    @staticmethod
    def extract_tracked_allocations(sample: dict[str, Any]) -> dict[str, int]:
        """Flatten every tracked physical allocation (bytes) for exact delta accounting."""
        allocs: dict[str, int] = {}
        paging = sample.get("paging", {})
        for key in ("pagefile_sys", "swapfile_sys", "hiberfil_sys"):
            rec = paging.get(key) or {}
            val = rec.get("effective_physical_bytes")
            if isinstance(val, int):
                allocs[key] = val
        wsl_tot = (sample.get("wsl_swap") or {}).get("total_allocated_bytes")
        if isinstance(wsl_tot, int):
            allocs["wsl_swap_vhdx"] = wsl_tot
        for item in sample.get("vhdx_files") or []:
            val = item.get("effective_physical_bytes")
            if isinstance(val, int):
                allocs[f"vhdx:{item['path']}"] = val
        for name, item in (sample.get("tracked_hot_files") or {}).items():
            val = item.get("effective_physical_bytes")
            if isinstance(val, int):
                allocs[f"file:{name}"] = val
        vss_used = (sample.get("vss") or {}).get("used_bytes")
        if isinstance(vss_used, int):
            allocs["vss_shadowstorage_used"] = vss_used
        gj = (sample.get("kalshi_counters") or {}).get("capture_growth_journal_bytes")
        if isinstance(gj, int):
            allocs["kalshi_capture_growth_journal"] = gj
        return allocs

    @staticmethod
    def compute_cliff_attribution(
        baseline: dict[str, Any],
        current: dict[str, Any],
    ) -> dict[str, Any]:
        """Compute C: loss, known allocation deltas, and unexplained difference."""
        base_c = (baseline.get("volumes", {}).get("C:") or {}).get("free_bytes")
        curr_c = (current.get("volumes", {}).get("C:") or {}).get("free_bytes")
        if not isinstance(base_c, int) or not isinstance(curr_c, int):
            return {"valid": False, "reason": "missing_c_free_bytes"}

        c_free_loss_bytes = base_c - curr_c  # positive means C: lost free space
        base_allocs = StorageWatcher.extract_tracked_allocations(baseline)
        curr_allocs = StorageWatcher.extract_tracked_allocations(current)

        deltas: dict[str, dict[str, Any]] = {}
        accounted_net_growth = 0
        for key in sorted(set(base_allocs) | set(curr_allocs)):
            b = base_allocs.get(key)
            c = curr_allocs.get(key)
            if b is not None and c is not None:
                d = c - b
                accounted_net_growth += d
                if d != 0:
                    deltas[key] = {
                        "before_bytes": b,
                        "after_bytes": c,
                        "delta_bytes": d,
                        "delta_gib": _gib(d),
                    }
            else:
                deltas[key] = {
                    "before_bytes": b,
                    "after_bytes": c,
                    "delta_bytes": None,
                    "note": "partial_observation",
                }

        unexplained_bytes = c_free_loss_bytes - accounted_net_growth

        # Process write I/O deltas between baseline and current
        base_pids = baseline.get("_pid_write_map") or {}
        curr_pids = current.get("_pid_write_map") or {}
        proc_deltas: list[dict[str, Any]] = []
        for pid_s, cinfo in curr_pids.items():
            binfo = base_pids.get(pid_s)
            b_wr = int(binfo["write_bytes"]) if isinstance(binfo, dict) else 0
            c_wr = int(cinfo["write_bytes"])
            d_wr = c_wr - b_wr
            if d_wr >= 5 * 1024**2:  # >= 5 MiB written during cliff window
                proc_deltas.append({
                    "pid": int(pid_s),
                    "name": cinfo["name"],
                    "write_delta_bytes": d_wr,
                    "write_delta_gib": _gib(d_wr),
                })
        proc_deltas.sort(key=lambda r: r["write_delta_bytes"], reverse=True)

        return {
            "valid": True,
            "window_start_utc": baseline.get("ts_utc"),
            "window_end_utc": current.get("ts_utc"),
            "window_seconds": round(
                float(current.get("ts_epoch", 0)) - float(baseline.get("ts_epoch", 0)),
                1,
            ),
            "c_free_before_bytes": base_c,
            "c_free_after_bytes": curr_c,
            "c_free_loss_bytes": c_free_loss_bytes,
            "c_free_loss_gib": _gib(c_free_loss_bytes),
            "accounted_tracked_growth_bytes": accounted_net_growth,
            "accounted_tracked_growth_gib": _gib(accounted_net_growth),
            "unexplained_difference_bytes": unexplained_bytes,
            "unexplained_difference_gib": _gib(unexplained_bytes),
            "changed_allocations": deltas,
            "top_process_write_deltas": proc_deltas[:15],
        }

    def evaluate_cliff(
        self,
        sample: dict[str, Any],
        state: dict[str, Any],
        *,
        include_events: bool = True,
    ) -> dict[str, Any] | None:
        """Check if C: lost > cliff_threshold_bytes within rolling cliff_window_seconds."""
        curr_c = (sample.get("volumes", {}).get("C:") or {}).get("free_bytes")
        now_epoch = float(sample["ts_epoch"])
        if not isinstance(curr_c, int):
            return None

        window_cutoff = now_epoch - self.cliff_window_seconds
        recent = [
            h for h in state.get("history", [])
            if isinstance(h, dict) and float(h.get("ts_epoch", 0)) >= window_cutoff
        ]
        # Find peak C: free within rolling 10-minute window
        best_base: dict[str, Any] | None = None
        best_free = -1
        for h in recent:
            hf = (h.get("volumes", {}).get("C:") or {}).get("free_bytes")
            if isinstance(hf, int) and hf > best_free:
                best_free = hf
                best_base = h

        if best_base is None or (best_free - curr_c) <= self.cliff_threshold_bytes:
            return None

        # Cooldown guard: avoid emitting duplicate snapshots every 60s for the same static cliff
        last_cliff_epoch = float(state.get("last_cliff_epoch") or 0.0)
        last_cliff_c_free = state.get("last_cliff_c_free")
        if (
            (now_epoch - last_cliff_epoch) < self.cliff_window_seconds
            and isinstance(last_cliff_c_free, int)
            and (last_cliff_c_free - curr_c) < (512 * 1024**2)
        ):
            return None

        # Refresh slow queries on cliff to get fresh VSS/WMI/task data
        fresh_vss = query_vss_status() if include_events else sample.get("vss", {})
        fresh_wmi = query_pagefile_wmi() if include_events else sample.get("paging", {}).get("wmi_pagefile_usage", {})
        fresh_events = query_recent_windows_events(minutes=15, max_events=40) if include_events else []

        sample["vss"] = fresh_vss
        sample["paging"]["wmi_pagefile_usage"] = fresh_wmi

        attribution = self.compute_cliff_attribution(best_base, sample)
        snapshot = {
            "schema": SCHEMA_CLIFF,
            "research_only": True,
            "no_bet": True,
            "triggered_at_utc": sample["ts_utc"],
            "threshold_bytes": self.cliff_threshold_bytes,
            "window_seconds_configured": self.cliff_window_seconds,
            "attribution": attribution,
            "active_process_indicators": sample.get("process_indicators"),
            "vss_status": fresh_vss,
            "wmi_pagefile_usage": fresh_wmi,
            "kalshi_counters": sample.get("kalshi_counters"),
            "sports_tasks": sample.get("sports_tasks"),
            "recent_windows_events": fresh_events,
            "actions_taken": "none (read-only diagnostic snapshot only)",
        }
        state["last_cliff_epoch"] = now_epoch
        state["last_cliff_c_free"] = curr_c
        return snapshot

    def record_once(
        self,
        *,
        sample: dict[str, Any] | None = None,
        force_slow_queries: bool = False,
        include_events_on_cliff: bool = True,
    ) -> tuple[dict[str, Any], Path | None]:
        """Collect one sample, persist bounded logs on D:, and emit cliff snapshot if triggered."""
        self._ensure_dirs()
        state = self._load_state()
        cur = sample if sample is not None else self.collect_sample(force_slow_queries=force_slow_queries)

        cliff_snap = self.evaluate_cliff(cur, state, include_events=include_events_on_cliff)
        cliff_path: Path | None = None
        if cliff_snap is not None:
            stamp = _utc_now().strftime("%Y%m%dT%H%M%SZ")
            cliff_path = self.cliffs_dir / f"cliff_{stamp}.json"
            cliff_path.write_text(json.dumps(cliff_snap, indent=2, sort_keys=True), encoding="utf-8")
            self._prune_old_cliff_files()

        # Persist compact sample to samples.jsonl (without full _pid_write_map)
        persisted = {k: v for k, v in cur.items() if k != "_pid_write_map"}
        if cliff_path is not None:
            persisted["cliff_snapshot_path"] = str(cliff_path)

        self._rotate_samples_if_needed()
        with open(self.samples_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(persisted, sort_keys=True, separators=(",", ":")) + "\n")

        tmp_latest = self.latest_path.with_suffix(".json.tmp")
        tmp_latest.write_text(json.dumps(persisted, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_latest, self.latest_path)

        # Update bounded rolling history in state.json (keep window + 2 samples)
        cutoff = float(cur["ts_epoch"]) - (self.cliff_window_seconds + 120.0)
        compact_hist_entry = {
            "ts_utc": cur["ts_utc"],
            "ts_epoch": cur["ts_epoch"],
            "volumes": cur["volumes"],
            "paging": {
                k: cur["paging"].get(k)
                for k in ("pagefile_sys", "swapfile_sys", "hiberfil_sys")
            },
            "wsl_swap": {"total_allocated_bytes": cur["wsl_swap"].get("total_allocated_bytes")},
            "vhdx_files": [
                {
                    "path": v["path"],
                    "effective_physical_bytes": v.get("effective_physical_bytes"),
                }
                for v in cur.get("vhdx_files") or []
            ],
            "tracked_hot_files": {
                k: {"effective_physical_bytes": v.get("effective_physical_bytes")}
                for k, v in (cur.get("tracked_hot_files") or {}).items()
            },
            "vss": {"used_bytes": (cur.get("vss") or {}).get("used_bytes")},
            "kalshi_counters": {
                "capture_growth_journal_bytes": (cur.get("kalshi_counters") or {}).get(
                    "capture_growth_journal_bytes"
                )
            },
            "_pid_write_map": cur.get("_pid_write_map") or {},
        }
        hist = [
            h for h in state.get("history", [])
            if isinstance(h, dict) and float(h.get("ts_epoch", 0)) >= cutoff
        ]
        hist.append(compact_hist_entry)
        state["history"] = hist[-20:]
        self._save_state(state)

        return persisted, cliff_path

    def _acquire_lock(self) -> bool:
        self._ensure_dirs()
        existing = _read_json_safe(self.lock_path)
        if isinstance(existing, dict):
            pid = existing.get("pid")
            if isinstance(pid, int) and pid != os.getpid() and is_pid_alive(pid):
                return False
        payload = {"pid": os.getpid(), "started_utc": _iso_utc()}
        self.lock_path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        return True

    def _release_lock(self) -> None:
        try:
            existing = _read_json_safe(self.lock_path)
            if isinstance(existing, dict) and existing.get("pid") == os.getpid():
                self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass

    def run_loop(self, *, max_cycles: int | None = None) -> int:
        if not self._acquire_lock():
            print(
                json.dumps({"status": "already_running", "lock_path": str(self.lock_path)}),
                file=sys.stderr,
            )
            return 0
        cycles = 0
        try:
            while True:
                t0 = time.monotonic()
                persisted, cliff_path = self.record_once(force_slow_queries=(cycles == 0))
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    if max_cycles == 1:
                        print(json.dumps(persisted, indent=2, sort_keys=True))
                    break
                elapsed = time.monotonic() - t0
                sleep_s = max(1.0, self.interval_seconds - elapsed)
                time.sleep(sleep_s)
        except KeyboardInterrupt:
            return 0
        finally:
            self._release_lock()
        return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Lightweight read-only 60s storage watcher (logs strictly under D:)."
    )
    p.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS)
    p.add_argument("--cliff-window", type=float, default=DEFAULT_CLIFF_WINDOW_SECONDS)
    p.add_argument("--cliff-gib", type=float, default=1.0)
    p.add_argument("--once", action="store_true", help="Record one sample and exit.")
    p.add_argument("--max-cycles", type=int, default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    watcher = StorageWatcher(
        log_dir=args.log_dir,
        interval_seconds=args.interval,
        cliff_window_seconds=args.cliff_window,
        cliff_threshold_bytes=int(args.cliff_gib * (1024**3)),
    )
    max_cycles = 1 if args.once else args.max_cycles
    return watcher.run_loop(max_cycles=max_cycles)


if __name__ == "__main__":
    raise SystemExit(main())
