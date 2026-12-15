"""Incremental archival of completed prospective sports capture runs.

Copies eligible CAS / body payloads to the archive volume with dedupe and
SHA-256 verification. Never deletes local evidence. D: copies are not an
independent backup.

Eligibility for archival (copy) uses run journals/checkpoints — not a full
historical tree walk of the baseline 795. Retirement eligibility is stricter
and does not rely solely on the presence of a score file.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT
from research.sports.ops import lock as LK

from .cas import (
    LOCATION_ARCHIVE,
    archive_blobs_dir,
    read_blob,
    read_evidence_payload,
    sha256_bytes,
    store_blob,
)
from .inventory import load_baseline_runs
from .migrate_evidence import (
    MigrateResult,
    default_checkpoint_path,
    load_checkpoint,
    migrate_batch,
    save_checkpoint,
    _preflight,
)
from .roots import archive_status, load_roots
from .write import atomic_write_text

CAPTURE_V2_REL = "data/cache/sports/raw_capture_v2"
CAPTURE_V3_REL = "data/cache/sports/raw_capture_v3_cas"
V2_CAPTURE_DIR_REL = "data/sports/phase2/capture_v2"
V3_CAPTURE_DIR_REL = "data/sports/phase2/capture_v3_cas"
V2_SCORE_DIR_REL = "data/sports/phase2/capture_v2_scores"
V3_SCORE_DIR_REL = "data/sports/phase2/capture_v3_cas_scores"
PROSPECTIVE_CHECKPOINT_REL = "data/logs/storage/migrate_prospective_checkpoint.json"
PROSPECTIVE_REPORT_REL = "data/logs/storage/migrate_prospective_report.json"
COOLING_HOURS = 48.0


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _load_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


@dataclass
class RunSafety:
    run_id: str
    protocol_family: str  # v2 | v3
    archive_eligible: bool
    retirement_eligible: bool
    reasons_hold: list[str] = field(default_factory=list)
    window_captures: int = 0
    finalized_scores: int = 0
    pending_or_unscored: int = 0
    run_finished_at: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def list_completed_run_ids(
    *,
    repo_root: Path = REPO_ROOT,
    source_rel: str = CAPTURE_V2_REL,
    capture_dir_rel: str = V2_CAPTURE_DIR_REL,
) -> list[str]:
    """Run IDs with a finished run journal under capture_dir/runs/."""
    runs_dir = repo_root / capture_dir_rel / "runs"
    source_root = repo_root / source_rel
    out: list[str] = []
    if not runs_dir.is_dir():
        return out
    for path in sorted(runs_dir.glob("*.json")):
        rec = _load_json(path)
        if not rec or not rec.get("finished_at"):
            continue
        run_id = rec.get("run_id") or path.stem
        if (source_root / run_id).is_dir():
            out.append(run_id)
    return out


def prospective_run_ids(
    *,
    repo_root: Path = REPO_ROOT,
    source_rel: str = CAPTURE_V2_REL,
    capture_dir_rel: str = V2_CAPTURE_DIR_REL,
    exclude_baseline: bool = True,
) -> list[str]:
    """Completed prospective runs not in the frozen baseline 795 set."""
    baseline = set(load_baseline_runs(repo_root) or []) if exclude_baseline else set()
    # Also skip runs already completed in the historical migrate checkpoint.
    hist = load_checkpoint(default_checkpoint_path(repo_root))
    hist_done = set(hist.get("completed_runs") or [])
    out = []
    for run_id in list_completed_run_ids(
        repo_root=repo_root, source_rel=source_rel, capture_dir_rel=capture_dir_rel
    ):
        if exclude_baseline and run_id in baseline:
            continue
        if run_id in hist_done and exclude_baseline:
            # Historical migrate already covered this id; still allow prospective
            # checkpoint to track post-baseline only.
            pass
        out.append(run_id)
    return out


def _records_for_run(capture_dir: Path, run_id: str) -> list[dict]:
    """Load records for one run without scanning the entire accepted tree.

    Preferred sources (cheap):
    1. Run summary ``events`` paths when present.
    2. Attempt journal directory ``attempts/<run_id>/``.
    3. Fallback: only scan accepted JSON whose embedded run_id matches, but stop
       after a bounded number of file reads when used for batch planning.
    """
    rows: list[dict] = []
    summary = _load_json(capture_dir / "runs" / f"{run_id}.json") or {}
    # Attempts are already partitioned by run_id.
    attempts = capture_dir / "attempts" / run_id
    if attempts.is_dir():
        for path in attempts.glob("*.json"):
            rec = _load_json(path)
            if rec:
                rows.append({**rec, "_path": str(path)})
    # Accepted records: use summary event hints when available.
    hinted = []
    for ev in summary.get("events") or []:
        if ev.get("outcome") not in ("WINDOW_CAPTURE", "MISSED", "EARLY_SNAPSHOT", "accepted_exists"):
            continue
        comp = ev.get("competition")
        cluster = ev.get("cluster")
        if not comp or not cluster:
            continue
        from research.sports.live.capture import safe
        # accepted_exists means a prior accepted file exists; still locate it.
        for mode_name in ("checkpoint", "early"):
            p = capture_dir / "accepted" / mode_name / comp / f"{safe(cluster)}.json"
            if p.is_file():
                hinted.append(p)
    for path in hinted:
        rec = _load_json(path)
        if rec and rec.get("run_id") == run_id:
            rows.append({**rec, "_path": str(path)})
    if rows:
        return rows
    # Bounded fallback for tests / sparse journals (cap file visits).
    accepted = capture_dir / "accepted"
    if not accepted.is_dir():
        return rows
    visited = 0
    for path in accepted.rglob("*.json"):
        visited += 1
        if visited > 5000:
            break
        if path.stat().st_size == 0:
            continue
        rec = _load_json(path)
        if rec and rec.get("run_id") == run_id:
            rows.append({**rec, "_path": str(path)})
    return rows


def _finalized_score_exists(score_dir: Path, rec: dict) -> bool:
    """True if every candidate ticker has a finalized score file for this event."""
    comp = rec.get("competition")
    cluster = rec.get("cluster")
    if not comp or not cluster:
        return False
    from research.sports.live.capture import safe
    base = score_dir / "finalized" / comp / safe(cluster)
    if not base.is_dir():
        return False
    tickers = []
    for c in rec.get("contracts") or []:
        for cand in (c.get("candidates") or {}).values():
            t = cand.get("ticker") if isinstance(cand, dict) else None
            if t:
                tickers.append(t)
        t2 = c.get("ticker")
        if t2:
            tickers.append(t2)
    tickers = sorted(set(tickers))
    if not tickers:
        # Fall back: any finalized score in the cluster dir
        return any(base.glob("*.json"))
    return all((base / f"{t}.json").is_file() for t in tickers)


def _pending_settlement_refs_run(score_dir: Path, run_id: str) -> bool:
    """True if any non-final score/diagnostic still references this capture run."""
    for sub in ("pending", "runs", "diagnostics"):
        root = score_dir / sub
        if not root.exists():
            continue
        for path in root.rglob("*.json"):
            sc = _load_json(path)
            if not sc:
                continue
            if sc.get("capture_run_id") == run_id or sc.get("run_id") == run_id:
                return True
            if run_id in str(sc.get("prediction_record") or ""):
                return True
    return False


def assess_run_safety(
    run_id: str,
    *,
    repo_root: Path = REPO_ROOT,
    protocol_family: str = "v2",
    cooling_hours: float = COOLING_HOURS,
    now_ts: float | None = None,
) -> RunSafety:
    """Conservative active/unsettled gate for archival vs retirement."""
    now_ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    if protocol_family == "v3":
        capture_dir = repo_root / V3_CAPTURE_DIR_REL
        score_dir = repo_root / V3_SCORE_DIR_REL
        source_rel = CAPTURE_V3_REL
    else:
        capture_dir = repo_root / V2_CAPTURE_DIR_REL
        score_dir = repo_root / V2_SCORE_DIR_REL
        source_rel = CAPTURE_V2_REL

    hold: list[str] = []
    run_summary = _load_json(capture_dir / "runs" / f"{run_id}.json") or {}
    finished_at = run_summary.get("finished_at")
    finished_ts = _ts(finished_at)
    if not finished_ts:
        hold.append("run journal missing finished_at")
    elif (now_ts - finished_ts) < cooling_hours * 3600:
        hold.append(f"cooling period: finished less than {cooling_hours}h ago")

    lock = LK.lock_state(repo_root / "data" / "logs" / "sports" / "cycle.lock")
    if lock.get("held"):
        hold.append("sports collector lock held; refuse retirement and pause archival of newest runs")

    records = _records_for_run(capture_dir, run_id)
    window = [r for r in records if r.get("status") == "WINDOW_CAPTURE"]
    finalized = 0
    pending = 0
    for rec in window:
        if _finalized_score_exists(score_dir, rec):
            finalized += 1
        else:
            pending += 1
            hold.append(
                f"unscored_or_incomplete_settlement: {rec.get('competition')}|{rec.get('cluster')}"
            )
    if _pending_settlement_refs_run(score_dir, run_id):
        hold.append("pending/diagnostic settlement artifacts still reference this run")
        pending += 1

    # Incomplete processing: FAILED_ATTEMPT without a later accepted record for same cluster
    accepted_clusters = {
        (r.get("competition"), r.get("cluster"))
        for r in records
        if r.get("status") in ("WINDOW_CAPTURE", "MISSED", "EARLY_SNAPSHOT")
    }
    for rec in records:
        if rec.get("status") != "FAILED_ATTEMPT":
            continue
        key = (rec.get("competition"), rec.get("cluster"))
        if key not in accepted_clusters and key[0] and key[1]:
            hold.append(f"unresolved_failed_attempt: {key[0]}|{key[1]}")

    # Archive copy is allowed once the run finished and evidence exists, even if unsettled —
    # but skip if lock held and this looks like the in-flight newest run.
    source_ok = (repo_root / source_rel / run_id).is_dir()
    archive_eligible = bool(finished_ts and source_ok)
    if lock.get("held") and finished_ts and (now_ts - finished_ts) < 3600:
        archive_eligible = False
        hold.append("recent run while collector lock held; skip archival this pass")

    retirement_eligible = archive_eligible and not hold and pending == 0 and finalized >= len(window)
    # If there were no window captures, still require no hold reasons beyond cooling for retirement
    if not window and archive_eligible and not any(
        h.startswith("cooling") or "lock held" in h for h in hold
    ):
        # empty prediction run: retirement only after cooling and no unresolved attempts
        retirement_eligible = not [
            h for h in hold if not h.startswith("cooling")
        ] and (finished_ts is not None and (now_ts - finished_ts) >= cooling_hours * 3600)

    return RunSafety(
        run_id=run_id,
        protocol_family=protocol_family,
        archive_eligible=archive_eligible,
        retirement_eligible=retirement_eligible,
        reasons_hold=sorted(set(hold)),
        window_captures=len(window),
        finalized_scores=finalized,
        pending_or_unscored=pending,
        run_finished_at=finished_at,
    )


def _migrate_cas_meta_batch(
    *,
    repo_root: Path,
    archive_dir: Path,
    source_rel: str,
    run_ids: list[str],
    checkpoint_path: Path,
    dry_run: bool,
) -> MigrateResult:
    """Copy local CAS blobs referenced by meta receipts to archive (v3 CAS-only)."""
    source_root = repo_root / source_rel
    result = MigrateResult(
        dry_run=dry_run,
        started_at=_iso_now(),
        archive_dir=str(archive_dir),
        source_root=str(source_root),
        checkpoint_path=str(checkpoint_path),
        batch_run_ids=list(run_ids),
    )
    ckpt = load_checkpoint(checkpoint_path)
    completed_runs = set(ckpt.get("completed_runs") or [])
    completed_keys: dict[str, set[str]] = {
        k: set(v) for k, v in (ckpt.get("completed_keys") or {}).items()
    }
    abs_blobs = archive_blobs_dir(archive_dir)
    manifest_path = Path(archive_dir) / "manifests" / "sports_evidence_cas_v1.jsonl"
    result.manifest_path = str(manifest_path)
    refused = _preflight(archive_dir, need_bytes=0 if dry_run else 64 * 1024 * 1024, repo_root=repo_root)
    if refused:
        result.refused.extend(refused)
        result.finished_at = _iso_now()
        return result
    if not dry_run:
        abs_blobs.mkdir(parents=True, exist_ok=True)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)

    for run_id in run_ids:
        run_dir = source_root / run_id
        done = completed_keys.setdefault(run_id, set())
        run_ok = True
        meta_files = list(run_dir.rglob("*.meta.json")) if run_dir.is_dir() else []
        for meta_path in meta_files:
            result.files_seen += 1
            token = meta_path.relative_to(run_dir).as_posix()
            if token in done:
                result.files_skipped += 1
                continue
            meta = _load_json(meta_path) or {}
            digest = meta.get("sha256")
            body_path = meta_path.with_name(meta_path.name.replace(".meta.json", ".body"))
            try:
                body = read_evidence_payload(body_path, meta_path, expected_sha256=digest)
            except Exception as exc:
                result.files_failed += 1
                run_ok = False
                result.errors.append({"path": str(meta_path), "error": str(exc)})
                continue
            result.bytes_source += len(body)
            if dry_run:
                result.files_migrated += 1
                done.add(token)
                continue
            try:
                storage = store_blob(body, absolute_blob_root=abs_blobs, location=LOCATION_ARCHIVE, force_gzip=True)
                got = read_blob(digest, encoding=storage.get("encoding"), absolute_blob_root=abs_blobs)
                if sha256_bytes(got) != digest:
                    raise RuntimeError("post-write verification failed")
                result.verified += 1
                if storage.get("deduped"):
                    result.bytes_deduped += len(body)
                else:
                    result.bytes_archived_new += int(storage.get("stored_bytes") or 0)
                meta = {
                    **meta,
                    "sha256": digest,
                    "bytes": len(body),
                    "storage": {**(meta.get("storage") or {}), "archive": storage},
                    "migration": {
                        "schema": "kel_evidence_migrate_v1",
                        "migrated_at": _iso_now(),
                        "source_body_kept": True,
                        "archive_dir": str(archive_dir),
                    },
                }
                atomic_write_text(meta_path, json.dumps(meta, indent=1, sort_keys=True) + "\n")
                with open(manifest_path, "a", encoding="utf-8") as mf:
                    mf.write(json.dumps({
                        "ts": _iso_now(),
                        "run_id": run_id,
                        "key_path": token,
                        "sha256": digest,
                        "logical_bytes": len(body),
                        "stored_bytes": storage.get("stored_bytes"),
                        "encoding": storage.get("encoding"),
                        "deduped": storage.get("deduped"),
                        "verified": True,
                        "protocol_family": "v3",
                    }, sort_keys=True) + "\n")
                done.add(token)
                result.files_migrated += 1
            except Exception as exc:
                result.files_failed += 1
                run_ok = False
                result.errors.append({"path": str(meta_path), "error": str(exc)})
        if run_ok and not dry_run:
            all_tokens = {
                p.relative_to(run_dir).as_posix()
                for p in run_dir.rglob("*.meta.json")
            } if run_dir.is_dir() else set()
            if all_tokens <= done:
                completed_runs.add(run_id)
        ckpt["completed_runs"] = sorted(completed_runs)
        ckpt["completed_keys"] = {k: sorted(v) for k, v in completed_keys.items()}
        ckpt["updated_at"] = _iso_now()
        save_checkpoint(checkpoint_path, ckpt)
    result.finished_at = _iso_now()
    return result


def migrate_prospective_batch(
    *,
    repo_root: Path = REPO_ROOT,
    archive_dir: Path | None = None,
    protocol_family: str = "v2",
    batch_size: int = 4,
    dry_run: bool = True,
    cooling_hours: float = COOLING_HOURS,
) -> dict[str, Any]:
    """Archive one batch of prospective runs. Default dry-run. Never deletes."""
    roots = load_roots(repo_root, archive_dir_override=archive_dir)
    archive_dir = archive_dir or roots.archive_dir
    if protocol_family == "v3":
        source_rel = CAPTURE_V3_REL
        capture_dir_rel = V3_CAPTURE_DIR_REL
        exclude_baseline = False
    else:
        source_rel = CAPTURE_V2_REL
        capture_dir_rel = V2_CAPTURE_DIR_REL
        exclude_baseline = True

    checkpoint_path = repo_root / PROSPECTIVE_CHECKPOINT_REL
    ckpt = load_checkpoint(checkpoint_path)
    done = set(ckpt.get("completed_runs") or [])

    candidates = [
        r for r in prospective_run_ids(
            repo_root=repo_root,
            source_rel=source_rel,
            capture_dir_rel=capture_dir_rel,
            exclude_baseline=exclude_baseline,
        )
        if r not in done
    ]
    # Cheap archive gate first (finished journal + evidence dir); deep safety only on batch.
    archive_ids: list[str] = []
    held: list[dict] = []
    capture_dir = repo_root / capture_dir_rel
    for run_id in candidates:
        summary = _load_json(capture_dir / "runs" / f"{run_id}.json") or {}
        finished_ts = _ts(summary.get("finished_at"))
        source_ok = (repo_root / source_rel / run_id).is_dir()
        if finished_ts and source_ok:
            archive_ids.append(run_id)
        else:
            held.append({"run_id": run_id, "reasons_hold": ["missing finished_at or evidence dir"]})
        if len(archive_ids) >= max(1, batch_size):
            break
    assessments = [
        assess_run_safety(
            r, repo_root=repo_root, protocol_family=protocol_family, cooling_hours=cooling_hours
        )
        for r in archive_ids
    ]
    held.extend(a.to_dict() for a in assessments if not a.archive_eligible)
    archive_ids = [a.run_id for a in assessments if a.archive_eligible][: max(1, batch_size)]
    held = held[:50]

    report: dict[str, Any] = {
        "schema": "kel_migrate_prospective_batch_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso_now(),
        "dry_run": dry_run,
        "protocol_family": protocol_family,
        "source_rel": source_rel,
        "candidates": len(candidates),
        "batch_run_ids": archive_ids,
        "held_back_sample": held,
        "independent_backup": False,
        "note": "Archive copy is not an independent backup; local retirement stays NOT_EXECUTED.",
    }
    if not archive_ids:
        report["finished_at"] = _iso_now()
        report["refused"] = ["no archive-eligible prospective runs in this pass"]
        return report
    if archive_dir is None:
        report["finished_at"] = _iso_now()
        report["refused"] = ["archive not configured"]
        return report

    if protocol_family == "v3":
        result = _migrate_cas_meta_batch(
            repo_root=repo_root,
            archive_dir=archive_dir,
            source_rel=source_rel,
            run_ids=archive_ids,
            checkpoint_path=checkpoint_path,
            dry_run=dry_run,
        )
    else:
        # Reuse historical migrate_batch with an explicit universe and separate checkpoint.
        result = migrate_batch(
            repo_root=repo_root,
            archive_dir=archive_dir,
            source_rel=source_rel,
            batch_size=batch_size,
            dry_run=dry_run,
            checkpoint_path=checkpoint_path,
            update_meta=True,
            baseline_run_ids=archive_ids,
        )
    report["migrate"] = result.to_dict()
    report["finished_at"] = _iso_now()

    # Retirement proposal for runs that are both migrated and safety-clear.
    ckpt2 = load_checkpoint(checkpoint_path)
    completed = set(ckpt2.get("completed_runs") or [])
    retirement_rows = []
    reclaim_bytes = 0
    for a in assessments:
        if a.run_id not in archive_ids:
            continue
        safe = assess_run_safety(
            a.run_id, repo_root=repo_root, protocol_family=protocol_family, cooling_hours=cooling_hours
        )
        run_dir = repo_root / source_rel / a.run_id
        bytes_local = 0
        files = 0
        for dirpath, _dn, filenames in os.walk(run_dir):
            for name in filenames:
                if name.endswith(".tmp"):
                    continue
                if not (name.endswith(".body") or name.endswith(".meta.json")):
                    continue
                p = Path(dirpath) / name
                try:
                    bytes_local += p.stat().st_size
                    files += 1
                except OSError:
                    continue
        row = {
            **safe.to_dict(),
            "migrated_in_checkpoint": a.run_id in completed,
            "local_files": files,
            "local_bytes": bytes_local,
            "deletion_status": "NOT_EXECUTED",
        }
        if safe.retirement_eligible and a.run_id in completed and not dry_run:
            reclaim_bytes += bytes_local
        retirement_rows.append(row)

    report["retirement_proposal"] = {
        "schema": "kel_prospective_retirement_proposal_v1",
        "deletion_status": "NOT_EXECUTED — awaiting separate approval",
        "independent_backup_required": True,
        "runs": retirement_rows,
        "local_bytes_eligible_if_approved": reclaim_bytes,
        "local_gib_eligible_if_approved": round(reclaim_bytes / 1024**3, 4),
        "safety_note": (
            "Retirement requires finalized settlement (not merely a score file path), "
            "cooling period, no collector lock, no unresolved failed attempts, and "
            "verified archive + independent backup. This report never deletes."
        ),
    }
    out = repo_root / PROSPECTIVE_REPORT_REL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    report["report_path"] = str(out)
    return report


def verify_archived_run_sample(
    run_id: str,
    *,
    repo_root: Path = REPO_ROOT,
    archive_dir: Path | None = None,
    source_rel: str = CAPTURE_V2_REL,
    limit: int = 8,
) -> dict:
    """Verify logical SHA-256 for a sample of archived payloads for one run."""
    roots = load_roots(repo_root, archive_dir_override=archive_dir)
    archive_dir = archive_dir or roots.archive_dir
    st = archive_status(roots)
    out = {
        "run_id": run_id,
        "archive_available": st.available,
        "checked": 0,
        "ok": 0,
        "failed": [],
    }
    if not st.available or archive_dir is None:
        out["failed"].append({"error": st.reason})
        return out
    run_dir = repo_root / source_rel / run_id
    checked = 0
    for dirpath, _dn, filenames in os.walk(run_dir):
        for name in filenames:
            if not name.endswith(".meta.json"):
                continue
            meta_path = Path(dirpath) / name
            meta = _load_json(meta_path) or {}
            digest = meta.get("sha256")
            storage = meta.get("storage") or {}
            if not digest:
                continue
            checked += 1
            try:
                body = read_blob(
                    digest,
                    encoding=(storage.get("encoding") if storage.get("location") == "archive" else None)
                    or storage.get("encoding"),
                    absolute_blob_root=archive_blobs_dir(archive_dir),
                )
                if sha256_bytes(body) != digest:
                    out["failed"].append({"meta": str(meta_path), "error": "hash mismatch"})
                else:
                    out["ok"] += 1
            except Exception as exc:
                out["failed"].append({"meta": str(meta_path), "error": str(exc)})
            if checked >= limit:
                out["checked"] = checked
                return out
    out["checked"] = checked
    return out
