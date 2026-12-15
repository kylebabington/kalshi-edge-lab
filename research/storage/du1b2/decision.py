"""Operator decision matrix for retirement policy alternatives.

RESEARCH_ONLY / NO_BET. Does not change policy.
"""

from __future__ import annotations

from typing import Any


def build_decision_matrix(
    *,
    verified_c_allocated: int,
    unique_cas_allocated: int,
    need_bytes_for_100gib: int | None,
) -> dict[str, Any]:
    return {
        "schema": "kel_du1b2_operator_decision_matrix_v1",
        "research_only": True,
        "no_bet": True,
        "note": "Informational only. No option is auto-selected or executed.",
        "options": [
            {
                "id": "A_keep_c_copies",
                "title": "Keep existing C: copies",
                "potential_c_recovery_bytes": 0,
                "potential_combined_physical_recovery_bytes": 0,
                "additional_storage_requirement_bytes": 0,
                "information_preservation": "full (C: + D:)",
                "research_replay_preservation": "full",
                "independent_failure_domains": 2,
                "recovery_procedure": "n/a — retain",
                "residual_data_loss_risk": "low for dual-copy cohort; C: pressure remains",
                "policy_changes_required": None,
                "currently_authorized": True,
            },
            {
                "id": "B_independent_backup_then_retire",
                "title": "Verified independent backup of unique compressed evidence, then retire C:",
                "potential_c_recovery_bytes": verified_c_allocated,
                "potential_combined_physical_recovery_bytes": (
                    verified_c_allocated - unique_cas_allocated
                ),
                "additional_storage_requirement_bytes": unique_cas_allocated,
                "additional_note": (
                    "Backup size ≈ unique compressed CAS footprint if packaging "
                    "archive blobs + manifests; use portable_backup on a *different* volume"
                ),
                "information_preservation": "full if backup verified",
                "research_replay_preservation": "full via CAS + meta (Fetcher fallback)",
                "independent_failure_domains": 2,
                "recovery_procedure": (
                    "research.storage.portable_backup restore/verify on off-volume package; "
                    "CAS read_blob / Fetcher.cached"
                ),
                "residual_data_loss_risk": (
                    "moderate during transition; low after verified off-volume backup"
                ),
                "policy_changes_required": (
                    "None if independent backup satisfies existing gate; then separate "
                    "retirement authorization for exact manifest"
                ),
                "currently_authorized": False,
                "blocks": ["independent backup not yet created", "retirement token false"],
                "meets_100gib_need": (
                    None
                    if need_bytes_for_100gib is None
                    else verified_c_allocated >= need_bytes_for_100gib
                ),
            },
            {
                "id": "C_accept_single_volume_risk",
                "title": "Accept single-volume (D:) risk for narrowly verified duplicates",
                "potential_c_recovery_bytes": verified_c_allocated,
                "potential_combined_physical_recovery_bytes": verified_c_allocated,
                "additional_storage_requirement_bytes": 0,
                "information_preservation": "full information on D: only after C: retire",
                "research_replay_preservation": "depends on D: availability",
                "independent_failure_domains": 1,
                "recovery_procedure": "CAS/archive on D: only",
                "residual_data_loss_risk": (
                    "high relative to dual-copy — D: failure loses unique surviving bytes"
                ),
                "policy_changes_required": (
                    "Explicit class-specific policy revision accepting single-volume risk "
                    "for TECHNICALLY_VERIFIED cohort"
                ),
                "currently_authorized": False,
                "blocks": ["policy revision not approved", "retirement token false"],
            },
            {
                "id": "D_hybrid_retain_exact_protect_analytical",
                "title": "Retain exact evidence where required; protect smaller analytical replacements elsewhere",
                "potential_c_recovery_bytes": "partial — scores/results/caches separate from bodies",
                "potential_combined_physical_recovery_bytes": "varies",
                "additional_storage_requirement_bytes": "analytical warehouse already small on D:",
                "information_preservation": "exact for Tier-1 pins; analytical for Tier-3",
                "research_replay_preservation": "exact where CAS retained; analytical otherwise",
                "independent_failure_domains": "mixed",
                "recovery_procedure": "per-class",
                "residual_data_loss_risk": "class-dependent",
                "policy_changes_required": "class-specific retention schedule",
                "currently_authorized": False,
                "note": "Complements body retirement; does not replace exact-byte needs for pins",
            },
        ],
        "recommendation_for_operator_review_only": "B_independent_backup_then_retire",
        "recommendation_rationale": (
            "Preserves two failure domains, uses much smaller unique compressed CAS as backup "
            "payload, matches existing portable_backup design, and unlocks C: recovery without "
            "weakening exact-byte integrity. Still requires backup execution + separate auth."
        ),
    }
