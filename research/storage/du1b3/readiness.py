"""Seed and priority cohort readiness after independent backup verification.

Does not authorize or execute retirement.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT
from research.storage.admission import PAUSE_FLAG_REL
from research.storage.config import load_config
from research.storage.du1b3 import (
    EXPECTED_PRIORITY_MANIFEST_SHA256,
    EXPECTED_SEED_MANIFEST_SHA256,
)
from research.storage.du1b3.package import sha_file
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.health import collector_lock_snapshot
from research.storage.volume import volume_identity

READY = "READY_FOR_SEPARATE_OPERATOR_RETIREMENT_AUTHORIZATION"
NOT_READY = "NOT_READY_FOR_RETIREMENT_AUTHORIZATION"


def assess_seed_readiness(
    *,
    package_root: Path,
    artifact_root: Path,
    verify_report: dict[str, Any],
    physical_status: str,
) -> dict[str, Any]:
    seed_src = artifact_root / "manifests" / "du1b2_seed_initial.manifest.jsonl"
    seed_pkg = package_root / "cohort_manifests" / "du1b2_seed_initial.manifest.jsonl"
    seed_meta = json.loads(
        (artifact_root / "manifests" / "du1b2_seed_initial.meta.json").read_text(encoding="utf-8")
    )
    blockers: list[str] = []
    checks: dict[str, Any] = {}

    src_sha = sha_file(seed_src)
    pkg_sha = sha_file(seed_pkg) if seed_pkg.is_file() else None
    checks["manifest_checksum_matches_expected"] = src_sha == EXPECTED_SEED_MANIFEST_SHA256
    checks["package_seed_manifest_matches"] = pkg_sha == EXPECTED_SEED_MANIFEST_SHA256
    if not checks["manifest_checksum_matches_expected"]:
        blockers.append("seed_manifest_checksum_mismatch")
    if not checks["package_seed_manifest_matches"]:
        blockers.append("package_seed_manifest_missing_or_mismatch")

    file_count = int(seed_meta.get("file_count") or 0)
    alloc = int(seed_meta.get("total_potential_allocated_recovery_bytes") or 0)
    checks["expected_source_count"] = file_count == 1234
    checks["expected_allocated_bytes"] = alloc == 537_540_715
    if not checks["expected_source_count"]:
        blockers.append(f"seed_count={file_count}")
    if not checks["expected_allocated_bytes"]:
        blockers.append(f"seed_alloc={alloc}")

    checks["independent_verify_ok"] = bool(verify_report.get("ok"))
    if not checks["independent_verify_ok"]:
        blockers.append("independent_backup_verify_failed")

    checks["physical_independence_verified"] = physical_status == "VERIFIED"
    if not checks["physical_independence_verified"]:
        blockers.append(f"physical_status={physical_status}")

    cfg = load_config()
    checks["retirement_authorization_false"] = True  # never flipped by this milestone
    checks["deletion_authorized_false"] = seed_meta.get("deletion_authorized") is False
    checks["bulk_writes_authorized_false"] = cfg.bulk_writes_authorized is False
    checks["production_bulk_writes_enabled_false"] = cfg.production_bulk_writes_enabled is False

    try:
        require_bulk_execution_authorized(cfg=cfg, purpose="du1b3_seed_readiness")
        checks["collector_guard_blocks"] = False
        blockers.append("collector_unexpectedly_authorized")
    except BulkExecutionBlocked:
        checks["collector_guard_blocks"] = True

    locks = collector_lock_snapshot(REPO_ROOT)
    checks["collector_locks"] = locks
    if locks.get("any_busy"):
        blockers.append("collector_lock_held")

    pause = REPO_ROOT / PAUSE_FLAG_REL
    checks["pause_flag_present"] = pause.is_file()
    if not checks["pause_flag_present"]:
        blockers.append("sports_capture_storage_pause_missing")

    d_ident = volume_identity(Path("D:/"))
    checks["d_volume_serial"] = d_ident.get("volume_serial")

    # Policy still requires separate operator authorization against exact sealed checksum.
    policy_requirements = [
        "separate_operator_authorization_against_exact_seed_manifest_sha256",
        "authorized_to_delete_bodies_now remains false until that approval",
        "no automatic retirement from backup success alone",
    ]

    status = READY if not blockers else NOT_READY
    return {
        "schema": "kel_du1b3_seed_readiness_v1",
        "status": status,
        "batch_id": "du1b2_seed_initial",
        "manifest_sha256": src_sha,
        "file_count": file_count,
        "allocated_bytes": alloc,
        "checks": checks,
        "blockers": blockers,
        "policy_requirements_remaining": policy_requirements,
        "retirement_authorization": False,
        "executable_deletion": False,
        "note": (
            "Technical + independent-backup gates for the seed batch. "
            "Operator must separately authorize retirement against this exact checksum."
        ),
    }


def assess_priority_cohort_readiness(
    *,
    package_root: Path,
    artifact_root: Path,
    verify_report: dict[str, Any],
    physical_status: str,
    backup_allocated_bytes: int,
) -> dict[str, Any]:
    meta = json.loads(
        (artifact_root / "manifests" / "du1b2_priority_target_20gib.meta.json").read_text(
            encoding="utf-8"
        )
    )
    priority_sha = sha_file(
        artifact_root / "manifests" / "du1b2_priority_target_20gib.manifest.jsonl"
    )
    blockers: list[str] = []
    if priority_sha != EXPECTED_PRIORITY_MANIFEST_SHA256:
        blockers.append("priority_manifest_checksum_mismatch")
    if not verify_report.get("ok"):
        blockers.append("independent_verify_failed")
    if physical_status != "VERIFIED":
        blockers.append("physical_independence_not_verified")
    if int(verify_report.get("unique_digests_reconstructed_ok") or 0) != 65889:
        blockers.append("incomplete_digest_coverage")
    if int(verify_report.get("source_mapping_rows") or 0) != 112389:
        blockers.append("incomplete_source_mapping")

    # Broader cohort must wait for successful seed retirement demonstration.
    policy_blockers = [
        "seed_retirement_demonstration_must_be_separately_approved_and_verified_first",
        "no_automatic_authorization_of_remaining_cohort",
        "authorized_to_delete_bodies_now=false",
    ]

    source_alloc = int(meta.get("total_potential_allocated_recovery_bytes") or 0)
    return {
        "schema": "kel_du1b3_priority_cohort_readiness_v1",
        "status": "TECHNICALLY_BACKED_UP_PENDING_SEED_RETIREMENT_AND_AUTHORIZATION"
        if not blockers
        else "BACKUP_OR_VERIFY_INCOMPLETE",
        "batch_id": "du1b2_priority_target_20gib",
        "manifest_sha256": priority_sha,
        "total_verified_source_count": meta.get("file_count"),
        "total_source_allocated_bytes": source_alloc,
        "total_unique_required_digests": 65889,
        "total_independently_backed_up_digests": verify_report.get(
            "unique_digests_reconstructed_ok"
        ),
        "logical_backup_verification_coverage": verify_report.get(
            "unique_digests_reconstructed_ok"
        ),
        "missing_or_corrupt_backup_evidence": verify_report.get("missing_digests", 0)
        + verify_report.get("unique_digests_failed", 0),
        "required_metadata_coverage": verify_report.get("metadata_ok"),
        "technical_blockers": blockers,
        "policy_blockers": policy_blockers,
        "expected_net_c_storage_recovery_bytes": source_alloc - int(backup_allocated_bytes),
        "retirement_authorization": False,
        "executable_deletion": False,
    }
