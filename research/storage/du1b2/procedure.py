"""Designed (not executed) first-retirement procedure.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from typing import Any


def design_first_retirement_procedure(*, seed_manifest_meta: dict[str, Any]) -> dict[str, Any]:
    mid = seed_manifest_meta.get("batch_id")
    checksum = seed_manifest_meta.get("manifest_file_sha256") or seed_manifest_meta.get(
        "immutable_manifest_sha256"
    )
    return {
        "schema": "kel_du1b2_first_retirement_procedure_v1",
        "research_only": True,
        "no_bet": True,
        "status": "DESIGN_ONLY_NOT_EXECUTED",
        "target_batch_id": mid,
        "required_manifest_checksum": checksum,
        "steps": [
            {
                "n": 1,
                "action": "Operator issues explicit authorization token bound to exact manifest checksum",
                "detail": (
                    f"Example future gate: authorize RETIRE_BODIES + confirm DELETE + "
                    f"manifest_sha256={checksum} for batch {mid}"
                ),
            },
            {
                "n": 2,
                "action": "Revalidate D: volume identity (serial must match expected)",
            },
            {
                "n": 3,
                "action": "Revalidate independent backup attestation if policy requires it",
                "detail": "Off-volume package verify; same-volume D: staging is insufficient",
            },
            {
                "n": 4,
                "action": "Confirm collectors idle; sports pause flag present; no capture locks",
            },
            {
                "n": 5,
                "action": "Reload allowlist from sealed manifest only (no globs / recursive deletes)",
            },
            {
                "n": 6,
                "action": "For each path: confirm inode/path, re-hash source, re-verify CAS digest",
            },
            {
                "n": 7,
                "action": "Delete only allowlisted .body files; preserve .meta.json and CAS blobs",
            },
            {
                "n": 8,
                "action": "Append durable retirement ledger row per file (path, digests, timestamps)",
            },
            {
                "n": 9,
                "action": "Post-retirement: Fetcher.cached / read_evidence_payload reconstruction tests",
            },
            {
                "n": 10,
                "action": "Measure C: free space before/after; stop on any verification failure",
            },
        ],
        "stop_conditions": [
            "manifest checksum mismatch",
            "volume serial mismatch",
            "backup attestation missing when required",
            "collector lock held",
            "path not in allowlist",
            "source/CAS digest mismatch on recheck",
            "disk or I/O error",
        ],
        "interrupted_operation_recovery": (
            "Ledger is authoritative for completed unlinks; resume skips ledgered paths; "
            "never delete paths absent from sealed manifest"
        ),
        "executed": False,
    }
