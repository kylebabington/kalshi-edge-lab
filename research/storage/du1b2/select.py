"""Select priority retirement batches from DU-1B.1 census.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class PrioritySelection:
    target_min_bytes: int
    target_max_bytes: int
    seed_max_bytes: int
    rows: list[sqlite3.Row]
    digests: set[str]
    allocated_bytes: int
    logical_bytes: int
    body_count: int
    run_ids: list[str]
    seed_rows: list[sqlite3.Row]
    seed_allocated_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_min_bytes": self.target_min_bytes,
            "target_max_bytes": self.target_max_bytes,
            "seed_max_bytes": self.seed_max_bytes,
            "body_count": self.body_count,
            "unique_digests": len(self.digests),
            "allocated_bytes": self.allocated_bytes,
            "logical_bytes": self.logical_bytes,
            "run_count": len(self.run_ids),
            "run_ids": self.run_ids,
            "seed_body_count": len(self.seed_rows),
            "seed_allocated_bytes": self.seed_allocated_bytes,
        }


def select_priority_cohort(
    census_db: Path,
    *,
    target_min_bytes: int = 20 * 1024**3,
    target_max_bytes: int = 25 * 1024**3,
    seed_max_bytes: int = 1 * 1024**3,
    prefer_archive: bool = True,
) -> PrioritySelection:
    """Pick largest CAS-present runs until allocated footprint is in [min, max].

    Prefers archive_present=1, any_cas_present=1, recorded digest present.
    """
    con = sqlite3.connect(str(census_db))
    con.row_factory = sqlite3.Row
    # Rank runs by allocated bytes among CAS-present bodies
    runs = con.execute(
        """
        SELECT run_id,
               count(*) AS n,
               coalesce(sum(allocated_bytes),0) AS alloc,
               coalesce(sum(logical_bytes),0) AS logical,
               sum(CASE WHEN archive_present=1 THEN 1 ELSE 0 END) AS arch_n,
               sum(CASE WHEN live_present=1 THEN 1 ELSE 0 END) AS live_n
        FROM bodies
        WHERE any_cas_present=1 AND recorded_sha256 IS NOT NULL
        GROUP BY run_id
        ORDER BY alloc DESC
        """
    ).fetchall()

    selected_runs: list[str] = []
    total_alloc = 0
    for r in runs:
        if total_alloc >= target_min_bytes and total_alloc >= target_max_bytes * 0.9:
            # Prefer stop once within band; allow slight overshoot up to max
            if total_alloc >= target_min_bytes:
                break
        if total_alloc >= target_max_bytes:
            break
        # Skip tiny runs until we have enough? Prefer large first (already sorted)
        selected_runs.append(r["run_id"])
        total_alloc += int(r["alloc"])
        if total_alloc >= target_max_bytes:
            break

    if not selected_runs:
        con.close()
        return PrioritySelection(
            target_min_bytes, target_max_bytes, seed_max_bytes, [], set(), 0, 0, 0, [], [], 0
        )

    placeholders = ",".join("?" * len(selected_runs))
    rows = con.execute(
        f"""
        SELECT * FROM bodies
        WHERE run_id IN ({placeholders})
          AND any_cas_present=1
          AND recorded_sha256 IS NOT NULL
        ORDER BY allocated_bytes DESC, source_path
        """,
        selected_runs,
    ).fetchall()

    # Trim to target_max if overshot heavily
    kept: list[sqlite3.Row] = []
    alloc = 0
    logical = 0
    digests: set[str] = set()
    for row in rows:
        if alloc >= target_max_bytes:
            break
        kept.append(row)
        alloc += int(row["allocated_bytes"] or 0)
        logical += int(row["logical_bytes"] or 0)
        digests.add(str(row["recorded_sha256"]).lower())

    # Seed batch: first N bytes by descending size, prefer already reconstruction_verified
    seed: list[sqlite3.Row] = []
    seed_alloc = 0
    verified_first = sorted(
        kept,
        key=lambda x: (
            0 if x["reconstruction_verified"] == 1 else 1,
            -int(x["allocated_bytes"] or 0),
        ),
    )
    for row in verified_first:
        if seed_alloc >= seed_max_bytes:
            break
        # Prefer mid-size files too: skip if single file alone exceeds seed_max unless empty
        sz = int(row["allocated_bytes"] or 0)
        if seed and seed_alloc + sz > seed_max_bytes:
            continue
        if not seed and sz > seed_max_bytes:
            # allow one file if it's the only way and within 1.25x
            if sz <= int(seed_max_bytes * 1.25):
                seed.append(row)
                seed_alloc += sz
            continue
        seed.append(row)
        seed_alloc += sz
        if seed_alloc >= 256 * 1024**2 and seed_alloc >= seed_max_bytes * 0.25:
            # have at least 256 MiB; can stop early if enough variety
            if len(seed) >= 20 and seed_alloc >= min(seed_max_bytes, 512 * 1024**2):
                break

    con.close()
    return PrioritySelection(
        target_min_bytes=target_min_bytes,
        target_max_bytes=target_max_bytes,
        seed_max_bytes=seed_max_bytes,
        rows=kept,
        digests=digests,
        allocated_bytes=alloc,
        logical_bytes=logical,
        body_count=len(kept),
        run_ids=sorted({r["run_id"] for r in kept}),
        seed_rows=seed,
        seed_allocated_bytes=seed_alloc,
    )
