"""Corrected physical storage accounting for DU-1B.2.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from typing import Any


def build_accounting(
    *,
    source_allocated_c: int,
    source_logical: int,
    unique_digests: int,
    unique_cas_stored_allocated_d: int,
    unique_cas_stored_logical_d: int,
    body_count: int,
    independent_backup_extra_bytes: int | None,
    technically_verified_allocated_c: int,
) -> dict[str, Any]:
    """Explain C: vs D: vs combined vs unique information vs backup domains."""
    # Retiring C: copies that already exist on D: reduces combined physical by
    # the C: allocated bytes retired (minus any NEW backup storage created).
    combined_reduction_if_retire_no_new_backup = technically_verified_allocated_c
    combined_reduction_if_retire_with_new_backup = (
        technically_verified_allocated_c - int(independent_backup_extra_bytes or 0)
    )
    return {
        "schema": "kel_du1b2_storage_accounting_v1",
        "research_only": True,
        "no_bet": True,
        "definitions": {
            "c_physical_allocated": "NTFS/exFAT allocated bytes of selected C: .body files",
            "d_surviving_cas_allocated": (
                "Allocated bytes of unique gzip/identity CAS objects on D: for selected digests"
            ),
            "combined_physical": "Sum of distinct physical allocations on C: and D: for the cohort",
            "unique_logical_information": "Distinct content digests / uncompressed logical payload set",
            "independent_failure_domains": (
                "C: + D: currently provide two domains for matched bodies; "
                "live CAS and archive CAS on the same D: volume count as one domain"
            ),
        },
        "cohort": {
            "body_count": body_count,
            "unique_digest_count": unique_digests,
            "c_source_allocated_bytes": source_allocated_c,
            "c_source_logical_bytes": source_logical,
            "d_unique_cas_stored_allocated_bytes": unique_cas_stored_allocated_d,
            "d_unique_cas_stored_logical_bytes": unique_cas_stored_logical_d,
            "technically_verified_c_allocated_bytes": technically_verified_allocated_c,
        },
        "if_retire_verified_c_copies": {
            "c_recovery_bytes": technically_verified_allocated_c,
            "unique_information_change": 0,
            "unique_digest_count_change": 0,
            "combined_physical_reduction_without_new_backup_bytes": (
                combined_reduction_if_retire_no_new_backup
            ),
            "combined_physical_reduction_with_new_independent_backup_bytes": (
                combined_reduction_if_retire_with_new_backup
            ),
            "independent_failure_domains_before": 2,
            "independent_failure_domains_after_without_new_backup": 1,
            "independent_failure_domains_after_with_new_offvolume_backup": 2,
            "correction_to_du1b1_note": (
                "DU-1B.1 said combined unique evidence reduction ≈ 0. That referred to "
                "unique *information*, not combined *physical* bytes. Retiring redundant C: "
                "allocations reduces combined physical storage by those allocated bytes "
                "(minus any newly created independent backup storage)."
            ),
        },
        "compression_vs_source": {
            "source_allocated_to_unique_cas_allocated_ratio": (
                round(source_allocated_c / max(unique_cas_stored_allocated_d, 1), 4)
            ),
            "note": (
                "Independent backup of unique compressed CAS is typically much smaller "
                "than retaining C: raw bodies"
            ),
        },
        "hardlinks_junctions": {
            "census_unique_inodes_policy": "per-body rows keyed by source_path; inode_key recorded",
            "evidence_blobs_v1_junction": "not attributed as C: physical in census",
            "live_vs_archive_on_d": "same volume serial — not independent backups",
        },
    }
