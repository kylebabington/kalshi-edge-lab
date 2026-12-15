"""Research utility queries against published DU-1B Parquet.

Only queries published partitions with _SUCCESS.json markers.
Does not merge v2 and v3 cohorts. RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _published_parquet(dataset_dir: Path) -> Path | None:
    if not dataset_dir.is_dir():
        return None
    if not (dataset_dir / "_SUCCESS.json").is_file():
        return None
    for p in dataset_dir.glob("*.parquet"):
        return p
    return None


def run_research_queries(pilot_parquet_root: Path) -> dict[str, Any]:
    report: dict[str, Any] = {
        "schema": "kel_du1b_research_queries_v1",
        "research_only": True,
        "no_bet": True,
        "executed_at": _iso(),
        "scope": "sample_level_only",
        "note": (
            "Results reflect converted pilot samples, not population-wide findings. "
            "No profitable edge claimed. v2 and v3 cohorts are not merged."
        ),
        "datasets": {},
        "queries": [],
        "limitations": [],
    }
    try:
        import duckdb
    except ImportError:
        report["error"] = "duckdb_not_installed"
        return report

    con = duckdb.connect(":memory:")
    con.execute("SET memory_limit='1GB'")
    con.execute("SET threads=2")

    datasets = {
        "sports_scores_v3": pilot_parquet_root / "sports_scores_v3",
        "sports_scores_v2": pilot_parquet_root / "sports_scores_v2",
        "sports_capture_records": pilot_parquet_root / "sports_capture_records",
        "raw_capture_v2_meta": pilot_parquet_root / "raw_capture_v2_meta",
        "raw_capture_v2_body_extract": pilot_parquet_root / "raw_capture_v2_body_extract",
        "candles": pilot_parquet_root / "candles",
    }

    registered = {}
    for name, d in datasets.items():
        pq = _published_parquet(d)
        report["datasets"][name] = {"path": None if pq is None else str(pq), "published": pq is not None}
        if pq is not None:
            view = f"v_{name}"
            con.execute(
                f"CREATE VIEW {view} AS SELECT * FROM read_parquet('{pq.as_posix()}')"
            )
            registered[name] = view

    def q(title: str, sql: str, *, requires: list[str]) -> None:
        missing = [r for r in requires if r not in registered]
        if missing:
            report["queries"].append(
                {
                    "title": title,
                    "status": "UNAVAILABLE",
                    "requires": requires,
                    "missing": missing,
                    "limitation": "required published dataset not available in pilot",
                }
            )
            return
        try:
            rows = con.execute(sql).fetchall()
            cols = [d[0] for d in con.description]
            report["queries"].append(
                {
                    "title": title,
                    "status": "OK",
                    "columns": cols,
                    "rows": [list(r) for r in rows[:50]],
                    "row_count": len(rows),
                    "sample_level": True,
                }
            )
        except Exception as e:
            report["queries"].append(
                {"title": title, "status": "ERROR", "error": str(e)[:400]}
            )

    if "sports_scores_v3" in registered:
        v = registered["sports_scores_v3"]
        q(
            "v3 unique markets (tickers) and competitions",
            f"SELECT competition, count(DISTINCT ticker) AS markets, count(*) AS rows "
            f"FROM {v} GROUP BY 1 ORDER BY rows DESC",
            requires=["sports_scores_v3"],
        )
        q(
            "v3 score availability / settlement-ish status",
            f"SELECT status, state, count(*) FROM {v} GROUP BY 1,2 ORDER BY 3 DESC",
            requires=["sports_scores_v3"],
        )
        q(
            "v3 model_p distribution (buckets)",
            f"SELECT floor(TRY_CAST(model_p AS DOUBLE)*10)/10 AS bucket, count(*) FROM {v} "
            f"WHERE TRY_CAST(model_p AS DOUBLE) IS NOT NULL GROUP BY 1 ORDER BY 1",
            requires=["sports_scores_v3"],
        )
        q(
            "v3 missing model_p / label counts",
            f"SELECT count(*) AS n, "
            f"sum(CASE WHEN model_p IS NULL THEN 1 ELSE 0 END) AS missing_model_p, "
            f"sum(CASE WHEN label IS NULL THEN 1 ELSE 0 END) AS missing_label "
            f"FROM {v}",
            requires=["sports_scores_v3"],
        )
        q(
            "v3 duplicate source_content_hash",
            f"SELECT source_content_hash, count(*) c FROM {v} "
            f"GROUP BY 1 HAVING count(*)>1 ORDER BY c DESC LIMIT 20",
            requires=["sports_scores_v3"],
        )

    if "sports_scores_v2" in registered:
        v = registered["sports_scores_v2"]
        q(
            "v2 coverage by sport/competition",
            f"SELECT sport, competition, count(*) FROM {v} GROUP BY 1,2 ORDER BY 3 DESC",
            requires=["sports_scores_v2"],
        )
        q(
            "v2 settlement_state counts",
            f"SELECT settlement_state, count(*) FROM {v} GROUP BY 1 ORDER BY 2 DESC",
            requires=["sports_scores_v2"],
        )
        q(
            "v2 market_p distribution buckets",
            f"SELECT floor(market_p*10)/10 AS bucket, count(*) FROM {v} "
            f"WHERE market_p IS NOT NULL GROUP BY 1 ORDER BY 1",
            requires=["sports_scores_v2"],
        )

    if "sports_capture_records" in registered:
        v = registered["sports_capture_records"]
        q(
            "capture journal coverage by protocol/status",
            f"SELECT protocol, status, count(*) FROM {v} GROUP BY 1,2 ORDER BY 3 DESC",
            requires=["sports_capture_records"],
        )
        q(
            "capture evidence_count / contract_count stats",
            f"SELECT min(evidence_count), avg(evidence_count), max(evidence_count), "
            f"min(contract_count), avg(contract_count), max(contract_count) FROM {v}",
            requires=["sports_capture_records"],
        )

    if "raw_capture_v2_meta" in registered:
        v = registered["raw_capture_v2_meta"]
        q(
            "raw meta status and storage_location",
            f"SELECT status, storage_location, count(*) FROM {v} GROUP BY 1,2 ORDER BY 3 DESC",
            requires=["raw_capture_v2_meta"],
        )
        q(
            "raw meta bytes distribution",
            f"SELECT min(bytes), approx_quantile(bytes, 0.5), max(bytes), count(*) FROM {v}",
            requires=["raw_capture_v2_meta"],
        )

    if "raw_capture_v2_body_extract" in registered:
        v = registered["raw_capture_v2_body_extract"]
        q(
            "raw payload kinds in body sample",
            f"SELECT payload_kind, parseable_json, count(*) FROM {v} GROUP BY 1,2 ORDER BY 3 DESC",
            requires=["raw_capture_v2_body_extract"],
        )
        q(
            "bodies with CAS exact-byte found",
            f"SELECT cas_exact_byte_found, count(*) FROM {v} GROUP BY 1",
            requires=["raw_capture_v2_body_extract"],
        )

    if "candles" in registered:
        v = registered["candles"]
        q(
            "candle unique tickers and date-ish coverage",
            f"SELECT count(DISTINCT ticker) AS tickers, count(*) AS rows, "
            f"min(end_period_ts) AS min_ts, max(end_period_ts) AS max_ts FROM {v}",
            requires=["candles"],
        )
        q(
            "available bid-ask spread stats",
            f"SELECT count(spread_close) AS n_spread, "
            f"avg(spread_close), min(spread_close), max(spread_close) FROM {v} "
            f"WHERE spread_close IS NOT NULL",
            requires=["candles"],
        )

    # Cross-dataset (no v2∪v3 merge of research cohorts — only side-by-side counts)
    if "sports_scores_v2" in registered and "sports_scores_v3" in registered:
        q(
            "side-by-side sample row counts (NOT a merged cohort)",
            f"SELECT 'v2' AS cohort, count(*) FROM {registered['sports_scores_v2']} "
            f"UNION ALL SELECT 'v3', count(*) FROM {registered['sports_scores_v3']}",
            requires=["sports_scores_v2", "sports_scores_v3"],
        )

    report["limitations"].extend(
        [
            "Queries run only against pilot samples with completion markers",
            "Incomplete partitions are refused",
            "Observation frequency / time-to-settlement may be unavailable if fields absent",
            "No confirmatory sports/weather experiment executed",
        ]
    )
    con.close()
    report["finished_at"] = _iso()
    return report
