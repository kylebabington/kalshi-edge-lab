"""Source-body retirement (disabled for real evidence until explicit authorization).

Real historical ``.body`` files are refused unless every preflight passes,
including a freshly re-verified independent backup on a different failure
domain and a separate authorization token. P6 tests use synthetic fixtures
only. A status-file Boolean is never treated as proof.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from research.sports.core import REPO_ROOT

from .cas import archive_blobs_dir, read_blob, sha256_bytes
from .migrate_evidence import CAPTURE_REL
from .portable_backup import BackupError, same_failure_domain, verify_packages
from .write import atomic_write_text

AUTHORIZE_TOKEN = "RETIRE_BODIES"
DELETE_TOKEN = "DELETE"
JOURNAL_REL = "data/logs/storage/retirement_journal.jsonl"


class RetirementRefused(RuntimeError):
    pass


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _journal(repo_root: Path, row: dict) -> None:
    path = repo_root / JOURNAL_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def preflight_backup(
    backup_dest: Path,
    archive_dir: Path,
    *,
    domain_check: Callable[[Path, Path], bool] | None = None,
) -> dict[str, Any]:
    """Re-read packages. Same-disk staging fails. Status booleans are ignored."""
    report = verify_packages(backup_dest)
    if not report["ok"]:
        raise RetirementRefused("backup packages failed live checksum: " + "; ".join(report["problems"]))
    check = domain_check or same_failure_domain
    if check(backup_dest, archive_dir):
        raise RetirementRefused(
            "backup is on the same failure domain as the archive; not independent"
        )
    manifest = report["manifest"]
    if not manifest.get("inventory_sha256") or not manifest.get("inventory_rows"):
        raise RetirementRefused("backup manifest missing inventory identity")
    return {
        "packages_ok": True,
        "packages": report["packages"],
        "inventory_sha256": manifest.get("inventory_sha256"),
        "inventory_rows": manifest.get("inventory_rows"),
        "checked_at": _iso_now(),
    }


def retire_allowlist(
    *,
    allowlist: list[Path],
    repo_root: Path = REPO_ROOT,
    archive_dir: Path,
    backup_dest: Path,
    confirm: str | None,
    authorize: str | None,
    domain_check: Callable[[Path, Path], bool] | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Verify then optionally unlink exact allowlisted ``.body`` paths.

    ``execute`` still requires confirm and authorize tokens. Default is a
    dry report. Real production trees are not a special case: the same gates
    apply, and callers must not pass execute without user authorization.
    """
    if confirm != DELETE_TOKEN:
        raise RetirementRefused("confirmation token required")
    if authorize != AUTHORIZE_TOKEN:
        raise RetirementRefused("separate retirement authorization token required")
    proof = preflight_backup(backup_dest, archive_dir, domain_check=domain_check)
    blobs = archive_blobs_dir(archive_dir)
    retired = []
    for raw in allowlist:
        path = Path(raw).resolve()
        if path.suffix != "" and not path.name.endswith(".body"):
            raise RetirementRefused(f"allowlist entry is not a .body file: {path}")
        if not path.name.endswith(".body"):
            raise RetirementRefused(f"allowlist entry is not a .body file: {path}")
        try:
            path.relative_to((repo_root / CAPTURE_REL).resolve())
        except ValueError as exc:
            raise RetirementRefused(f"path outside capture evidence root: {path}") from exc
        if not path.is_file():
            raise RetirementRefused(f"missing allowlist body: {path}")
        body = path.read_bytes()
        digest = sha256_bytes(body)
        try:
            got = read_blob(digest, absolute_blob_root=blobs)
        except Exception as exc:
            raise RetirementRefused(f"archive blob missing for {path}: {exc}") from exc
        if got != body or sha256_bytes(got) != digest:
            raise RetirementRefused(f"hash mismatch; stopping before any further deletes: {path}")
        row = {
            "ts": _iso_now(),
            "path": str(path),
            "sha256": digest,
            "bytes": len(body),
            "executed": bool(execute),
            "backup_inventory_sha256": proof["inventory_sha256"],
        }
        if execute:
            path.unlink()
            row["unlinked"] = True
        _journal(repo_root, row)
        retired.append(row)
        if execute and path.exists():
            raise RetirementRefused(f"unlink failed: {path}")
    out = {
        "schema": "kel_retire_bodies_v1",
        "research_only": True,
        "executed": bool(execute),
        "files": len(retired),
        "bytes": sum(r["bytes"] for r in retired),
        "proof": proof,
        "retired": retired,
    }
    return out
