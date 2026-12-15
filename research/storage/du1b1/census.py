"""Resumable C: raw_capture_v2 body census.

Walks run partitions; checkpoints to SQLite on D:. Distinguishes recorded vs
recomputed digests. Never mutates sources.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT
from research.storage.analytical.measure import allocated_bytes, free_bytes
from research.storage.du1b1.digest_catalog import (
    load_manifest_digest_set,
    probe_blob_presence,
    verify_reconstruction,
)
from research.storage.du1b1.roots import C_OPERATING_RESERVE, Du1b1Roots

CAPTURE_REL = Path("data/cache/sports/raw_capture_v2")


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _connect(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.row_factory = sqlite3.Row
    return con


def init_census_db(db: Path) -> sqlite3.Connection:
    con = _connect(db)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs (
          run_id TEXT PRIMARY KEY,
          status TEXT NOT NULL,  -- pending|done|partial|skipped
          body_count INTEGER DEFAULT 0,
          allocated_bytes INTEGER DEFAULT 0,
          logical_bytes INTEGER DEFAULT 0,
          finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS bodies (
          source_path TEXT PRIMARY KEY,
          run_id TEXT NOT NULL,
          meta_path TEXT,
          recorded_sha256 TEXT,
          recomputed_sha256 TEXT,
          digest_source TEXT,  -- recorded|recomputed|missing|mismatch
          logical_bytes INTEGER,
          allocated_bytes INTEGER,
          inode_key TEXT,
          mtime_utc TEXT,
          payload_hint TEXT,
          meta_storage_location TEXT,
          meta_blob_relpath TEXT,
          in_cas_manifest INTEGER DEFAULT 0,
          live_present INTEGER DEFAULT 0,
          archive_present INTEGER DEFAULT 0,
          any_cas_present INTEGER DEFAULT 0,
          reconstruction_verified INTEGER,  -- NULL unknown, 0 fail, 1 pass
          reconstruction_location TEXT,
          flags TEXT,  -- JSON list
          classified_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_bodies_run ON bodies(run_id);
        CREATE INDEX IF NOT EXISTS idx_bodies_sha ON bodies(recorded_sha256);
        CREATE INDEX IF NOT EXISTS idx_bodies_flags ON bodies(any_cas_present);
        CREATE TABLE IF NOT EXISTS census_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """
    )
    con.commit()
    return con


def list_run_ids(capture_root: Path) -> list[str]:
    if not capture_root.is_dir():
        return []
    runs = []
    for p in capture_root.iterdir():
        if p.is_dir() and not p.is_symlink():
            # skip junctions
            try:
                import ctypes

                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
                if attrs != 0xFFFFFFFF and attrs & 0x400:
                    continue
            except Exception:
                pass
            runs.append(p.name)
    return sorted(runs)


def _meta_for_body(body: Path) -> Path:
    # foo.body -> foo.meta.json
    s = str(body)
    if s.endswith(".body"):
        return Path(s[: -len(".body")] + ".meta.json")
    return body.with_suffix(".meta.json")


def _inode_key(path: Path) -> str | None:
    try:
        st = path.stat()
        return f"{st.st_dev}:{st.st_ino}"
    except OSError:
        return None


def process_run(
    con: sqlite3.Connection,
    run_id: str,
    run_dir: Path,
    *,
    digest_db: Path,
    manifest_digests: set[str] | None = None,
    recompute_every_n: int = 0,
    recompute_max: int = 0,
    verify_reconstruction_max: int = 0,
    stop_check=None,
) -> dict[str, Any]:
    """Census one run directory. Idempotent for already-recorded paths."""
    if manifest_digests is None:
        manifest_digests = load_manifest_digest_set(digest_db)
    existing = {
        r[0]
        for r in con.execute(
            "SELECT source_path FROM bodies WHERE run_id=?", (run_id,)
        )
    }
    body_count = 0
    alloc_sum = 0
    logical_sum = 0
    recomputed = 0
    verified = 0
    t0 = time.monotonic()

    for dirpath, _dns, filenames in os.walk(run_dir, followlinks=False):
        if stop_check and stop_check():
            con.execute(
                """
                INSERT INTO runs(run_id, status, body_count, allocated_bytes, logical_bytes, finished_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(run_id) DO UPDATE SET
                  status='partial', body_count=excluded.body_count,
                  allocated_bytes=excluded.allocated_bytes,
                  logical_bytes=excluded.logical_bytes,
                  finished_at=excluded.finished_at
                """,
                (run_id, "partial", body_count, alloc_sum, logical_sum, _iso()),
            )
            con.commit()
            return {
                "run_id": run_id,
                "status": "partial",
                "body_count": body_count,
                "reason": "stop_check",
            }
        for name in filenames:
            if not name.endswith(".body"):
                continue
            body = Path(dirpath) / name
            sp = str(body)
            if sp in existing:
                # still count from DB later; skip reprocess
                continue
            try:
                st = body.stat()
            except OSError:
                continue
            logical = int(st.st_size)
            alloc = allocated_bytes(body)
            if alloc is None:
                alloc = logical
            meta_path = _meta_for_body(body)
            recorded = None
            storage_loc = None
            blob_rel = None
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    recorded = (meta.get("sha256") or "").lower() or None
                    storage = meta.get("storage") if isinstance(meta.get("storage"), dict) else {}
                    storage_loc = storage.get("location")
                    blob_rel = storage.get("blob_relpath")
                    if not recorded and storage.get("sha256"):
                        recorded = str(storage["sha256"]).lower()
                except Exception:
                    pass

            digest_source = "missing"
            recomputed_sha = None
            do_recompute = False
            if recorded and len(recorded) == 64:
                digest_source = "recorded"
                if recompute_every_n > 0 and recompute_max > 0:
                    if recomputed < recompute_max and (body_count % recompute_every_n == 0):
                        do_recompute = True
            else:
                do_recompute = recomputed < max(recompute_max, 1) or not recorded

            if do_recompute:
                try:
                    h = hashlib.sha256()
                    with open(body, "rb") as f:
                        for chunk in iter(lambda: f.read(1 << 20), b""):
                            h.update(chunk)
                    recomputed_sha = h.hexdigest()
                    recomputed += 1
                    if recorded and recomputed_sha != recorded:
                        digest_source = "mismatch"
                    elif not recorded:
                        recorded = recomputed_sha
                        digest_source = "recomputed"
                    else:
                        digest_source = "recorded+recomputed_ok"
                except OSError:
                    pass

            sha = recorded
            in_manifest = 0
            live_p = 0
            arch_p = 0
            any_p = 0
            recon_ok = None
            recon_loc = None
            if sha and len(sha) == 64:
                in_manifest = 1 if sha in manifest_digests else 0
                presence = probe_blob_presence(sha)
                live_p = 1 if presence["locations"].get("live", {}).get("exists_file") else 0
                arch_p = 1 if presence["locations"].get("archive", {}).get("exists_file") else 0
                any_p = 1 if presence.get("any_present") else 0
                if any_p and verified < verify_reconstruction_max:
                    # verify without loading source into compare unless small
                    vr = verify_reconstruction(sha)
                    recon_ok = 1 if vr.get("digest_equal") else 0
                    recon_loc = vr.get("location")
                    verified += 1

            flags = []
            if any_p:
                flags.append("CAS_PRESENT")
            if in_manifest:
                flags.append("IN_CAS_MANIFEST")
            if digest_source == "mismatch":
                flags.append("DIGEST_MISMATCH")
            if not sha:
                flags.append("NO_DIGEST")

            mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            con.execute(
                """
                INSERT OR REPLACE INTO bodies(
                  source_path, run_id, meta_path, recorded_sha256, recomputed_sha256,
                  digest_source, logical_bytes, allocated_bytes, inode_key, mtime_utc,
                  payload_hint, meta_storage_location, meta_blob_relpath,
                  in_cas_manifest, live_present, archive_present, any_cas_present,
                  reconstruction_verified, reconstruction_location, flags, classified_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sp,
                    run_id,
                    str(meta_path) if meta_path.exists() else None,
                    sha,
                    recomputed_sha,
                    digest_source,
                    logical,
                    int(alloc),
                    _inode_key(body),
                    mtime,
                    None,
                    storage_loc,
                    blob_rel,
                    in_manifest,
                    live_p,
                    arch_p,
                    any_p,
                    recon_ok,
                    recon_loc,
                    json.dumps(flags),
                    _iso(),
                ),
            )
            body_count += 1
            alloc_sum += int(alloc)
            logical_sum += logical
            existing.add(sp)

        if body_count and body_count % 200 == 0:
            con.commit()

    # Recount from DB for this run (includes prior + new)
    row = con.execute(
        """
        SELECT count(*), COALESCE(sum(allocated_bytes),0), COALESCE(sum(logical_bytes),0)
        FROM bodies WHERE run_id=?
        """,
        (run_id,),
    ).fetchone()
    con.execute(
        """
        INSERT INTO runs(run_id, status, body_count, allocated_bytes, logical_bytes, finished_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(run_id) DO UPDATE SET
          status='done', body_count=excluded.body_count,
          allocated_bytes=excluded.allocated_bytes,
          logical_bytes=excluded.logical_bytes,
          finished_at=excluded.finished_at
        """,
        (run_id, "done", int(row[0]), int(row[1]), int(row[2]), _iso()),
    )
    con.commit()
    return {
        "run_id": run_id,
        "status": "done",
        "body_count": int(row[0]),
        "allocated_bytes": int(row[1]),
        "logical_bytes": int(row[2]),
        "new_processed": body_count,
        "recomputed": recomputed,
        "reconstruction_verified": verified,
        "elapsed_s": round(time.monotonic() - t0, 3),
    }


def run_census(
    roots: Du1b1Roots,
    *,
    repo_root: Path = REPO_ROOT,
    max_runs: int | None = None,
    time_budget_s: float | None = 1800.0,
    recompute_every_n: int = 50,
    recompute_max_per_run: int = 5,
    verify_reconstruction_max_per_run: int = 3,
) -> dict[str, Any]:
    capture_root = repo_root / CAPTURE_REL
    con = init_census_db(roots.census_db)
    runs = list_run_ids(capture_root)
    con.execute(
        "INSERT OR REPLACE INTO census_meta(key,value) VALUES('capture_root',?)",
        (str(capture_root),),
    )
    con.execute(
        "INSERT OR REPLACE INTO census_meta(key,value) VALUES('started_at',?)",
        (_iso(),),
    )
    con.commit()

    done = {
        r["run_id"]
        for r in con.execute("SELECT run_id, status FROM runs").fetchall()
        if r["status"] == "done"
    }
    pending = [r for r in runs if r not in done]
    if max_runs is not None:
        pending = pending[:max_runs]

    t0 = time.monotonic()
    report: dict[str, Any] = {
        "schema": "kel_du1b1_census_progress_v1",
        "research_only": True,
        "no_bet": True,
        "capture_root": str(capture_root),
        "total_runs_on_disk": len(runs),
        "already_done": len(done),
        "pending_scheduled": len(pending),
        "processed_this_session": [],
        "stopped_reason": None,
    }

    def stop_check() -> bool:
        if time_budget_s is not None and (time.monotonic() - t0) > time_budget_s:
            return True
        c_free = free_bytes("C")
        if c_free is not None and c_free < C_OPERATING_RESERVE:
            return True
        return False

    manifest_digests = load_manifest_digest_set(roots.digest_db)
    report["manifest_digest_count"] = len(manifest_digests)

    for run_id in pending:
        if stop_check():
            c_free = free_bytes("C")
            report["stopped_reason"] = (
                "c_below_operating_reserve"
                if c_free is not None and c_free < C_OPERATING_RESERVE
                else "time_budget"
            )
            break
        run_dir = capture_root / run_id
        result = process_run(
            con,
            run_id,
            run_dir,
            digest_db=roots.digest_db,
            manifest_digests=manifest_digests,
            recompute_every_n=recompute_every_n,
            recompute_max=recompute_max_per_run,
            verify_reconstruction_max=verify_reconstruction_max_per_run,
            stop_check=stop_check,
        )
        report["processed_this_session"].append(result)

    # Aggregate
    agg = con.execute(
        """
        SELECT count(*),
               COALESCE(sum(allocated_bytes),0),
               COALESCE(sum(logical_bytes),0),
               sum(CASE WHEN any_cas_present=1 THEN 1 ELSE 0 END),
               COALESCE(sum(CASE WHEN any_cas_present=1 THEN allocated_bytes ELSE 0 END),0),
               sum(CASE WHEN any_cas_present=0 AND recorded_sha256 IS NOT NULL THEN 1 ELSE 0 END),
               COALESCE(sum(CASE WHEN any_cas_present=0 THEN allocated_bytes ELSE 0 END),0),
               sum(CASE WHEN recorded_sha256 IS NULL THEN 1 ELSE 0 END),
               sum(CASE WHEN reconstruction_verified=1 THEN 1 ELSE 0 END),
               sum(CASE WHEN reconstruction_verified=0 THEN 1 ELSE 0 END),
               sum(CASE WHEN live_present=1 THEN 1 ELSE 0 END),
               sum(CASE WHEN archive_present=1 THEN 1 ELSE 0 END),
               sum(CASE WHEN in_cas_manifest=1 THEN 1 ELSE 0 END),
               count(DISTINCT recorded_sha256),
               count(DISTINCT inode_key)
        FROM bodies
        """
    ).fetchone()
    runs_done = con.execute("SELECT count(*) FROM runs WHERE status='done'").fetchone()[0]
    runs_partial = con.execute("SELECT count(*) FROM runs WHERE status='partial'").fetchone()[0]

    report["aggregate"] = {
        "body_rows": int(agg[0]),
        "allocated_bytes": int(agg[1]),
        "logical_bytes": int(agg[2]),
        "cas_present_count": int(agg[3] or 0),
        "cas_present_allocated_bytes": int(agg[4] or 0),
        "cas_missing_with_digest_count": int(agg[5] or 0),
        "cas_missing_allocated_bytes": int(agg[6] or 0),
        "no_digest_count": int(agg[7] or 0),
        "reconstruction_verified_pass": int(agg[8] or 0),
        "reconstruction_verified_fail": int(agg[9] or 0),
        "live_present_count": int(agg[10] or 0),
        "archive_present_count": int(agg[11] or 0),
        "in_cas_manifest_count": int(agg[12] or 0),
        "unique_recorded_digests": int(agg[13] or 0),
        "unique_inodes": int(agg[14] or 0),
        "runs_done": int(runs_done),
        "runs_partial": int(runs_partial),
        "runs_total_on_disk": len(runs),
        "completeness": (
            "complete"
            if runs_done >= len(runs) and len(runs) > 0
            else ("partial" if runs_done > 0 else "empty")
        ),
    }
    report["elapsed_s"] = round(time.monotonic() - t0, 3)
    report["finished_at"] = _iso()
    con.execute(
        "INSERT OR REPLACE INTO census_meta(key,value) VALUES('last_report',?)",
        (json.dumps(report["aggregate"]),),
    )
    con.commit()
    con.close()
    return report
