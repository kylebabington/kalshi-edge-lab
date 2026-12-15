"""raw_capture_v2 body payload sampling and three preservation approaches.

Approach A — exact-byte (CAS/archive digest check + optional gzip bench)
Approach B — lossless informational conversion attempt
Approach C — research-specific field extraction to Parquet

Never deletes or relocates source bodies.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT
from research.storage.analytical_auth import (
    DUCKDB_MEMORY,
    DUCKDB_THREADS,
    MAX_SAMPLE_LOGICAL_BYTES,
    AnalyticalSession,
)
from research.storage.intent import StorageIntent
from research.storage.resolve import resolve_write

from .measure import file_sizes, free_bytes, tree_bytes
from .sample import iter_files, sha256_file, stratified_sample


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _detect_payload(raw: bytes) -> dict[str, Any]:
    info: dict[str, Any] = {
        "byte_len": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "kind": "opaque",
        "content_type_guess": None,
        "parseable_json": False,
        "top_level_type": None,
        "top_keys": None,
        "nested_notes": [],
    }
    if not raw:
        info["kind"] = "empty"
        return info
    head = raw[:64]
    if head.startswith(b"{") or head.startswith(b"["):
        try:
            text = raw.decode("utf-8")
            obj = json.loads(text)
            info["parseable_json"] = True
            info["kind"] = "json"
            info["content_type_guess"] = "application/json"
            info["top_level_type"] = type(obj).__name__
            if isinstance(obj, dict):
                info["top_keys"] = sorted(obj.keys())[:40]
                info["nested_notes"] = _nested_summary(obj)
            elif isinstance(obj, list):
                info["list_len"] = len(obj)
                if obj and isinstance(obj[0], dict):
                    info["top_keys"] = sorted(obj[0].keys())[:40]
                    info["nested_notes"] = [f"list_of_objects n={len(obj)}"]
        except Exception as e:
            info["kind"] = "text_or_json_like"
            info["parse_error"] = str(e)[:200]
    elif head.startswith(b"\x1f\x8b"):
        info["kind"] = "gzip"
        info["content_type_guess"] = "application/gzip"
    elif b"<html" in raw[:500].lower() or b"<!doctype" in raw[:500].lower():
        info["kind"] = "html"
        info["content_type_guess"] = "text/html"
    elif head.startswith(b"\x89PNG"):
        info["kind"] = "png"
    else:
        # Try utf-8 text
        try:
            raw.decode("utf-8")
            info["kind"] = "text"
            info["content_type_guess"] = "text/plain"
        except UnicodeDecodeError:
            info["kind"] = "binary"
    return info


def _nested_summary(obj: dict, *, depth: int = 0) -> list[str]:
    notes = []
    if depth > 2:
        return notes
    for k, v in list(obj.items())[:30]:
        if isinstance(v, list):
            notes.append(f"{k}:list(len={len(v)})")
        elif isinstance(v, dict):
            notes.append(f"{k}:object(keys={len(v)})")
            notes.extend(_nested_summary(v, depth=depth + 1)[:5])
    return notes[:25]


def _find_cas_blob(digest: str, *, repo_root: Path) -> list[dict[str, Any]]:
    """Locate possible CAS/archive copies by digest path convention."""
    found = []
    prefixes = [
        repo_root / "data" / "cache" / "sports" / "evidence_blobs_v1",
        repo_root / "data" / "cache" / "sports" / "evidence_blobs_v3_cas",
        Path(r"D:\kalshi-archive\sports\evidence_blobs_v1"),
        Path(r"D:\kalshi-edge-lab-data"),
    ]
    rel = Path("sha256") / digest[:2] / f"{digest}.gz"
    rel_plain = Path("sha256") / digest[:2] / digest
    for root in prefixes:
        for candidate in (root / rel, root / rel_plain):
            if candidate.is_file():
                found.append(
                    {
                        "path": str(candidate),
                        "exists": True,
                        "sizes": file_sizes(candidate),
                        "same_volume_as_live_archive": str(candidate).upper().startswith("D:"),
                    }
                )
        # Also search shallow for digest filename (bounded)
        if root.exists() and root.is_dir():
            try:
                matches = list(root.glob(f"**/sha256/{digest[:2]}/{digest}*"))
                for m in matches[:3]:
                    if any(f["path"] == str(m) for f in found):
                        continue
                    if m.is_file():
                        found.append(
                            {
                                "path": str(m),
                                "exists": True,
                                "sizes": file_sizes(m),
                                "same_volume_as_live_archive": str(m).upper().startswith("D:"),
                            }
                        )
            except OSError:
                pass
    return found


def _verify_digest_equality(body_path: Path, cas_path: Path, expected_sha: str) -> dict[str, Any]:
    raw = body_path.read_bytes()
    body_sha = hashlib.sha256(raw).hexdigest()
    result = {
        "body_sha256": body_sha,
        "expected_sha256": expected_sha,
        "body_matches_expected": body_sha == expected_sha or not expected_sha,
        "cas_path": str(cas_path),
    }
    try:
        if cas_path.name.endswith(".gz") or cas_path.suffix == ".gz":
            with gzip.open(cas_path, "rb") as f:
                cas_raw = f.read()
        else:
            cas_raw = cas_path.read_bytes()
        cas_sha = hashlib.sha256(cas_raw).hexdigest()
        result["cas_sha256"] = cas_sha
        result["digest_equal"] = cas_sha == body_sha
        result["cas_logical_bytes"] = len(cas_raw)
    except Exception as e:
        result["digest_equal"] = False
        result["error"] = str(e)[:300]
    return result


def analyze_and_convert_bodies(
    session: AnalyticalSession,
    *,
    source_root: Path | None = None,
    max_logical_bytes: int = min(MAX_SAMPLE_LOGICAL_BYTES, 64 * 1024**2),
    max_files: int = 40,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Sample body payloads and evaluate Approaches A/B/C."""
    t0 = time.monotonic()
    root = source_root or (repo_root / "data" / "cache" / "sports" / "raw_capture_v2")
    bodies = iter_files(root, suffixes=[".body"])
    selection = stratified_sample(
        bodies, max_logical_bytes=max_logical_bytes, max_files=max_files, seed=7
    )
    selected: list[Path] = selection["selected"]
    report: dict[str, Any] = {
        "schema": "kel_du1b_raw_body_assessment_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "source_root": str(root),
        "selection": {
            **{k: v for k, v in selection.items() if k != "selected"},
            "selected": [str(p) for p in selected],
        },
        "samples": [],
        "approach_a": {"name": "exact_byte_preservation", "results": []},
        "approach_b": {"name": "lossless_informational", "results": []},
        "approach_c": {"name": "research_extraction", "results": []},
        "aggregate": {},
        "deletion_authorized": False,
    }

    src_logical = 0
    src_alloc = 0
    approach_a_verified = 0
    approach_b_ok = 0
    approach_c_rows: list[dict[str, Any]] = []

    for body_path in selected:
        info = file_sizes(body_path)
        src_logical += int(info["logical_bytes"])
        src_alloc += int(info["effective_physical_bytes"])
        meta_path = Path(str(body_path) + ".meta.json")
        if not meta_path.exists():
            # convention: foo.body -> foo.meta.json (stem)
            alt = body_path.with_suffix(".meta.json")
            # raw files are often name.body with sibling name.meta.json
            meta_path = Path(str(body_path)[:-5] + ".meta.json") if str(body_path).endswith(".body") else alt

        meta = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}

        raw = body_path.read_bytes()
        payload = _detect_payload(raw)
        expected_sha = str(meta.get("sha256") or "")
        sample = {
            "body_path": str(body_path),
            "meta_path": str(meta_path) if meta_path.exists() else None,
            "sizes": info,
            "meta_sha256": expected_sha or None,
            "payload": payload,
            "url": meta.get("url"),
            "content_type": meta.get("content_type"),
            "storage": meta.get("storage"),
        }
        report["samples"].append(sample)

        # --- Approach A ---
        digest = payload["sha256"]
        cas_hits = _find_cas_blob(digest, repo_root=repo_root)
        a_entry: dict[str, Any] = {
            "body_path": str(body_path),
            "digest": digest,
            "cas_candidates": cas_hits,
            "exact_byte_elsewhere": False,
            "independent_backup": False,
            "gzip_benchmark": None,
        }
        for hit in cas_hits:
            ver = _verify_digest_equality(body_path, Path(hit["path"]), expected_sha or digest)
            a_entry.setdefault("verifications", []).append(ver)
            if ver.get("digest_equal"):
                a_entry["exact_byte_elsewhere"] = True
                approach_a_verified += 1
                # same-volume D: archive is NOT independent backup
                a_entry["independent_backup"] = False
                a_entry["note"] = (
                    "CAS/archive digest match found; same-volume D: copy is not an independent backup"
                )
                break
        # Small exact-byte compression benchmark using gzip (existing mechanism)
        t_gz = time.monotonic()
        gz = gzip.compress(raw, compresslevel=6)
        a_entry["gzip_benchmark"] = {
            "raw_bytes": len(raw),
            "gzip_bytes": len(gz),
            "ratio": round(len(raw) / max(len(gz), 1), 4),
            "seconds": round(time.monotonic() - t_gz, 4),
            "note": "benchmark only; not writing a parallel archive",
        }
        report["approach_a"]["results"].append(a_entry)

        # --- Approach B ---
        b_entry: dict[str, Any] = {
            "body_path": str(body_path),
            "lossless_feasible": False,
            "reason": None,
        }
        if payload["parseable_json"]:
            # Round-trip JSON: parse + dump sorted may change whitespace/key order
            # True lossless of *information* if re-parse equals; serialization may differ.
            try:
                obj = json.loads(raw.decode("utf-8"))
                rt = json.loads(json.dumps(obj, sort_keys=True))
                b_entry["lossless_feasible"] = rt == obj or json.loads(raw.decode("utf-8")) == rt
                b_entry["reason"] = (
                    "JSON informational round-trip OK; original whitespace/key-order "
                    "not preserved (not exact-byte). Nested relationships retained in object model."
                )
                b_entry["equivalence"] = "lossless_informational" if b_entry["lossless_feasible"] else "reduced"
                if b_entry["lossless_feasible"]:
                    approach_b_ok += 1
            except Exception as e:
                b_entry["reason"] = f"json_roundtrip_failed: {e}"
        else:
            b_entry["reason"] = (
                f"payload kind={payload['kind']} is not a structured JSON object; "
                "lossless informational Parquet conversion not claimed"
            )
            b_entry["equivalence"] = "not_applicable"
        report["approach_b"]["results"].append(b_entry)

        # --- Approach C: research extraction ---
        c_row = {
            "body_path": str(body_path),
            "body_sha256": digest,
            "meta_sha256": expected_sha or None,
            "url": meta.get("url"),
            "status": meta.get("status"),
            "content_type": meta.get("content_type") or payload.get("content_type_guess"),
            "payload_kind": payload["kind"],
            "logical_bytes": info["logical_bytes"],
            "allocated_bytes": info["effective_physical_bytes"],
            "parseable_json": payload["parseable_json"],
            "top_keys_json": json.dumps(payload.get("top_keys"), sort_keys=True)
            if payload.get("top_keys")
            else None,
            "nested_notes_json": json.dumps(payload.get("nested_notes"), sort_keys=True)
            if payload.get("nested_notes")
            else None,
            "cas_exact_byte_found": a_entry["exact_byte_elsewhere"],
            "retrieved_at": meta.get("retrieved_at"),
            "excluded_fields_note": (
                "Approach C excludes raw payload bytes and most nested content; "
                "retains type/schema hints and provenance for research triage only"
            ),
            "source_content_hash": digest,
            "source_record_id": digest,
        }
        # Extract a few useful JSON fields when present
        if payload["parseable_json"]:
            try:
                obj = json.loads(raw.decode("utf-8"))
                if isinstance(obj, dict):
                    for key in ("id", "uid", "type", "name", "league", "sport", "events", "items"):
                        if key in obj:
                            val = obj[key]
                            if isinstance(val, (str, int, float, bool)) or val is None:
                                c_row[f"field_{key}"] = val
                            elif isinstance(val, list):
                                c_row[f"field_{key}_count"] = len(val)
                elif isinstance(obj, list):
                    c_row["field_list_len"] = len(obj)
            except Exception:
                pass
        approach_c_rows.append(c_row)

    # Publish Approach C parquet if any rows
    published = None
    if approach_c_rows:
        resolve_write(
            StorageIntent.ANALYTICAL_WRITE,
            "parquet/raw_capture_v2_body_extract",
            roots=session.roots,
            cfg=session.cfg,
            estimated_bytes=2 * 1024**2,
        )
        try:
            import duckdb

            staging = session.pilot.staging_root / "raw_bodies"
            staging.mkdir(parents=True, exist_ok=True)
            jsonl = staging / "extract.jsonl"
            with open(jsonl, "w", encoding="utf-8") as f:
                for row in approach_c_rows:
                    f.write(json.dumps(row, sort_keys=True, default=str) + "\n")
            out_dir = session.pilot.parquet_root / "raw_capture_v2_body_extract"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_pq = out_dir / "body_extract.parquet"
            spill = session.pilot.scratch_root / "duckdb_spill" / "bodies"
            spill.mkdir(parents=True, exist_ok=True)
            con = duckdb.connect(":memory:")
            con.execute(f"SET memory_limit='{DUCKDB_MEMORY}'")
            con.execute(f"SET threads={DUCKDB_THREADS}")
            con.execute(f"SET temp_directory='{spill.as_posix()}'")
            con.execute("SET max_temp_directory_size='512MiB'")
            con.execute(
                f"""
                COPY (SELECT * FROM read_json_auto('{jsonl.as_posix()}'))
                TO '{out_pq.as_posix()}' (FORMAT PARQUET, COMPRESSION zstd)
                """
            )
            con.close()
            completion = {
                "schema": "kel_du1b_partition_completion_v1",
                "completed_at": _iso(),
                "parquet": str(out_pq),
                "validation_status": "PARTIAL",
                "equivalence": "explicit_lossy_reduction",
            }
            (out_dir / "_SUCCESS.json").write_text(
                json.dumps(completion, indent=2) + "\n", encoding="utf-8"
            )
            published = str(out_pq)
            jsonl.unlink(missing_ok=True)
        except Exception as e:
            report["approach_c"]["publish_error"] = str(e)

    report["approach_c"]["published_path"] = published
    report["approach_c"]["row_count"] = len(approach_c_rows)
    report["approach_c"]["equivalence"] = "explicit_lossy_reduction"
    report["approach_c"]["excluded"] = [
        "raw payload bytes",
        "full nested JSON documents",
        "HTML/binary content",
    ]

    out_bytes = tree_bytes(session.pilot.parquet_root / "raw_capture_v2_body_extract") if published else 0
    report["aggregate"] = {
        "source_file_count": len(selected),
        "source_logical_bytes": src_logical,
        "source_allocated_bytes": src_alloc,
        "approach_a_exact_byte_verified_count": approach_a_verified,
        "approach_a_fraction": round(approach_a_verified / max(len(selected), 1), 4),
        "approach_b_lossless_json_count": approach_b_ok,
        "approach_c_extracted_rows": len(approach_c_rows),
        "approach_c_output_bytes": out_bytes,
        "potential_gross_c_recovery_if_all_sample_retired_bytes": src_alloc,
        "note": (
            "Hash presence alone does not replace source bytes. "
            "Retirement requires separate authorization and independent backup policy."
        ),
        "duration_s": round(time.monotonic() - t0, 3),
        "free_space": {"c": free_bytes("C"), "d": free_bytes("D")},
    }
    report["finished_at"] = _iso()

    # Tier guidance from sample evidence (not blanket)
    report["tier_guidance"] = {
        "bodies_with_verified_cas_copy": {
            "suggested_tier_if_policy_accepts_cas_as_evidence": "TIER_1_satisfied_by_CAS_copy",
            "retirement_blocker": "authorized_to_delete_bodies_now=false; independent backup missing",
        },
        "bodies_without_cas_copy": {
            "suggested_tier": "TIER_1_EXACT_EVIDENCE",
            "reason": "no verified duplicate of original bytes found in sample check",
        },
        "json_bodies_informational": {
            "suggested_tier_for_extract": "TIER_2_LOSSLESS_INFORMATION or TIER_3_RESEARCH_VALUE",
            "depends_on": "frozen replay / sha256 pin requirements per market",
        },
    }
    return report
