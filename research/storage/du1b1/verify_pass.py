"""Bounded reconstruction verification pass (CAS read only; sources untouched).

Upgrades presence-only matches toward VERIFIED_DUPLICATE when digest_equal.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.storage.du1b1.digest_catalog import verify_reconstruction
from research.storage.du1b1.roots import Du1b1Roots


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run_verification_pass(
    roots: Du1b1Roots,
    *,
    max_verifications: int = 500,
    only_cas_present: bool = True,
) -> dict[str, Any]:
    con = sqlite3.connect(str(roots.census_db))
    con.row_factory = sqlite3.Row
    q = """
        SELECT source_path, recorded_sha256 FROM bodies
        WHERE recorded_sha256 IS NOT NULL
          AND reconstruction_verified IS NULL
    """
    if only_cas_present:
        q += " AND any_cas_present=1"
    q += " ORDER BY run_id, source_path LIMIT ?"
    rows = con.execute(q, (max_verifications,)).fetchall()
    t0 = time.monotonic()
    ok = 0
    fail = 0
    errors = 0
    for r in rows:
        vr = verify_reconstruction(r["recorded_sha256"])
        if vr.get("digest_equal"):
            con.execute(
                """
                UPDATE bodies SET reconstruction_verified=1,
                  reconstruction_location=?
                WHERE source_path=?
                """,
                (vr.get("location"), r["source_path"]),
            )
            ok += 1
        elif vr.get("error"):
            con.execute(
                """
                UPDATE bodies SET reconstruction_verified=0,
                  reconstruction_location=?
                WHERE source_path=?
                """,
                (vr.get("location"), r["source_path"]),
            )
            errors += 1
            fail += 1
        else:
            con.execute(
                """
                UPDATE bodies SET reconstruction_verified=0,
                  reconstruction_location=?
                WHERE source_path=?
                """,
                (vr.get("location"), r["source_path"]),
            )
            fail += 1
        if (ok + fail) % 50 == 0:
            con.commit()
    con.commit()
    con.close()
    return {
        "schema": "kel_du1b1_verify_pass_v1",
        "attempted": len(rows),
        "pass": ok,
        "fail": fail,
        "errors": errors,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "finished_at": _iso(),
        "sources_untouched": True,
    }
