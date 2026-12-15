"""Proposed retirement batches (non-executable manifests).

RESEARCH_ONLY / NO_BET. Never issues destructive commands.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.storage.du1b1.roots import Du1b1Roots


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _connect(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    return con


def _flag_has(flags_json: str | None, name: str) -> bool:
    if not flags_json:
        return False
    try:
        obj = json.loads(flags_json)
        return name in (obj.get("flags") or [])
    except json.JSONDecodeError:
        return name in flags_json


QUEUE_DEFS = [
    ("A_technically_verified_redundant", "VERIFIED_DUPLICATE"),
    ("B_needs_archive_verification", "UNVERIFIED_DUPLICATE"),
    ("C_reference_blocked", "REFERENCE_BLOCKED"),
    ("D_backup_blocked", "BACKUP_BLOCKED"),
    ("E_unique_or_protected", "UNIQUE_PROTECTED"),
    ("F_unknown_or_unresolved", "UNKNOWN"),
]


def build_batches(
    roots: Du1b1Roots,
    *,
    c_free_bytes: int | None,
    c_preferred_bytes: int = 100 * 1024**3,
) -> dict[str, Any]:
    con = _connect(roots.census_db)
    rows = con.execute(
        "SELECT run_id, source_path, recorded_sha256, logical_bytes, allocated_bytes, flags, "
        "any_cas_present, reconstruction_verified, live_present, archive_present "
        "FROM bodies ORDER BY run_id, source_path"
    ).fetchall()

    queues: dict[str, list[sqlite3.Row]] = {k: [] for k, _ in QUEUE_DEFS}
    for r in rows:
        fj = r["flags"]
        placed = False
        # Priority placement for distinct queues A/B/C/E/F; D is cross-cutting
        if _flag_has(fj, "VERIFIED_DUPLICATE"):
            queues["A_technically_verified_redundant"].append(r)
            placed = True
        elif _flag_has(fj, "UNVERIFIED_DUPLICATE"):
            queues["B_needs_archive_verification"].append(r)
            placed = True
        elif _flag_has(fj, "REFERENCE_BLOCKED"):
            queues["C_reference_blocked"].append(r)
            placed = True
        elif _flag_has(fj, "UNIQUE_PROTECTED") or _flag_has(fj, "UNIQUE_UNCLASSIFIED"):
            queues["E_unique_or_protected"].append(r)
            placed = True
        elif _flag_has(fj, "UNKNOWN"):
            queues["F_unknown_or_unresolved"].append(r)
            placed = True
        if _flag_has(fj, "BACKUP_BLOCKED"):
            queues["D_backup_blocked"].append(r)
        if not placed and not _flag_has(fj, "BACKUP_BLOCKED"):
            queues["F_unknown_or_unresolved"].append(r)

    batch_summaries = []
    for qname, _flag in QUEUE_DEFS:
        qrows = queues[qname]
        # Group A/B by run_id into sub-batches
        by_run: dict[str, list] = {}
        for r in qrows:
            by_run.setdefault(r["run_id"] or "UNKNOWN", []).append(r)

        for run_id, items in sorted(by_run.items()):
            alloc = sum(int(x["allocated_bytes"] or 0) for x in items)
            logical = sum(int(x["logical_bytes"] or 0) for x in items)
            digests = {x["recorded_sha256"] for x in items if x["recorded_sha256"]}
            bid = f"{qname}__{run_id}"
            manifest_path = roots.batches / f"{bid}.jsonl"
            with open(manifest_path, "w", encoding="utf-8") as f:
                for x in items:
                    f.write(
                        json.dumps(
                            {
                                "source_path": x["source_path"],
                                "run_id": x["run_id"],
                                "sha256": x["recorded_sha256"],
                                "logical_bytes": x["logical_bytes"],
                                "allocated_bytes": x["allocated_bytes"],
                                "live_present": x["live_present"],
                                "archive_present": x["archive_present"],
                                "reconstruction_verified": x["reconstruction_verified"],
                                "deletion_authorized": False,
                            },
                            sort_keys=True,
                        )
                        + "\n"
                    )
            batch_summaries.append(
                {
                    "batch_id": bid,
                    "queue": qname,
                    "run_id": run_id,
                    "manifest_path": str(manifest_path),
                    "file_count": len(items),
                    "physical_allocated_bytes": alloc,
                    "logical_bytes": logical,
                    "unique_digests": len(digests),
                    "surviving_exact_byte_representation": (
                        "CAS live and/or archive on D: (same volume; not independent backup)"
                        if qname.startswith("A_") or qname.startswith("B_")
                        else "none_or_unresolved"
                    ),
                    "destination_verification_coverage": (
                        "reconstruction_sampled_or_presence_only"
                    ),
                    "reference_compatibility": (
                        "CAS_resolve_simulated_for_verified_subset"
                        if qname.startswith("A_")
                        else "not_established"
                    ),
                    "protected_dependencies": [
                        "capture record evidence[] sha256 pins",
                        "possible frozen replay path expectations",
                    ],
                    "backup_state": "BACKUP_BLOCKED — no independent off-volume CAS backup",
                    "remaining_blockers": [
                        "authorized_to_delete_bodies_now=false",
                        "independent_backup_required",
                    ]
                    + (
                        ["additional_reconstruction_verification"]
                        if qname.startswith("B_")
                        else []
                    ),
                    "authorization_requirements": [
                        "explicit operator retirement authorization",
                        "class-specific policy acceptance of CAS as TIER_1 store",
                        "independent backup attestation OR approved policy revision",
                    ],
                    "potential_c_recovery_bytes": alloc,
                    "potential_combined_physical_reduction_bytes": 0
                    if qname.startswith(("A_", "B_", "D_"))
                    else None,
                    "combined_note": (
                        "Retiring C: copy of data already on D: frees C: but does not reduce "
                        "combined unique evidence bytes; reduces independent copy count C+D→D only"
                    ),
                    "executable_deletion": False,
                }
            )

    # Path to 100 GiB
    need = None if c_free_bytes is None else max(0, c_preferred_bytes - int(c_free_bytes))
    # Prefer A then B for potential (authorization+backup still required)
    a_bytes = sum(
        b["physical_allocated_bytes"]
        for b in batch_summaries
        if b["queue"] == "A_technically_verified_redundant"
    )
    b_bytes = sum(
        b["physical_allocated_bytes"]
        for b in batch_summaries
        if b["queue"] == "B_needs_archive_verification"
    )
    # Minimum set: accumulate A then B until need met
    ordered = sorted(
        [b for b in batch_summaries if b["queue"] in (
            "A_technically_verified_redundant",
            "B_needs_archive_verification",
        )],
        key=lambda x: -x["physical_allocated_bytes"],
    )
    selected = []
    acc = 0
    for b in ordered:
        if need is not None and acc >= need:
            break
        selected.append(b["batch_id"])
        acc += b["physical_allocated_bytes"]

    pathway = {
        "c_free_bytes": c_free_bytes,
        "c_preferred_bytes": c_preferred_bytes,
        "bytes_needed": need,
        "verified_duplicate_allocated_bytes": a_bytes,
        "unverified_duplicate_allocated_bytes": b_bytes,
        "combined_a_plus_b_bytes": a_bytes + b_bytes,
        "can_reach_100gib_via_redundant_bodies_alone": (
            need is not None and (a_bytes + b_bytes) >= need
        ),
        "fully_verified_potential_bytes": a_bytes,
        "potential_subject_to_authorization_only": 0,  # backup still required
        "potential_subject_to_backup_requirements": a_bytes + b_bytes,
        "potential_subject_to_technical_validation": b_bytes,
        "unverified_extrapolation": False,
        "minimum_batch_ids_to_cover_need": selected if need and acc >= need else selected,
        "minimum_batch_set_covers_need": bool(need is not None and acc >= need),
        "accumulated_selected_bytes": acc,
        "note": (
            "Even A-queue bytes remain BACKUP_BLOCKED under current policy. "
            "No batch is authorized for deletion."
        ),
    }

    # Queue rollups
    queue_rollup = {}
    for qname, _ in QUEUE_DEFS:
        items = [b for b in batch_summaries if b["queue"] == qname]
        queue_rollup[qname] = {
            "batches": len(items),
            "files": sum(b["file_count"] for b in items),
            "allocated_bytes": sum(b["physical_allocated_bytes"] for b in items),
        }

    con.close()
    return {
        "schema": "kel_du1b1_retirement_batches_v1",
        "research_only": True,
        "no_bet": True,
        "created_at": _iso(),
        "deletion_authorized": False,
        "executable_deletion_script": False,
        "queue_rollup": queue_rollup,
        "batches": batch_summaries,
        "pathway_to_100gib_free_c": pathway,
    }
