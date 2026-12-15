"""Build/reuse surviving evidence digest catalog from archive CAS JSONL + O(1) paths.

RESEARCH_ONLY / NO_BET. Does not modify CAS objects.
"""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from research.storage.cas import archive_blobs_dir, blob_paths, read_blob
from research.storage.du1b1.roots import ARCHIVE_BLOBS, ARCHIVE_CAS_MANIFEST, LIVE_BLOBS_DEFAULT


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init_digest_db(db_path: Path) -> sqlite3.Connection:
    con = _connect(db_path)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS digests (
          sha256 TEXT PRIMARY KEY,
          in_cas_manifest INTEGER NOT NULL DEFAULT 0,
          manifest_logical_bytes INTEGER,
          manifest_stored_bytes INTEGER,
          manifest_verified INTEGER
        );
        CREATE TABLE IF NOT EXISTS presence (
          sha256 TEXT NOT NULL,
          location TEXT NOT NULL,  -- live | archive
          encoding TEXT,           -- gzip | identity | none
          path TEXT,
          exists_file INTEGER NOT NULL DEFAULT 0,
          checked_at TEXT,
          PRIMARY KEY (sha256, location)
        );
        CREATE TABLE IF NOT EXISTS verify_sample (
          sha256 TEXT PRIMARY KEY,
          location TEXT,
          digest_equal INTEGER,
          error TEXT,
          verified_at TEXT
        );
        """
    )
    con.commit()
    return con


def load_cas_manifest_into_db(
    db_path: Path,
    *,
    manifest_path: Path = ARCHIVE_CAS_MANIFEST,
    progress_every: int = 50000,
) -> dict[str, Any]:
    """Stream sports_evidence_cas_v1.jsonl into digests table (unique sha256)."""
    t0 = time.monotonic()
    con = init_digest_db(db_path)
    if not manifest_path.is_file():
        return {
            "ok": False,
            "error": "manifest_missing",
            "path": str(manifest_path),
        }
    # Resume: if already loaded same path+size, skip
    st = manifest_path.stat()
    sig = f"{manifest_path}|{st.st_size}|{int(st.st_mtime)}"
    row = con.execute("SELECT value FROM meta WHERE key='cas_manifest_sig'").fetchone()
    if row and row[0] == sig:
        n = con.execute("SELECT count(*) FROM digests WHERE in_cas_manifest=1").fetchone()[0]
        con.close()
        return {
            "ok": True,
            "skipped": True,
            "unique_digests": n,
            "manifest_path": str(manifest_path),
            "sig": sig,
        }

    con.execute("DELETE FROM digests")
    con.commit()
    rows_in = 0
    unique = 0
    with open(manifest_path, "r", encoding="utf-8", errors="replace") as f:
        batch: list[tuple] = []
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows_in += 1
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            sha = (obj.get("sha256") or "").lower()
            if len(sha) != 64:
                continue
            batch.append(
                (
                    sha,
                    1,
                    obj.get("logical_bytes"),
                    obj.get("stored_bytes"),
                    1 if obj.get("verified") else 0,
                )
            )
            if len(batch) >= 5000:
                con.executemany(
                    """
                    INSERT INTO digests(sha256, in_cas_manifest, manifest_logical_bytes,
                      manifest_stored_bytes, manifest_verified)
                    VALUES(?,?,?,?,?)
                    ON CONFLICT(sha256) DO UPDATE SET
                      in_cas_manifest=1,
                      manifest_logical_bytes=COALESCE(excluded.manifest_logical_bytes, digests.manifest_logical_bytes),
                      manifest_stored_bytes=COALESCE(excluded.manifest_stored_bytes, digests.manifest_stored_bytes),
                      manifest_verified=MAX(digests.manifest_verified, excluded.manifest_verified)
                    """,
                    batch,
                )
                con.commit()
                batch.clear()
            if progress_every and rows_in % progress_every == 0:
                unique = con.execute("SELECT count(*) FROM digests").fetchone()[0]
        if batch:
            con.executemany(
                """
                INSERT INTO digests(sha256, in_cas_manifest, manifest_logical_bytes,
                  manifest_stored_bytes, manifest_verified)
                VALUES(?,?,?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET
                  in_cas_manifest=1,
                  manifest_logical_bytes=COALESCE(excluded.manifest_logical_bytes, digests.manifest_logical_bytes),
                  manifest_stored_bytes=COALESCE(excluded.manifest_stored_bytes, digests.manifest_stored_bytes),
                  manifest_verified=MAX(digests.manifest_verified, excluded.manifest_verified)
                """,
                batch,
            )
            con.commit()
    unique = con.execute("SELECT count(*) FROM digests").fetchone()[0]
    con.execute(
        "INSERT OR REPLACE INTO meta(key,value) VALUES('cas_manifest_sig',?)",
        (sig,),
    )
    con.execute(
        "INSERT OR REPLACE INTO meta(key,value) VALUES('cas_manifest_loaded_at',?)",
        (_iso(),),
    )
    con.commit()
    con.close()
    return {
        "ok": True,
        "skipped": False,
        "manifest_path": str(manifest_path),
        "rows_in": rows_in,
        "unique_digests": unique,
        "elapsed_s": round(time.monotonic() - t0, 3),
        "sig": sig,
    }


def probe_blob_presence(
    digest: str,
    *,
    live_root: Path | None = None,
    archive_root: Path | None = None,
) -> dict[str, Any]:
    """O(1) filesystem presence for live + archive CAS roots."""
    live_root = live_root or LIVE_BLOBS_DEFAULT
    archive_root = archive_root or ARCHIVE_BLOBS
    out: dict[str, Any] = {"sha256": digest, "locations": {}}
    for name, root in (("live", live_root), ("archive", archive_root)):
        if root is None or not Path(root).exists():
            out["locations"][name] = {
                "exists_file": False,
                "encoding": None,
                "path": None,
                "root_missing": True,
            }
            continue
        paths = blob_paths(digest, absolute_blob_root=Path(root))
        hit = None
        enc = None
        for e in ("gzip", "identity"):
            if paths[e].is_file():
                hit = str(paths[e])
                enc = e
                break
        out["locations"][name] = {
            "exists_file": hit is not None,
            "encoding": enc,
            "path": hit,
            "root_missing": False,
        }
    out["any_present"] = any(v.get("exists_file") for v in out["locations"].values())
    # Same volume D: for both → not independent
    out["independent_failure_domains"] = 0
    if out["locations"].get("live", {}).get("exists_file") or out["locations"].get(
        "archive", {}
    ).get("exists_file"):
        # live and archive both on D: → one domain for volume failure
        out["independent_failure_domains"] = 1
        out["independent_backup_note"] = (
            "Live CAS and archive CAS both on D: — not independent failure domains"
        )
    return out


def verify_reconstruction(
    digest: str,
    *,
    expected_body: bytes | None = None,
    location_preference: tuple[str, ...] = ("archive", "live"),
    live_root: Path | None = None,
    archive_root: Path | None = None,
) -> dict[str, Any]:
    """Read blob and confirm sha256 of reconstructed logical bytes."""
    import hashlib

    live_root = live_root or LIVE_BLOBS_DEFAULT
    archive_root = archive_root or ARCHIVE_BLOBS
    roots = {"live": live_root, "archive": archive_root}
    result: dict[str, Any] = {
        "sha256": digest,
        "digest_equal": False,
        "location": None,
        "error": None,
    }
    for loc in location_preference:
        root = roots.get(loc)
        if root is None or not Path(root).exists():
            continue
        try:
            data = read_blob(digest, absolute_blob_root=Path(root))
        except Exception as e:
            result["error"] = f"{loc}:{e}"[:300]
            continue
        got = hashlib.sha256(data).hexdigest()
        result["location"] = loc
        result["reconstructed_sha256"] = got
        result["reconstructed_bytes"] = len(data)
        result["digest_equal"] = got == digest.lower()
        if expected_body is not None:
            result["matches_source_bytes"] = data == expected_body
            result["digest_equal"] = result["digest_equal"] and (data == expected_body)
        if result["digest_equal"]:
            result["error"] = None
            return result
    return result


def iter_manifest_digests(db_path: Path) -> Iterator[str]:
    con = _connect(db_path)
    try:
        for (sha,) in con.execute("SELECT sha256 FROM digests WHERE in_cas_manifest=1"):
            yield sha
    finally:
        con.close()


def digest_in_manifest(db_path: Path, digest: str) -> bool:
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT 1 FROM digests WHERE sha256=? AND in_cas_manifest=1",
            (digest.lower(),),
        ).fetchone()
        return row is not None
    finally:
        con.close()


def load_manifest_digest_set(db_path: Path) -> set[str]:
    """Load unique manifest digests into memory once for census probes."""
    con = _connect(db_path)
    try:
        return {
            r[0]
            for r in con.execute(
                "SELECT sha256 FROM digests WHERE in_cas_manifest=1"
            )
        }
    finally:
        con.close()
