"""Deterministic source-to-output validation for DU-1B partitions.

RESEARCH_ONLY / NO_BET. Validation never authorizes deletion.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .sample import load_json, sha256_file


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def validate_parquet_against_sources(
    *,
    parquet_path: Path,
    source_files: list[Path],
    candidate_id: str,
    expected_equivalence: str,
    id_field: str = "source_content_hash",
) -> dict[str, Any]:
    """Compare published parquet to source files (DuckDB)."""
    report: dict[str, Any] = {
        "schema": "kel_du1b_equivalence_validation_v1",
        "research_only": True,
        "no_bet": True,
        "candidate_id": candidate_id,
        "parquet_path": str(parquet_path),
        "expected_equivalence": expected_equivalence,
        "validated_at": _iso(),
        "checks": {},
        "status": "FAIL",
        "deletion_authorized": False,
        "classes": {
            "exact_byte_reproducibility": "FAIL",
            "lossless_informational_equivalence": "NOT_CLAIMED",
            "analytical_equivalence": "FAIL",
            "explicit_lossy_reduction": "N/A",
        },
    }
    if not parquet_path.is_file():
        report["error"] = "parquet_missing"
        return report
    success = parquet_path.parent / "_SUCCESS.json"
    if not success.is_file():
        report["error"] = "incomplete_partition_no_success_marker"
        report["status"] = "FAIL"
        return report

    try:
        import duckdb
    except ImportError:
        report["error"] = "duckdb_not_installed"
        return report

    con = duckdb.connect(":memory:")
    try:
        con.execute(f"SET memory_limit='1GB'")
        con.execute(f"SET threads=2")
        n_out = con.execute(
            f"SELECT count(*) FROM read_parquet('{parquet_path.as_posix()}')"
        ).fetchone()[0]
        cols = [
            r[0]
            for r in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{parquet_path.as_posix()}')"
            ).fetchall()
        ]
        ids = [
            r[0]
            for r in con.execute(
                f"SELECT {id_field} FROM read_parquet('{parquet_path.as_posix()}')"
            ).fetchall()
        ]
        null_counts = {}
        for c in cols:
            try:
                null_counts[c] = con.execute(
                    f"SELECT count(*) FILTER (WHERE {c} IS NULL) "
                    f"FROM read_parquet('{parquet_path.as_posix()}')"
                ).fetchone()[0]
            except Exception:
                null_counts[c] = None
    finally:
        con.close()

    # Source hashes
    source_hashes = []
    for p in source_files:
        try:
            source_hashes.append(sha256_file(p))
        except OSError:
            continue

    checks = {
        "completion_marker_present": success.is_file(),
        "output_row_count": int(n_out),
        "source_file_count": len(source_files),
        "source_hash_count": len(source_hashes),
        "columns": cols,
        "null_counts": null_counts,
        "stable_id_field_present": id_field in cols,
        "source_path_present": "source_path" in cols,
        "source_content_hash_present": "source_content_hash" in cols,
        "duplicate_output_ids": int(n_out) - len(set(ids)),
        "all_source_hashes_referenced": None,
        "timestamp_fields_present": [
            c for c in cols if any(x in c for x in ("_at", "_ts", "as_of", "cutoff"))
        ],
        "numeric_fields_sampled": {},
    }

    if "source_content_hash" in cols:
        missing = [h for h in source_hashes if h not in set(ids)]
        # candles expand rows — one hash may map to many rows
        if candidate_id == "candles":
            checks["all_source_hashes_referenced"] = all(
                any(i.startswith(h) or i == h for i in ids) or h in ids for h in source_hashes
            )
            checks["note"] = "candles expand one file to many rows"
        else:
            # For 1:1 file→row, each source hash should appear
            checks["all_source_hashes_referenced"] = len(missing) == 0
            checks["missing_source_hashes_count"] = len(missing)

    # Exact-byte: we never claim parquet == source bytes
    report["classes"]["exact_byte_reproducibility"] = "FAIL"
    report["classes"]["exact_byte_note"] = (
        "Parquet is not exact-byte identical to source JSON/body files"
    )

    analytical_ok = (
        checks["completion_marker_present"]
        and checks["stable_id_field_present"]
        and checks["source_path_present"]
        and checks["source_content_hash_present"]
        and int(n_out) > 0
    )
    if candidate_id != "candles":
        analytical_ok = analytical_ok and (
            checks.get("all_source_hashes_referenced") in (True, None)
            or int(n_out) == len(source_files)
        )

    report["classes"]["analytical_equivalence"] = "PASS" if analytical_ok else "PARTIAL"
    if expected_equivalence == "explicit_lossy_reduction":
        report["classes"]["explicit_lossy_reduction"] = "PASS" if int(n_out) > 0 else "FAIL"
        report["classes"]["analytical_equivalence"] = "PARTIAL"
        report["classes"]["lossless_informational_equivalence"] = "FAIL"

    # Spot-check a few source JSON fields when 1:1
    spot = []
    if source_files and candidate_id.startswith("scores"):
        for p in source_files[:5]:
            try:
                obj = load_json(p)
                spot.append(
                    {
                        "path": str(p),
                        "ticker": obj.get("ticker"),
                        "score_sha256": obj.get("score_sha256"),
                    }
                )
            except Exception as e:
                spot.append({"path": str(p), "error": str(e)})
    checks["spot_source_fields"] = spot
    report["checks"] = checks

    if analytical_ok and expected_equivalence == "analytical_equivalence":
        report["status"] = "PASS"
    elif int(n_out) > 0:
        report["status"] = "PARTIAL"
    else:
        report["status"] = "FAIL"

    report["note"] = (
        "A PASS for analytical equivalence is not a PASS for exact-byte reproducibility "
        "and does not authorize source deletion."
    )
    return report
