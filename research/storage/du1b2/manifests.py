"""Retirement-ready manifests (non-executable).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


STATUS_TECH = "TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION"
STATUS_FAILED = "VERIFICATION_FAILED_OR_INCOMPLETE"


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_batch_manifest(
    out_dir: Path,
    *,
    batch_id: str,
    sources: list[dict[str, Any]],
    batch_kind: str,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    verified = [s for s in sources if s.get("technically_verified")]
    failed = [s for s in sources if not s.get("technically_verified")]
    rows = []
    for s in verified:
        rows.append(
            {
                **s,
                "status": STATUS_TECH,
                "eligible_under_current_policy": False,
                "remaining_blockers": [
                    "authorized_to_delete_bodies_now=false",
                    "independent_backup_required",
                ],
                "required_authorization": [
                    "exact manifest checksum operator approval",
                    "independent backup attestation OR approved policy revision",
                ],
            }
        )

    body_lines = [json.dumps(r, sort_keys=True) for r in rows]
    payload = "\n".join(body_lines) + ("\n" if body_lines else "")
    manifest_sha = _sha_text(payload)
    created = _iso()
    header = {
        "schema": "kel_du1b2_retirement_manifest_v1",
        "research_only": True,
        "no_bet": True,
        "batch_id": batch_id,
        "batch_kind": batch_kind,
        "created_at": created,
        "immutable_manifest_sha256": manifest_sha,
        "file_count": len(rows),
        "failed_or_incomplete_count": len(failed),
        "total_potential_allocated_recovery_bytes": sum(
            int(r.get("source_allocated_bytes") or 0) for r in rows
        ),
        "verification_coverage": "per-source technical verification via unique-digest CAS reconstruction",
        "independent_backup_required": True,
        "proposed_verification_recheck_before_retirement": [
            "re-hash allowlisted source paths",
            "re-read CAS and confirm digest",
            "re-validate D: volume serial",
            "confirm collectors idle / pause present",
            "confirm backup attestation if required",
        ],
        "retirement_eligibility_status": STATUS_TECH if rows else STATUS_FAILED,
        "eligible_under_current_policy": False,
        "deletion_authorized": False,
        "executable_deletion": False,
    }
    manifest_path = out_dir / f"{batch_id}.manifest.jsonl"
    meta_path = out_dir / f"{batch_id}.meta.json"
    # Write JSONL body then meta referencing checksum of body
    manifest_path.write_text(payload, encoding="utf-8")
    # Include file checksum of written bytes
    file_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    header["manifest_jsonl_path"] = str(manifest_path)
    header["manifest_file_sha256"] = file_sha
    header["failed_sample"] = failed[:10]
    meta_path.write_text(json.dumps(header, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return header


def write_priority_manifests(
    out_dir: Path,
    eligibility: dict[str, Any],
    *,
    seed_paths: set[str],
) -> dict[str, Any]:
    sources = eligibility.get("sources") or []
    seed_sources = [s for s in sources if s["source_path"] in seed_paths]
    rest = [s for s in sources if s["source_path"] not in seed_paths]

    seed_meta = write_batch_manifest(
        out_dir,
        batch_id="du1b2_seed_initial",
        sources=seed_sources,
        batch_kind="initial_controlled_demonstration_candidate",
    )
    # Split rest into ~chunks by run for additional target batches — one combined target manifest
    target_meta = write_batch_manifest(
        out_dir,
        batch_id="du1b2_priority_target_20gib",
        sources=sources,  # full priority cohort including seed
        batch_kind="priority_cohort_toward_100gib_free",
    )
    return {
        "seed": seed_meta,
        "priority_target": target_meta,
        "status_legend": {
            STATUS_TECH: (
                "Technical reconstruction and identity verification passed; "
                "NOT eligible under current policy until backup + operator auth"
            ),
            "eligible_under_current_policy": False,
        },
    }
