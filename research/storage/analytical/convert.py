"""C:→D: bounded conversion to Parquet via DuckDB.

Reads sources in place. Writes only under the analytical pilot namespace.
Never modifies or deletes source files.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from research.storage.analytical_auth import (
    DUCKDB_MEMORY,
    DUCKDB_THREADS,
    MAX_SAMPLE_LOGICAL_BYTES,
    AnalyticalSession,
)
from research.storage.intent import StorageIntent
from research.storage.resolve import resolve_write
from research.storage.temp import TEMP_DUCKDB_SPILL, scoped_temp_env, temporary_directory
from research.storage.workspace import (
    WorkspaceRequest,
    admit_workspace,
    release_reservation,
)

from .measure import allocated_bytes, file_sizes, free_bytes, tree_bytes
from .sample import iter_files, load_json, sha256_file, stratified_sample


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


@dataclass
class ConversionResult:
    candidate_id: str
    status: str  # PASS | PARTIAL | FAIL | SKIPPED | BLOCKED
    dataset: str
    published_path: str | None = None
    manifest_path: str | None = None
    validation_path: str | None = None
    benchmark: dict[str, Any] = field(default_factory=dict)
    selection: dict[str, Any] = field(default_factory=dict)
    equivalence: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "status": self.status,
            "dataset": self.dataset,
            "published_path": self.published_path,
            "manifest_path": self.manifest_path,
            "validation_path": self.validation_path,
            "benchmark": self.benchmark,
            "selection": {
                k: ([str(x) for x in v] if k == "selected" and isinstance(v, list) else v)
                for k, v in self.selection.items()
            },
            "equivalence": self.equivalence,
            "notes": self.notes,
            "error": self.error,
        }


def _require_duckdb():
    try:
        import duckdb  # noqa: F401
    except ImportError as e:
        raise RuntimeError(
            "duckdb_not_installed: install into project .venv before conversion"
        ) from e
    import duckdb

    return duckdb


def _flatten_score_v3(obj: dict, *, source_path: Path, content_hash: str) -> dict[str, Any]:
    settlement = obj.get("settlement") if isinstance(obj.get("settlement"), dict) else {}
    market = obj.get("market") if isinstance(obj.get("market"), dict) else {}
    return {
        "schema_version": obj.get("schema"),
        "protocol": obj.get("protocol"),
        "ticker": obj.get("ticker"),
        "competition": obj.get("competition"),
        "cluster": obj.get("cluster"),
        "status": obj.get("status"),
        "state": obj.get("state"),
        "detail": obj.get("detail"),
        "label": obj.get("label"),
        "model_p": obj.get("model_p"),
        "prediction_rel": obj.get("prediction_rel"),
        "prediction_sha256": obj.get("prediction_sha256"),
        "evidence_sha256": obj.get("evidence_sha256"),
        "settlement_run_id": obj.get("settlement_run_id"),
        "score_sha256": obj.get("score_sha256"),
        "written_at": obj.get("written_at"),
        "market_json": json.dumps(market, sort_keys=True) if market else None,
        "labels_json": json.dumps(obj.get("labels"), sort_keys=True)
        if obj.get("labels") is not None
        else None,
        "settlement_evidence_json": json.dumps(obj.get("settlement_evidence"), sort_keys=True)
        if obj.get("settlement_evidence") is not None
        else None,
        "research_only": obj.get("research_only"),
        "no_bet": obj.get("no_bet"),
        "source_path": str(source_path),
        "source_content_hash": content_hash,
        "source_record_id": obj.get("score_sha256") or content_hash,
    }


def _flatten_score_v2(obj: dict, *, source_path: Path, content_hash: str) -> dict[str, Any]:
    settlement = obj.get("settlement") if isinstance(obj.get("settlement"), dict) else {}
    candidates = obj.get("candidates") if isinstance(obj.get("candidates"), dict) else {}
    market_p = None
    blend_p = None
    for name, key in (("market", "market_p"), ("blend", "blend_p"), ("calibrated", "calibrated_p")):
        c = candidates.get(name)
        if isinstance(c, dict) and "p" in c:
            if name == "market":
                market_p = c.get("p")
            elif name == "blend":
                blend_p = c.get("p")
    return {
        "schema_version": obj.get("schema"),
        "protocol": obj.get("protocol"),
        "source_protocol": obj.get("source_protocol"),
        "ticker": obj.get("ticker"),
        "series": obj.get("series"),
        "competition": obj.get("competition"),
        "sport": obj.get("sport"),
        "cluster": obj.get("cluster"),
        "event_key": obj.get("event_key"),
        "family": obj.get("family"),
        "cohort": obj.get("cohort"),
        "side": obj.get("side"),
        "strike": obj.get("strike"),
        "horizon_minutes": obj.get("horizon_minutes"),
        "scheduled_cutoff": obj.get("scheduled_cutoff"),
        "prediction_as_of": obj.get("prediction_as_of"),
        "y": obj.get("y"),
        "market_p": market_p,
        "blend_p": blend_p,
        "candidates_json": json.dumps(candidates, sort_keys=True) if candidates else None,
        "settlement_state": settlement.get("state"),
        "settlement_detail": settlement.get("detail"),
        "settlement_market_json": json.dumps(settlement.get("market"), sort_keys=True)
        if settlement.get("market") is not None
        else None,
        "source_record": obj.get("source_record"),
        "source_record_sha256": obj.get("source_record_sha256"),
        "source_run_id": obj.get("source_run_id"),
        "settlement_run_id": obj.get("settlement_run_id"),
        "settlement_evidence_json": json.dumps(obj.get("settlement_evidence"), sort_keys=True)
        if obj.get("settlement_evidence") is not None
        else None,
        "scored_at": obj.get("scored_at"),
        "score_sha256": obj.get("score_sha256"),
        "research_only": obj.get("research_only"),
        "no_bet": obj.get("no_bet"),
        "source_path": str(source_path),
        "source_content_hash": content_hash,
        "source_record_id": obj.get("score_sha256") or content_hash,
    }


def _flatten_capture_record(obj: dict, *, source_path: Path, content_hash: str) -> dict[str, Any]:
    evidence = obj.get("evidence") if isinstance(obj.get("evidence"), list) else []
    contracts = obj.get("contracts") if isinstance(obj.get("contracts"), list) else []
    return {
        "schema_version": obj.get("schema") or obj.get("protocol"),
        "protocol": obj.get("protocol"),
        "status": obj.get("status"),
        "mode": obj.get("mode"),
        "run_id": obj.get("run_id"),
        "record_sha256": obj.get("record_sha256"),
        "prediction_as_of": obj.get("prediction_as_of"),
        "scheduled_cutoff": obj.get("scheduled_cutoff"),
        "competition": obj.get("competition"),
        "cluster": obj.get("cluster") or obj.get("event_key"),
        "contract_count": len(contracts),
        "evidence_count": len(evidence),
        "contracts_json": json.dumps(contracts, sort_keys=True) if contracts else None,
        "evidence_json": json.dumps(evidence, sort_keys=True) if evidence else None,
        "source_path": str(source_path),
        "source_content_hash": content_hash,
        "source_record_id": obj.get("record_sha256") or content_hash,
    }


def _flatten_meta(obj: dict, *, source_path: Path, content_hash: str) -> dict[str, Any]:
    storage = obj.get("storage") if isinstance(obj.get("storage"), dict) else {}
    return {
        "url": obj.get("url"),
        "status": obj.get("status"),
        "bytes": obj.get("bytes"),
        "content_type": obj.get("content_type"),
        "sha256": obj.get("sha256"),
        "retrieved_at": obj.get("retrieved_at"),
        "elapsed_s": obj.get("elapsed_s"),
        "params_json": json.dumps(obj.get("params"), sort_keys=True)
        if obj.get("params") is not None
        else None,
        "attempts": obj.get("attempts"),
        "storage_schema": storage.get("schema"),
        "storage_blob_relpath": storage.get("blob_relpath"),
        "storage_encoding": storage.get("encoding"),
        "storage_location": storage.get("location"),
        "storage_logical_bytes": storage.get("logical_bytes"),
        "storage_stored_bytes": storage.get("stored_bytes"),
        "storage_deduped": storage.get("deduped"),
        "storage_sha256": storage.get("sha256"),
        "migration_json": json.dumps(obj.get("migration"), sort_keys=True)
        if obj.get("migration") is not None
        else None,
        "source_path": str(source_path),
        "source_content_hash": content_hash,
        "source_record_id": obj.get("sha256") or content_hash,
    }


def _flatten_candle_rows(obj: dict, *, source_path: Path, content_hash: str) -> list[dict[str, Any]]:
    rows = []
    sticks = obj.get("candlesticks") if isinstance(obj.get("candlesticks"), list) else []
    for i, c in enumerate(sticks):
        if not isinstance(c, dict):
            continue
        price = c.get("price") if isinstance(c.get("price"), dict) else {}
        yes_bid = c.get("yes_bid") if isinstance(c.get("yes_bid"), dict) else {}
        yes_ask = c.get("yes_ask") if isinstance(c.get("yes_ask"), dict) else {}
        rows.append(
            {
                "ticker": obj.get("ticker"),
                "series_ticker": obj.get("series_ticker"),
                "period_interval": obj.get("period_interval"),
                "use_historical": obj.get("use_historical"),
                "downloaded_at": obj.get("downloaded_at"),
                "start_ts": obj.get("start_ts"),
                "end_ts": obj.get("end_ts"),
                "candle_index": i,
                "end_period_ts": c.get("end_period_ts"),
                "open_interest": c.get("open_interest"),
                "volume": c.get("volume"),
                "price_open": price.get("open"),
                "price_high": price.get("high"),
                "price_low": price.get("low"),
                "price_close": price.get("close"),
                "price_mean": price.get("mean"),
                "yes_bid_close": yes_bid.get("close"),
                "yes_ask_close": yes_ask.get("close"),
                "spread_close": (
                    (yes_ask.get("close") - yes_bid.get("close"))
                    if isinstance(yes_ask.get("close"), (int, float))
                    and isinstance(yes_bid.get("close"), (int, float))
                    else None
                ),
                "source_path": str(source_path),
                "source_content_hash": content_hash,
                "source_record_id": f"{content_hash}:{i}",
            }
        )
    if not rows:
        rows.append(
            {
                "ticker": obj.get("ticker"),
                "series_ticker": obj.get("series_ticker"),
                "period_interval": obj.get("period_interval"),
                "use_historical": obj.get("use_historical"),
                "downloaded_at": obj.get("downloaded_at"),
                "start_ts": obj.get("start_ts"),
                "end_ts": obj.get("end_ts"),
                "candle_index": None,
                "end_period_ts": None,
                "open_interest": None,
                "volume": None,
                "price_open": None,
                "price_high": None,
                "price_low": None,
                "price_close": None,
                "price_mean": None,
                "yes_bid_close": None,
                "yes_ask_close": None,
                "spread_close": None,
                "source_path": str(source_path),
                "source_content_hash": content_hash,
                "source_record_id": content_hash,
            }
        )
    return rows


def _rows_to_parquet(
    rows: list[dict[str, Any]],
    *,
    staging_parquet: Path,
    spill_dir: Path,
    compression: str = "zstd",
) -> dict[str, Any]:
    duckdb = _require_duckdb()
    staging_parquet.parent.mkdir(parents=True, exist_ok=True)
    # Write JSONL then COPY — preserves types better than inventing DDL per schema
    jsonl = staging_parquet.with_suffix(".jsonl")
    with open(jsonl, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True, default=str) + "\n")

    con = duckdb.connect(database=":memory:")
    try:
        con.execute(f"SET memory_limit='{DUCKDB_MEMORY}'")
        con.execute(f"SET threads={DUCKDB_THREADS}")
        con.execute(f"SET temp_directory='{spill_dir.as_posix()}'")
        con.execute("SET max_temp_directory_size='1GiB'")
        # DuckDB read_json_auto
        con.execute(
            f"""
            COPY (
              SELECT * FROM read_json_auto('{jsonl.as_posix()}', ignore_errors=false)
            ) TO '{staging_parquet.as_posix()}' (FORMAT PARQUET, COMPRESSION {compression})
            """
        )
        count = con.execute(
            f"SELECT count(*) FROM read_parquet('{staging_parquet.as_posix()}')"
        ).fetchone()[0]
    finally:
        con.close()
        try:
            jsonl.unlink(missing_ok=True)
        except OSError:
            pass
    return {"row_count": int(count), "compression": compression}


def _publish_partition(
    staging_parquet: Path,
    *,
    published_dir: Path,
    completion_name: str = "_SUCCESS.json",
    validation: dict[str, Any],
    manifest: dict[str, Any],
) -> Path:
    """Publish with completion record (exFAT-safe: do not rely on rename alone)."""
    published_dir.mkdir(parents=True, exist_ok=True)
    dest = published_dir / staging_parquet.name
    # Copy then verify size; write completion last.
    data = staging_parquet.read_bytes()
    tmp = published_dir / (staging_parquet.name + ".partial")
    tmp.write_bytes(data)
    if tmp.stat().st_size != staging_parquet.stat().st_size:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("publish_size_mismatch")
    if dest.exists():
        dest.unlink()
    tmp.replace(dest)
    # Re-read verify
    if dest.stat().st_size != staging_parquet.stat().st_size:
        raise RuntimeError("publish_verify_failed")
    completion = {
        "schema": "kel_du1b_partition_completion_v1",
        "research_only": True,
        "no_bet": True,
        "completed_at": _iso(),
        "parquet": str(dest),
        "bytes": dest.stat().st_size,
        "validation_status": validation.get("status"),
        "manifest_id": manifest.get("manifest_id"),
    }
    comp_path = published_dir / completion_name
    comp_tmp = published_dir / (completion_name + ".partial")
    comp_tmp.write_text(json.dumps(completion, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    comp_tmp.replace(comp_path)
    return dest


def convert_json_files(
    session: AnalyticalSession,
    *,
    candidate_id: str,
    dataset: str,
    source_root: Path,
    suffixes: list[str],
    flatten_fn: Callable[..., list[dict[str, Any]] | dict[str, Any]],
    max_logical_bytes: int = MAX_SAMPLE_LOGICAL_BYTES,
    compression: str = "zstd",
    max_files: int | None = 400,
    equivalence_class: str = "analytical_equivalence",
) -> ConversionResult:
    """Generic JSON→Parquet conversion for one candidate class."""
    t0 = time.monotonic()
    before_c = free_bytes("C")
    before_d = free_bytes("D")
    notes: list[str] = []
    files = iter_files(source_root, suffixes=suffixes)
    selection = stratified_sample(
        files, max_logical_bytes=max_logical_bytes, max_files=max_files, seed=42
    )
    selected: list[Path] = selection["selected"]
    if not selected:
        return ConversionResult(
            candidate_id=candidate_id,
            status="SKIPPED",
            dataset=dataset,
            selection=selection,
            notes=["no files selected"],
            error="empty_sample",
        )

    src_logical = 0
    src_alloc = 0
    src_compressed = 0
    rows: list[dict[str, Any]] = []
    for p in selected:
        info = file_sizes(p)
        src_logical += int(info["logical_bytes"])
        src_alloc += int(info["effective_physical_bytes"])
        if info.get("ntfs_compressed"):
            src_compressed += 1
        try:
            obj = load_json(p)
            ch = sha256_file(p)
            flat = flatten_fn(obj, source_path=p, content_hash=ch)
            if isinstance(flat, list):
                rows.extend(flat)
            else:
                rows.append(flat)
        except Exception as e:
            notes.append(f"skip {p}: {e}")

    if not rows:
        return ConversionResult(
            candidate_id=candidate_id,
            status="FAIL",
            dataset=dataset,
            selection=selection,
            notes=notes,
            error="no_rows",
        )

    # Workspace admission
    est_out = max(len(json.dumps(rows[0])) * len(rows) // 3, 64 * 1024)
    reservation = admit_workspace(
        WorkspaceRequest(
            estimated_output_bytes=min(est_out, 256 * 1024**2),
            estimated_temp_bytes=min(est_out, 256 * 1024**2),
            safety_margin_bytes=16 * 1024**2,
            destination_root=session.pilot.pilot_root,
            operation=f"du1b:{candidate_id}",
            intent=StorageIntent.ANALYTICAL_WRITE,
        ),
        repo_root=session.roots.repo_root,
        cfg=session.cfg,
    )

    staging_dir = session.pilot.staging_root / candidate_id
    staging_dir.mkdir(parents=True, exist_ok=True)
    published_dir = session.pilot.parquet_root / dataset
    spill = session.pilot.scratch_root / "duckdb_spill" / candidate_id
    spill.mkdir(parents=True, exist_ok=True)

    # Resolve analytical write path (authorization check)
    resolve_write(
        StorageIntent.ANALYTICAL_WRITE,
        f"parquet/{dataset}",
        roots=session.roots,
        cfg=session.cfg,
        estimated_bytes=est_out,
    )

    staging_parquet = staging_dir / f"{dataset}.parquet"
    peak_mem = None
    try:
        with scoped_temp_env(spill):
            with temporary_directory(
                prefix=f"du1b-{candidate_id}-",
                temp_class=TEMP_DUCKDB_SPILL,
                roots=session.roots,
                cfg=session.cfg,
                estimated_bytes=8 * 1024**2,
            ) as td:
                write_meta = _rows_to_parquet(
                    rows,
                    staging_parquet=staging_parquet,
                    spill_dir=Path(td) if Path(td).exists() else spill,
                    compression=compression,
                )
        try:
            import resource  # noqa: F401 — not on Windows
        except ImportError:
            pass
        # Windows: best-effort via psutil if present; else skip
        try:
            import os

            import ctypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
            ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
            )
            peak_mem = int(pmc.PeakWorkingSetSize)
        except Exception:
            peak_mem = None

        out_info = file_sizes(staging_parquet)
        manifest = {
            "schema": "kel_du1b_conversion_manifest_v1",
            "research_only": True,
            "no_bet": True,
            "manifest_id": sha256_file(staging_parquet)[:16],
            "candidate_id": candidate_id,
            "dataset": dataset,
            "created_at": _iso(),
            "source_root": str(source_root),
            "source_files": [str(p) for p in selected],
            "source_file_count": len(selected),
            "source_logical_bytes": src_logical,
            "source_allocated_bytes": src_alloc,
            "source_ntfs_compressed_files": src_compressed,
            "converted_record_count": write_meta["row_count"],
            "source_record_count": len(selected)
            if candidate_id != "candles"
            else write_meta["row_count"],
            "compression": write_meta["compression"],
            "equivalence_class": equivalence_class,
            "output_sha256": sha256_file(staging_parquet),
            "notes": notes,
            "deletion_authorized": False,
        }
        # Lightweight validation embedded; full validator runs separately
        validation = {
            "status": "PASS" if write_meta["row_count"] == len(rows) else "PARTIAL",
            "source_files": len(selected),
            "rows_in": len(rows),
            "rows_out": write_meta["row_count"],
            "equivalence_class": equivalence_class,
        }
        published = _publish_partition(
            staging_parquet,
            published_dir=published_dir,
            validation=validation,
            manifest=manifest,
        )
        man_path = session.pilot.manifests_root / f"{candidate_id}_manifest.json"
        man_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        val_path = session.pilot.validation_root / f"{candidate_id}_validation.json"
        val_path.write_text(json.dumps(validation, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        out_alloc = int(out_info["effective_physical_bytes"])
        man_bytes = man_path.stat().st_size + val_path.stat().st_size
        peak_scratch = tree_bytes(session.pilot.scratch_root) + tree_bytes(staging_dir)
        elapsed = time.monotonic() - t0
        logical_ratio = (src_logical / max(out_info["logical_bytes"], 1)) if src_logical else None
        physical_ratio = (src_alloc / max(out_alloc, 1)) if src_alloc else None

        benchmark = {
            "source_logical_bytes": src_logical,
            "source_allocated_bytes": src_alloc,
            "source_file_count": len(selected),
            "source_record_count": len(selected),
            "source_ntfs_compressed_files": src_compressed,
            "converted_logical_bytes": out_info["logical_bytes"],
            "converted_allocated_bytes": out_alloc,
            "converted_record_count": write_meta["row_count"],
            "manifest_validation_overhead_bytes": man_bytes,
            "peak_temp_bytes_estimate": peak_scratch,
            "peak_process_memory_bytes": peak_mem,
            "conversion_duration_s": round(elapsed, 3),
            "compression_codec": compression,
            "logical_compression_ratio": round(logical_ratio, 4) if logical_ratio else None,
            "physical_compression_ratio": round(physical_ratio, 4) if physical_ratio else None,
            "potential_gross_c_recovery_if_retired_bytes": src_alloc,
            "additional_retained_d_bytes": out_alloc + man_bytes,
            "potential_net_combined_reduction_bytes": src_alloc - (out_alloc + man_bytes),
            "free_before": {"c": before_c, "d": before_d},
            "free_after": {"c": free_bytes("C"), "d": free_bytes("D")},
            "information_equivalence_class": equivalence_class,
            "deletion_authorized": False,
        }
        status = validation["status"]
        return ConversionResult(
            candidate_id=candidate_id,
            status=status,
            dataset=dataset,
            published_path=str(published),
            manifest_path=str(man_path),
            validation_path=str(val_path),
            benchmark=benchmark,
            selection=selection,
            equivalence=validation,
            notes=notes
            + [
                "Original source files were not modified or deleted",
                f"equivalence={equivalence_class} does not authorize retirement",
            ],
        )
    except Exception as e:
        return ConversionResult(
            candidate_id=candidate_id,
            status="FAIL",
            dataset=dataset,
            selection=selection,
            notes=notes,
            error=str(e),
        )
    finally:
        try:
            release_reservation(
                reservation.reservation_id,
                repo_root=session.roots.repo_root,
                cfg=session.cfg,
            )
        except Exception:
            pass
        # Cleanup staging parquet only (owned pilot artifact)
        try:
            if staging_parquet.exists():
                staging_parquet.unlink()
        except OSError:
            pass


# Convenience wrappers
def convert_scores_v3(session: AnalyticalSession, source_root: Path, **kw) -> ConversionResult:
    return convert_json_files(
        session,
        candidate_id="scores_v3",
        dataset="sports_scores_v3",
        source_root=source_root,
        suffixes=[".json"],
        flatten_fn=_flatten_score_v3,
        equivalence_class="analytical_equivalence",
        **kw,
    )


def convert_scores_v2(session: AnalyticalSession, source_root: Path, **kw) -> ConversionResult:
    return convert_json_files(
        session,
        candidate_id="scores_v2",
        dataset="sports_scores_v2",
        source_root=source_root,
        suffixes=[".json"],
        flatten_fn=_flatten_score_v2,
        equivalence_class="analytical_equivalence",
        **kw,
    )


def convert_capture_records(session: AnalyticalSession, source_root: Path, **kw) -> ConversionResult:
    return convert_json_files(
        session,
        candidate_id="capture_records",
        dataset="sports_capture_records",
        source_root=source_root,
        suffixes=[".json"],
        flatten_fn=_flatten_capture_record,
        equivalence_class="analytical_equivalence",
        **kw,
    )


def convert_raw_meta(session: AnalyticalSession, source_root: Path, **kw) -> ConversionResult:
    return convert_json_files(
        session,
        candidate_id="raw_capture_v2_meta",
        dataset="raw_capture_v2_meta",
        source_root=source_root,
        suffixes=[".meta.json"],
        flatten_fn=_flatten_meta,
        equivalence_class="analytical_equivalence",
        **kw,
    )


def convert_candles(session: AnalyticalSession, source_root: Path, **kw) -> ConversionResult:
    return convert_json_files(
        session,
        candidate_id="candles",
        dataset="candles",
        source_root=source_root,
        suffixes=[".json"],
        flatten_fn=_flatten_candle_rows,
        equivalence_class="analytical_equivalence",
        **kw,
    )
