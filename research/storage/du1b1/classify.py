"""Classification, retirement simulation, and blocker separation for DU-1B.1.

RESEARCH_ONLY / NO_BET. Simulation never mutates sources.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.storage.du1b1.digest_catalog import verify_reconstruction
from research.storage.du1b1.roots import Du1b1Roots
from research.storage.retirement import assess_independent_backup


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _connect(db: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    return con


def simulate_resolution_without_source(
    *,
    digest: str,
    prefer: tuple[str, ...] = ("archive", "live"),
) -> dict[str, Any]:
    """Read-only: can CAS reconstruct digest without opening the C: body?"""
    vr = verify_reconstruction(digest, location_preference=prefer)
    return {
        "digest": digest,
        "can_resolve_without_source_body": bool(vr.get("digest_equal")),
        "reconstruction": vr,
        "note": (
            "Simulation uses CAS read_blob only; does not hide/delete/rename source files"
        ),
    }


def classify_bodies(roots: Du1b1Roots) -> dict[str, Any]:
    """Assign verification/blocker flags. Updates bodies.flags in census DB."""
    backup = assess_independent_backup()
    independent = bool(backup.get("independent_backup_of_archive_cas"))

    con = _connect(roots.census_db)
    rows = con.execute("SELECT * FROM bodies").fetchall()
    counts = {
        "VERIFIED_DUPLICATE": 0,
        "UNVERIFIED_DUPLICATE": 0,
        "UNIQUE_PROTECTED": 0,
        "UNIQUE_UNCLASSIFIED": 0,
        "REFERENCE_BLOCKED": 0,
        "BACKUP_BLOCKED": 0,
        "RETIREMENT_CANDIDATE": 0,
        "UNKNOWN": 0,
    }
    bytes_by = {k: 0 for k in counts}
    tech_blockers = {
        "missing_digest": 0,
        "cas_absent": 0,
        "reconstruction_failed": 0,
        "digest_mismatch": 0,
        "unverified_reconstruction": 0,
    }
    policy_blockers = {
        "retirement_auth_false": 0,
        "independent_backup_required": 0,
    }

    for r in rows:
        flags: list[str] = []
        tech: list[str] = []
        policy: list[str] = ["authorized_to_delete_bodies_now=false"]
        policy_blockers["retirement_auth_false"] += 1

        sha = r["recorded_sha256"]
        alloc = int(r["allocated_bytes"] or 0)
        any_cas = int(r["any_cas_present"] or 0)
        recon = r["reconstruction_verified"]
        digest_source = r["digest_source"] or ""

        if not sha:
            flags.append("UNIQUE_UNCLASSIFIED")
            flags.append("UNKNOWN")
            tech.append("missing_digest")
            tech_blockers["missing_digest"] += 1
            counts["UNIQUE_UNCLASSIFIED"] += 1
            counts["UNKNOWN"] += 1
            bytes_by["UNIQUE_UNCLASSIFIED"] += alloc
            bytes_by["UNKNOWN"] += alloc
        elif not any_cas:
            flags.append("UNIQUE_PROTECTED")
            tech.append("cas_absent")
            tech_blockers["cas_absent"] += 1
            counts["UNIQUE_PROTECTED"] += 1
            bytes_by["UNIQUE_PROTECTED"] += alloc
        else:
            # CAS present somewhere
            if recon == 1 or digest_source in ("recorded+recomputed_ok", "recorded"):
                # Presence + recorded digest match path OR verified reconstruction
                if recon == 1:
                    flags.append("VERIFIED_DUPLICATE")
                    counts["VERIFIED_DUPLICATE"] += 1
                    bytes_by["VERIFIED_DUPLICATE"] += alloc
                else:
                    # Presence checked but reconstruction not sampled
                    flags.append("UNVERIFIED_DUPLICATE")
                    counts["UNVERIFIED_DUPLICATE"] += 1
                    bytes_by["UNVERIFIED_DUPLICATE"] += alloc
                    tech.append("unverified_reconstruction")
                    tech_blockers["unverified_reconstruction"] += 1
            elif recon == 0:
                flags.append("REFERENCE_BLOCKED")
                tech.append("reconstruction_failed")
                tech_blockers["reconstruction_failed"] += 1
                counts["REFERENCE_BLOCKED"] += 1
                bytes_by["REFERENCE_BLOCKED"] += alloc
            else:
                flags.append("UNVERIFIED_DUPLICATE")
                counts["UNVERIFIED_DUPLICATE"] += 1
                bytes_by["UNVERIFIED_DUPLICATE"] += alloc
                tech.append("unverified_reconstruction")
                tech_blockers["unverified_reconstruction"] += 1

        if digest_source == "mismatch":
            flags.append("REFERENCE_BLOCKED")
            tech.append("digest_mismatch")
            tech_blockers["digest_mismatch"] += 1
            if "REFERENCE_BLOCKED" not in [f for f in flags if f == "REFERENCE_BLOCKED"]:
                counts["REFERENCE_BLOCKED"] += 1
                bytes_by["REFERENCE_BLOCKED"] += alloc

        if not independent:
            flags.append("BACKUP_BLOCKED")
            policy.append("independent_backup_required")
            policy_blockers["independent_backup_required"] += 1
            counts["BACKUP_BLOCKED"] += 1
            bytes_by["BACKUP_BLOCKED"] += alloc

        # RETIREMENT_CANDIDATE: technical duplicate demonstrated AND only policy left
        # Require VERIFIED_DUPLICATE (reconstruction pass) — not mere presence
        if (
            "VERIFIED_DUPLICATE" in flags
            and "REFERENCE_BLOCKED" not in flags
            and "UNIQUE_PROTECTED" not in flags
            and sha
        ):
            flags.append("RETIREMENT_CANDIDATE")
            counts["RETIREMENT_CANDIDATE"] += 1
            bytes_by["RETIREMENT_CANDIDATE"] += alloc
            # Still BACKUP_BLOCKED under current policy

        # Tier guidance
        tier = "TIER_1_EXACT_EVIDENCE"
        if "VERIFIED_DUPLICATE" in flags:
            tier_note = "TIER_1 satisfied by surviving CAS copy if policy accepts; source path may still be referenced"
        elif "UNVERIFIED_DUPLICATE" in flags:
            tier_note = "Likely TIER_1 via CAS pending reconstruction verification"
        else:
            tier_note = "Unique or unresolved — retain as TIER_1 on C:"

        con.execute(
            "UPDATE bodies SET flags=? WHERE source_path=?",
            (
                json.dumps(
                    {
                        "flags": flags,
                        "technical_blockers": tech,
                        "policy_blockers": policy,
                        "tier": tier,
                        "tier_note": tier_note,
                    }
                ),
                r["source_path"],
            ),
        )

    con.commit()

    # Simulation sample: verified duplicates
    sims = []
    sample = con.execute(
        """
        SELECT recorded_sha256, source_path FROM bodies
        WHERE reconstruction_verified=1 AND recorded_sha256 IS NOT NULL
        LIMIT 25
        """
    ).fetchall()
    for s in sample:
        sims.append(simulate_resolution_without_source(digest=s["recorded_sha256"]))

    sim_ok = sum(1 for s in sims if s["can_resolve_without_source_body"])
    con.close()

    return {
        "schema": "kel_du1b1_classification_v1",
        "research_only": True,
        "no_bet": True,
        "classified_at": _iso(),
        "independent_backup": backup,
        "flag_counts": counts,
        "flag_allocated_bytes": bytes_by,
        "technical_blocker_counts": tech_blockers,
        "policy_blocker_counts": policy_blockers,
        "retirement_simulation": {
            "sample_size": len(sims),
            "can_resolve_without_source": sim_ok,
            "all_sampled_ok": sim_ok == len(sims) and len(sims) > 0,
            "method": "CAS read_blob reconstruction; sources untouched",
            "results": sims,
        },
        "notes": [
            "RETIREMENT_CANDIDATE requires verified reconstruction, not mere digest/path match",
            "BACKUP_BLOCKED remains under current policy until independent off-volume backup exists",
            "authorized_to_delete_bodies_now remains false — no execution",
            "Live+archive both on D: count as one failure domain",
        ],
    }
