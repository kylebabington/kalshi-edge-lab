"""Exact-byte reconstruction verification for priority cohorts.

Deduplicates work by unique digest. Never mutates sources.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from research.storage.analytical.measure import allocated_bytes, free_bytes
from research.storage.cas import EvidenceMissing, blob_paths, read_blob
from research.storage.du1b1.roots import ARCHIVE_BLOBS, LIVE_BLOBS_DEFAULT
from research.storage.du1b2.select import PrioritySelection
from research.storage.volume import volume_identity


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha_stream(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_unique_digests(
    digests: Iterable[str],
    *,
    progress_db: Path | None = None,
    max_digests: int | None = None,
    prefer: tuple[str, ...] = ("archive", "live"),
) -> dict[str, Any]:
    """For each unique digest: locate CAS, reconstruct, verify sha256, measure stored size."""
    roots = {"archive": ARCHIVE_BLOBS, "live": LIVE_BLOBS_DEFAULT}
    unique = []
    seen = set()
    for d in digests:
        d = str(d).lower()
        if len(d) != 64 or d in seen:
            continue
        seen.add(d)
        unique.append(d)
        if max_digests is not None and len(unique) >= max_digests:
            break

    if progress_db:
        progress_db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(progress_db))
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS digest_verify (
              sha256 TEXT PRIMARY KEY,
              ok INTEGER,
              location TEXT,
              encoding TEXT,
              path TEXT,
              stored_allocated_bytes INTEGER,
              stored_logical_bytes INTEGER,
              reconstructed_bytes INTEGER,
              error TEXT,
              verified_at TEXT
            )
            """
        )
        con.commit()
        done = {r[0] for r in con.execute("SELECT sha256 FROM digest_verify WHERE ok=1")}
    else:
        con = None
        done = set()

    t0 = time.monotonic()
    results = []
    ok_n = 0
    fail_n = 0
    stored_alloc_sum = 0
    stored_logical_sum = 0

    for i, digest in enumerate(unique):
        if digest in done and con is not None:
            row = con.execute(
                "SELECT * FROM digest_verify WHERE sha256=?", (digest,)
            ).fetchone()
            # reuse
            if row and row[1] == 1:
                ok_n += 1
                stored_alloc_sum += int(row[5] or 0)
                stored_logical_sum += int(row[6] or 0)
                results.append(
                    {
                        "sha256": digest,
                        "ok": True,
                        "location": row[2],
                        "reused": True,
                        "stored_allocated_bytes": row[5],
                        "stored_logical_bytes": row[6],
                    }
                )
                continue

        entry: dict[str, Any] = {
            "sha256": digest,
            "ok": False,
            "location": None,
            "encoding": None,
            "path": None,
            "stored_allocated_bytes": None,
            "stored_logical_bytes": None,
            "reconstructed_bytes": None,
            "error": None,
            "reused": False,
        }
        matched = False
        for loc in prefer:
            root = roots.get(loc)
            if root is None or not Path(root).exists():
                continue
            paths = blob_paths(digest, absolute_blob_root=Path(root))
            for enc in ("gzip", "identity"):
                p = paths[enc]
                if not p.is_file():
                    continue
                try:
                    data = read_blob(digest, encoding=enc, absolute_blob_root=Path(root))
                except (EvidenceMissing, OSError, Exception) as e:
                    entry["error"] = f"{loc}/{enc}:{e}"[:300]
                    continue
                got = hashlib.sha256(data).hexdigest()
                if got != digest:
                    entry["error"] = f"digest_mismatch_at_{loc}"
                    continue
                st_logical = int(p.stat().st_size)
                st_alloc = allocated_bytes(p)
                if st_alloc is None:
                    st_alloc = st_logical
                entry.update(
                    {
                        "ok": True,
                        "location": loc,
                        "encoding": enc,
                        "path": str(p),
                        "stored_allocated_bytes": int(st_alloc),
                        "stored_logical_bytes": st_logical,
                        "reconstructed_bytes": len(data),
                        "error": None,
                        "destination_volume": volume_identity(p),
                    }
                )
                matched = True
                ok_n += 1
                stored_alloc_sum += int(st_alloc)
                stored_logical_sum += st_logical
                break
            if matched:
                break
        if not matched:
            fail_n += 1

        results.append(entry)
        if con is not None:
            con.execute(
                """
                INSERT OR REPLACE INTO digest_verify(
                  sha256, ok, location, encoding, path, stored_allocated_bytes,
                  stored_logical_bytes, reconstructed_bytes, error, verified_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    digest,
                    1 if entry["ok"] else 0,
                    entry.get("location"),
                    entry.get("encoding"),
                    entry.get("path"),
                    entry.get("stored_allocated_bytes"),
                    entry.get("stored_logical_bytes"),
                    entry.get("reconstructed_bytes"),
                    entry.get("error"),
                    _iso(),
                ),
            )
            if (i + 1) % 50 == 0:
                con.commit()

    if con is not None:
        con.commit()
        con.close()

    return {
        "schema": "kel_du1b2_digest_verify_v1",
        "research_only": True,
        "no_bet": True,
        "unique_digests_attempted": len(unique),
        "ok": ok_n,
        "fail": fail_n,
        "unique_cas_stored_allocated_bytes": stored_alloc_sum,
        "unique_cas_stored_logical_bytes": stored_logical_sum,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "finished_at": _iso(),
        "results": results,
    }


def attach_source_eligibility(
    selection: PrioritySelection,
    digest_verify: dict[str, Any],
    *,
    recompute_source_sample: int = 40,
) -> dict[str, Any]:
    """Per-source eligibility using unique-digest verification map."""
    by_digest = {
        r["sha256"]: r for r in digest_verify.get("results") or [] if r.get("sha256")
    }
    sources = []
    verified_bodies = 0
    verified_alloc = 0
    failed_bodies = 0
    recomputed = 0
    recompute_ok = 0

    for i, row in enumerate(selection.rows):
        digest = str(row["recorded_sha256"]).lower()
        dv = by_digest.get(digest) or {}
        source_digest_verified = None
        # Sample recompute source bytes
        if i < recompute_source_sample or (
            recompute_source_sample > 0 and i % max(1, len(selection.rows) // recompute_source_sample) == 0
            and recomputed < recompute_source_sample
        ):
            try:
                got = _sha_stream(Path(row["source_path"]))
                recomputed += 1
                source_digest_verified = got == digest
                if source_digest_verified:
                    recompute_ok += 1
            except OSError as e:
                source_digest_verified = False
                got = None
                err = str(e)[:200]
            else:
                err = None
        else:
            got = None
            err = None

        ok = bool(dv.get("ok")) and (source_digest_verified is not False)
        if ok:
            verified_bodies += 1
            verified_alloc += int(row["allocated_bytes"] or 0)
        else:
            failed_bodies += 1

        sources.append(
            {
                "source_path": row["source_path"],
                "run_id": row["run_id"],
                "inode_key": row["inode_key"],
                "expected_source_digest": digest,
                "verified_source_digest": got,
                "source_digest_match_recorded": source_digest_verified,
                "source_logical_bytes": row["logical_bytes"],
                "source_allocated_bytes": row["allocated_bytes"],
                "surviving_ok": bool(dv.get("ok")),
                "surviving_location": dv.get("location"),
                "surviving_path": dv.get("path"),
                "surviving_encoding": dv.get("encoding"),
                "surviving_stored_allocated_bytes": dv.get("stored_allocated_bytes"),
                "destination_volume_serial": (
                    (dv.get("destination_volume") or {}).get("volume_serial")
                ),
                "technically_verified": ok,
                "status": (
                    "TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION"
                    if ok
                    else "VERIFICATION_FAILED_OR_INCOMPLETE"
                ),
                "backup_state": "BACKUP_BLOCKED",
                "deletion_authorized": False,
                "error": err or dv.get("error"),
            }
        )

    seed_paths = {r["source_path"] for r in selection.seed_rows}
    seed_verified = [s for s in sources if s["source_path"] in seed_paths and s["technically_verified"]]
    seed_alloc = sum(int(s["source_allocated_bytes"] or 0) for s in seed_verified)

    return {
        "schema": "kel_du1b2_source_eligibility_v1",
        "research_only": True,
        "no_bet": True,
        "body_count": len(sources),
        "technically_verified_bodies": verified_bodies,
        "technically_verified_allocated_bytes": verified_alloc,
        "failed_or_incomplete_bodies": failed_bodies,
        "source_recompute_sample": recomputed,
        "source_recompute_ok": recompute_ok,
        "unique_digests": len(by_digest),
        "unique_digests_ok": sum(1 for r in by_digest.values() if r.get("ok")),
        "unique_cas_stored_allocated_bytes": digest_verify.get(
            "unique_cas_stored_allocated_bytes"
        ),
        "seed_technically_verified_bodies": len(seed_verified),
        "seed_technically_verified_allocated_bytes": seed_alloc,
        "sources": sources,
        "finished_at": _iso(),
        "free_space": {"c": free_bytes("C"), "d": free_bytes("D")},
    }
