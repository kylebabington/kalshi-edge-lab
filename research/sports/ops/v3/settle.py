"""v3 ops settlement. Scans only capture_v3_cas WINDOW_CAPTURE records.

Writes scores under SCORE_DIR and settlement evidence under raw_settlement_v3_cas.
Never writes into capture_v2_scores.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import sha256_bytes, sha256_json
from research.sports.scoring import settle as S

from . import config as C
from .capture import safe
from .evidence_io import CasEvidence, CasSavedEvidence


def _iso_us(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _bytes(obj: dict) -> bytes:
    return (json.dumps(obj, sort_keys=True, indent=1) + "\n").encode("utf-8")


def _assert_isolated(path: Path) -> None:
    posix = path.as_posix()
    if "capture_v2" in posix and "capture_v3" not in posix:
        raise RuntimeError(f"v3 settlement refused v2 path: {path}")
    if C.V2_SCORE_DIR.resolve() in path.resolve().parents or path.resolve() == C.V2_SCORE_DIR.resolve():
        raise RuntimeError(f"v3 settlement refused capture_v2_scores: {path}")


def scan_window_captures(capture_dir: Path | None = None) -> tuple[list[tuple[Path, dict]], Counter]:
    root = capture_dir or C.CAPTURE_DIR
    eligible: list[tuple[Path, dict]] = []
    excluded: Counter = Counter()
    accepted = root / "accepted" / "checkpoint"
    if not accepted.exists():
        return eligible, excluded
    for path in sorted(accepted.glob("*/*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            excluded["unreadable"] += 1
            continue
        if rec.get("protocol") != C.PROTOCOL:
            excluded[f"protocol:{rec.get('protocol')}"] += 1
            continue
        if rec.get("status") == "WINDOW_CAPTURE" and rec.get("mode") == "window":
            eligible.append((path, rec))
        else:
            excluded[f"status:{rec.get('status')}"] += 1
    return eligible, excluded


def verify_record_evidence(rec: dict) -> None:
    root = C.EVIDENCE_ROOT / rec["run_id"]
    entries = rec.get("evidence") or []
    if not entries:
        raise RuntimeError("WINDOW_CAPTURE missing evidence refs")
    saved = CasSavedEvidence(root, entries, blob_root=C.BLOB_ROOT)
    for entry in entries:
        source = entry.get("source") or "kalshi"
        key = entry["key"]
        body = saved.read_payload(source, key, expected_sha256=entry.get("sha256"))
        if entry.get("sha256") and sha256_bytes(body) != entry["sha256"]:
            raise RuntimeError(f"evidence sha mismatch for {key}")


def score_path(comp: str, cluster: str, ticker: str) -> Path:
    return C.SCORE_DIR / "finalized" / comp / safe(cluster) / f"{ticker}.json"


def pending_path(comp: str, cluster: str) -> Path:
    return C.SCORE_DIR / "pending" / comp / f"{safe(cluster)}.json"


def write_score(path: Path, score: dict) -> bool:
    _assert_isolated(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _bytes(score)
    try:
        with open(path, "xb") as handle:
            handle.write(data)
        return True
    except FileExistsError:
        return False


def settle_record(path: Path, rec: dict, *, session=None, now: datetime | None = None) -> dict:
    """Look up Kalshi labels; write PENDING or finalized scores under SCORE_DIR."""
    now = now or datetime.now(timezone.utc)
    verify_record_evidence(rec)
    event_tickers = list(rec.get("kalshi_event_tickers") or [])
    tickers = [c["ticker"] for c in rec.get("contracts") or [] if c.get("ticker")]
    if not tickers:
        # Minimal stub when no contracts (e2e synthetic records).
        tickers = list((rec.get("model_p") or {}).keys())

    run_id = now.strftime("%Y%m%dT%H%M%S%fZ")
    ev = CasEvidence(C.SETTLEMENT_EVIDENCE / run_id, lambda: now, session)
    labels, keys = S.lookup(ev.get, event_tickers, tickers) if event_tickers and tickers else ({}, [])
    refs = ev.refs(keys) if keys else []

    states = {t: (labels.get(t) or {}).get("state", "PENDING") for t in tickers}
    all_final = bool(tickers) and all(states[t] in ("SETTLED_YES", "SETTLED_NO", "NONBINARY", "VOID_OR_CANCELLED") for t in tickers)
    any_binary = any(states[t] in ("SETTLED_YES", "SETTLED_NO") for t in tickers)

    try:
        prediction_rel = path.resolve().relative_to(C.CAPTURE_DIR.resolve()).as_posix()
    except ValueError:
        prediction_rel = str(path)
    out = {
        "protocol": C.PROTOCOL,
        "schema": "sports_phase2_capture_v3_cas_score",
        "prediction_record": str(path),
        "prediction_rel": prediction_rel,
        "prediction_sha256": rec.get("record_sha256"),
        "evidence_sha256": rec.get("evidence_sha256"),
        "competition": rec.get("competition"),
        "cluster": rec.get("cluster"),
        "model_p": rec.get("model_p"),
        "labels": labels,
        "settlement_evidence": refs,
        "settlement_run_id": run_id,
        "written_at": _iso_us(now),
        "research_only": True,
        "no_bet": True,
    }

    if all_final and any_binary:
        out["status"] = "finalized"
        for ticker, info in labels.items():
            state = info.get("state")
            if state not in ("SETTLED_YES", "SETTLED_NO", "NONBINARY", "VOID_OR_CANCELLED"):
                continue
            sc = {
                **out,
                "ticker": ticker,
                "state": state,
                "detail": info.get("detail"),
                "market": info.get("market"),
                "label": {"SETTLED_YES": 1, "SETTLED_NO": 0}.get(state),
            }
            sc["score_sha256"] = sha256_json({k: v for k, v in sc.items() if k != "score_sha256"})
            dest = score_path(rec["competition"], rec["cluster"], ticker)
            write_score(dest, sc)
        out["score_sha256"] = sha256_json({k: v for k, v in out.items() if k != "score_sha256"})
        return out

    out["status"] = "PENDING"
    out["score_sha256"] = sha256_json({k: v for k, v in out.items() if k != "score_sha256"})
    dest = pending_path(rec.get("competition") or "_unknown", rec.get("cluster") or "_unknown")
    write_score(dest, out)
    return out


def run(log, session=None, now_fn=None) -> int:
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))
    started = now_fn()
    run_id = started.strftime("%Y%m%dT%H%M%S%fZ")
    eligible, excluded = scan_window_captures()
    summary = {
        "schema": "sports_phase2_capture_v3_cas_settle_run",
        "protocol": C.PROTOCOL,
        "activated": False,
        "run_id": run_id,
        "started_at": _iso_us(started),
        "eligible_records": len(eligible),
        "excluded": dict(excluded),
        "results": [],
        "problems": [],
        "research_only": True,
        "no_bet": True,
    }
    code = 0
    for path, rec in eligible:
        try:
            result = settle_record(path, rec, session=session, now=now_fn())
            summary["results"].append({
                "record": str(path),
                "status": result.get("status"),
                "competition": rec.get("competition"),
                "cluster": rec.get("cluster"),
            })
            log(f"v3 settle {rec.get('competition')} {rec.get('cluster')}: {result.get('status')}")
        except Exception as exc:  # record problem; continue
            code = 3
            why = f"{type(exc).__name__}: {exc}"
            summary["problems"].append({"record": str(path), "error": why})
            log(f"v3 settle error {path}: {why}")
    summary["finished_at"] = _iso_us(now_fn())
    summary["counts"] = Counter(r["status"] for r in summary["results"])
    out = C.SCORE_DIR / "runs" / f"{run_id}.json"
    _assert_isolated(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Counter is not JSON-serializable directly when nested oddly; coerce.
    summary["counts"] = dict(summary["counts"])
    out.write_bytes(_bytes(summary))
    log(f"v3 settlement run {run_id}: eligible={len(eligible)} problems={len(summary['problems'])}")
    return code
