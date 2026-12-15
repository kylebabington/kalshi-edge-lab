"""Project-scoped temporary directories for bulk processing.

Temporary files inherit the storage requirements of the operation they serve.
Bulk sibling staging must land on an approved destination volume — do not treat
every mkstemp as small-operational.

Does not mutate global Windows user/system TEMP permanently.
Does not rely on env mutation alone as proof of isolation — callers should
pass explicit dir= and tests should verify actual locations.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from research.sports.core import REPO_ROOT

from .config import StorageConfig, load_config
from .intent import StorageIntent
from .resolve import StorageResolveError, resolve_write
from .roots import StorageRoots, load_isolation_roots
from .volume import VolumeProbes, path_under_root


class TempStorageError(RuntimeError):
    def __init__(self, reason: str, **details):
        super().__init__(reason)
        self.reason = reason
        self.details = details


@dataclass(frozen=True)
class TempClass:
    """Classification for temporary / staging files."""

    name: str
    bulk: bool
    # Soft documentation bound for non-bulk exceptions (bytes); None = use config.
    max_bytes: int | None = None


TEMP_SMALL_STATUS = TempClass("small_status_or_lock", bulk=False, max_bytes=16 * 1024 * 1024)
TEMP_CAS_STAGING = TempClass("cas_payload_staging", bulk=True)
TEMP_ARCHIVE_CONSTRUCTION = TempClass("archive_construction", bulk=True)
TEMP_BULK_ATOMIC_PUBLICATION = TempClass("bulk_atomic_publication", bulk=True)
TEMP_SQLITE = TempClass("sqlite_processing", bulk=True)
TEMP_RESEARCH_OUTPUT = TempClass("research_output", bulk=True)
TEMP_ANALYTICAL = TempClass("analytical_conversion", bulk=True)
TEMP_DUCKDB_SPILL = TempClass("duckdb_spill", bulk=True)
TEMP_TEST_ARTIFACT = TempClass("test_artifact", bulk=False, max_bytes=64 * 1024 * 1024)


def require_scratch_root(
    *,
    roots: StorageRoots | None = None,
    cfg: StorageConfig | None = None,
    allow_test_override: bool = False,
    estimated_bytes: int = 0,
    probes: VolumeProbes | None = None,
) -> Path:
    """Resolve and validate the project scratch/temp root. Refuse Windows TEMP fallback."""
    result = resolve_write(
        StorageIntent.TEMPORARY_PROCESSING,
        "",
        roots=roots,
        cfg=cfg,
        estimated_bytes=estimated_bytes,
        allow_test_override=allow_test_override,
        probes=probes,
    )
    path = Path(result.path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def staging_dir_for_destination(
    destination: Path,
    *,
    temp_class: TempClass,
    cfg: StorageConfig | None = None,
) -> Path:
    """Sibling staging directory on the *destination* volume for bulk atomic writes.

    For bulk classes, staging must share the destination's parent tree (same volume).
    Small status/lock temps may use destination.parent but remain size-bounded.
    """
    cfg = cfg or load_config()
    dest = Path(destination)
    parent = dest if dest.is_dir() else dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    if temp_class.bulk:
        # Explicit sibling dir under destination parent — inherits destination volume.
        staging = parent / ".kel_staging"
        staging.mkdir(parents=True, exist_ok=True)
        return staging
    limit = temp_class.max_bytes
    if limit is None:
        limit = cfg.small_operational_max_bytes
    # Non-bulk: still prefer destination parent (not Windows TEMP).
    return parent


@contextmanager
def temporary_directory(
    *,
    prefix: str = "kel-",
    temp_class: TempClass = TEMP_RESEARCH_OUTPUT,
    roots: StorageRoots | None = None,
    cfg: StorageConfig | None = None,
    allow_test_override: bool = False,
    estimated_bytes: int = 0,
    probes: VolumeProbes | None = None,
) -> Iterator[Path]:
    """Create a TemporaryDirectory under the approved scratch root (never default TEMP)."""
    if temp_class.bulk or temp_class is TEMP_TEST_ARTIFACT:
        scratch = require_scratch_root(
            roots=roots,
            cfg=cfg,
            allow_test_override=allow_test_override or (temp_class is TEMP_TEST_ARTIFACT),
            estimated_bytes=estimated_bytes,
            probes=probes,
        )
    else:
        # Small bounded ops: still avoid Windows TEMP; use ops_state_root.
        roots = roots or load_isolation_roots()
        scratch = roots.ops_state_root or (roots.repo_root / "data" / "logs" / "storage")
        scratch.mkdir(parents=True, exist_ok=True)
        limit = temp_class.max_bytes or (cfg or load_config()).small_operational_max_bytes
        if estimated_bytes > limit:
            raise TempStorageError(
                "small_temp_exceeds_limit",
                estimated_bytes=estimated_bytes,
                limit=limit,
            )

    with tempfile.TemporaryDirectory(prefix=prefix, dir=str(scratch)) as tmp:
        path = Path(tmp)
        # Verify actual location is under scratch (not cached Windows TEMP).
        if not path_under_root(path, scratch):
            raise TempStorageError(
                "temp_dir_escaped_scratch",
                path=str(path),
                scratch=str(scratch),
            )
        yield path


def mkstemp_in_scratch(
    *,
    prefix: str = "kel-",
    suffix: str = "",
    temp_class: TempClass = TEMP_SQLITE,
    roots: StorageRoots | None = None,
    cfg: StorageConfig | None = None,
    allow_test_override: bool = False,
    estimated_bytes: int = 0,
    probes: VolumeProbes | None = None,
) -> tuple[int, Path]:
    scratch = require_scratch_root(
        roots=roots,
        cfg=cfg,
        allow_test_override=allow_test_override,
        estimated_bytes=estimated_bytes,
        probes=probes,
    )
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=str(scratch))
    path = Path(name)
    if not path_under_root(path, scratch):
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise TempStorageError("mkstemp_escaped_scratch", path=str(path), scratch=str(scratch))
    return fd, path


def mkstemp_beside_destination(
    destination: Path,
    *,
    prefix: str | None = None,
    suffix: str = ".tmp",
    temp_class: TempClass = TEMP_BULK_ATOMIC_PUBLICATION,
) -> tuple[int, Path]:
    """Atomic-publication staging beside destination (same volume). Bulk-aware."""
    staging = staging_dir_for_destination(destination, temp_class=temp_class)
    pref = prefix if prefix is not None else f".{Path(destination).name}."
    fd, name = tempfile.mkstemp(prefix=pref, suffix=suffix, dir=str(staging))
    return fd, Path(name)


@contextmanager
def scoped_temp_env(
    scratch: Path | None = None,
    *,
    roots: StorageRoots | None = None,
    cfg: StorageConfig | None = None,
    allow_test_override: bool = False,
) -> Iterator[Path]:
    """Process-local TEMP/TMP for subprocesses. Restores prior values on exit.

    Also resets tempfile's cached tempdir so Python helpers honor the scope.
    Not thread-safe across concurrent scopes in one process.
    """
    if scratch is None:
        scratch = require_scratch_root(
            roots=roots, cfg=cfg, allow_test_override=allow_test_override
        )
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    keys = ("TEMP", "TMP", "TMPDIR")
    prior = {k: os.environ.get(k) for k in keys}
    prior_tempdir = tempfile.tempdir
    try:
        for k in keys:
            os.environ[k] = str(scratch)
        tempfile.tempdir = str(scratch)
        yield scratch
    finally:
        for k, v in prior.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        tempfile.tempdir = prior_tempdir


def assert_path_not_windows_temp(
    path: Path,
    *,
    approved_scratch: Path | None = None,
) -> None:
    """Raise if path resolves under Windows TEMP unless under approved scratch."""
    win_temp = Path(os.environ.get("LOCALAPPDATA", "")) / "Temp"
    default = Path(tempfile.gettempdir())
    resolved = Path(path).resolve()
    allowed: list[Path] = []
    if approved_scratch is not None:
        allowed.append(Path(approved_scratch))
    else:
        roots = load_isolation_roots()
        scratch = roots.temp_root or roots.scratch_root
        if scratch is not None:
            allowed.append(scratch)
    if any(path_under_root(resolved, a) for a in allowed):
        return
    for candidate in (win_temp, default):
        try:
            if candidate.exists() and path_under_root(resolved, candidate.resolve()):
                raise TempStorageError(
                    "path_under_windows_temp",
                    path=str(resolved),
                    windows_temp=str(candidate),
                )
        except OSError:
            continue


# Documented bounded exceptions (not unrestricted bypasses).
BOUNDED_TEMP_EXCEPTIONS = (
    {
        "id": "small_ops_status_json",
        "class": TEMP_SMALL_STATUS.name,
        "max_bytes": 16 * 1024 * 1024,
        "examples": ["admission status", "pause flag", "disk_health.json", "cycle locks"],
    },
    {
        "id": "pytest_unit_tmp_path",
        "class": TEMP_TEST_ARTIFACT.name,
        "max_bytes": 64 * 1024 * 1024,
        "examples": ["pytest tmp_path for unit tests"],
        "note": "Bulk integration tests must use project scratch / test_artifact_root",
    },
    {
        "id": "frozen_cas_write_sibling_staging",
        "class": TEMP_CAS_STAGING.name,
        "note": (
            "research/storage/write.py and cas.py are protocol-pinned; sibling mkstemp "
            "stays on destination parent. Safe only when destination is already on an "
            "approved volume (e.g. evidence_blobs_v1 junction → D:). C: destinations "
            "remain a residual risk for frozen writers."
        ),
    },
)
