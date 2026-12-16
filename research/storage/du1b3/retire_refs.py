"""Evidence-reference compatibility checks for DU-1B.3C seed retirement.

Non-destructive: inspects real consumer code paths, executes simulated body
exclusion inside a caller-owned scratch directory (never moving or hiding real
production ``.body`` files), and scans ``capture_v2`` records to determine
whether any seed body is directly referenced by frozen ``.body``-only readers.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT, Fetcher, request_key
from research.sports.live import discover as D
from research.sports.live import replay as RP
from research.storage.cas import EvidenceMissing, read_evidence_payload


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _norm_path(path: Path | str) -> str:
    text = os.path.normpath(str(path))
    return os.path.normcase(text) if os.name == "nt" else text


def _safe_rel(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path).replace("\\", "/")


def _iter_json_files(root: Path):
    """Yield (full_path, size_bytes) for every ``*.json`` file under ``root``."""
    if not root.is_dir():
        return
    stack = [str(root)]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            entries = sorted(it, key=lambda e: e.name)
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False) and entry.name.endswith(".json"):
                    try:
                        sz = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        sz = -1
                    yield entry.path, sz


def _resolve_ev_root_for_record(rec: dict[str, Any], repo_root: Path, ev_root: Path) -> list[tuple[Path, bool]]:
    """Return ``(run_evidence_root, is_redirected)`` pairs for a capture record."""
    rid = str(rec.get("run_id") or "")
    if not rid:
        return []
    default_root = ev_root / rid
    roots: list[tuple[Path, bool]] = [(default_root, False)]
    raw_er = rec.get("evidence_root")
    if isinstance(raw_er, str) and raw_er.strip():
        cand = Path(raw_er)
        if not cand.is_absolute():
            cand = repo_root / raw_er
        if _norm_path(cand) != _norm_path(default_root):
            roots.append((cand, True))
    return roots


def inspect_consumer_capabilities() -> list[dict[str, Any]]:
    """Inspect live evidence consumers for CAS fallback vs ``.body``-only access."""
    from research.sports import service as SVC
    from research.sports.challenger import diagnose as CD
    from research.sports.challenger import inputs as CI
    from research.sports.ops import backup as BK
    from research.sports.ops.v3 import evidence_io as V3IO
    from research.sports.scoring import fitted_check as FC
    from research.sports.scoring import score as SC

    saved_src = inspect.getsource(D.SavedEvidence.get)
    check_ev_src = inspect.getsource(RP.check_evidence)
    fetcher_src = inspect.getsource(Fetcher.cached)
    svc_src = inspect.getsource(SVC._evidence_body)
    ci_src = inspect.getsource(CI.evidence_bodies_ok)
    cd_src = inspect.getsource(CD.recover_capture_history)
    vs_src = inspect.getsource(SC.verify_source)
    vscores_src = inspect.getsource(SC.verify_scores)
    fc_src = inspect.getsource(FC.run)
    bk_src = inspect.getsource(BK._evidence_refs)

    saved_has_cas = "read_evidence_payload" in saved_src or "read_blob" in saved_src
    replay_has_cas = "read_evidence_payload" in check_ev_src or "read_blob" in check_ev_src

    return [
        {
            "name": "Fetcher.cached",
            "module": "research.sports.core",
            "supports_cas_without_body": "read_evidence_payload" in fetcher_src,
            "frozen_pinned": True,
            "required_for_seed": True,
            "note": "Falls back to read_evidence_payload when .body absent and meta.storage present.",
        },
        {
            "name": "read_evidence_payload",
            "module": "research.storage.cas",
            "supports_cas_without_body": True,
            "frozen_pinned": True,
            "required_for_seed": True,
            "note": "Resolves local CAS then archive CAS using meta.storage / archive_dir.",
        },
        {
            "name": "SavedEvidence.get",
            "module": "research.sports.live.discover",
            "supports_cas_without_body": saved_has_cas,
            "frozen_pinned": True,
            "required_for_seed": True,
            "note": (
                "Supports CAS fallback."
                if saved_has_cas
                else "BODY-ONLY: checks body_p.exists() and raises EvidenceError when missing "
                "(frozen in sports_phase2_capture_v2 live_code_hash)."
            ),
        },
        {
            "name": "replay.check_evidence",
            "module": "research.sports.live.replay",
            "supports_cas_without_body": replay_has_cas,
            "frozen_pinned": True,
            "required_for_seed": True,
            "note": (
                "Supports CAS fallback."
                if replay_has_cas
                else "BODY-ONLY: checks p.exists() and raises ReplayRefused when missing "
                "(frozen in sports_phase2_capture_v2 live_code_hash; called by replay_record/replay_all)."
            ),
        },
        {
            "name": "scoring.score.verify_source",
            "module": "research.sports.scoring.score",
            "supports_cas_without_body": ("check_evidence" not in vs_src) or replay_has_cas,
            "frozen_pinned": False,
            "required_for_seed": True,
            "note": "Calls replay.check_evidence on raw_capture_v2; skipped by score.run once all contracts are finalized.",
        },
        {
            "name": "scoring.score.verify_scores",
            "module": "research.sports.scoring.score",
            "supports_cas_without_body": "check_settlement_evidence" in vscores_src,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Checks raw_settlement_v1 (not raw_capture_v2); unaffected by raw_capture_v2 body retirement.",
        },
        {
            "name": "scoring.fitted_check.run",
            "module": "research.sports.scoring.fitted_check",
            "supports_cas_without_body": (
                ("verify_source" not in fc_src and "replay_record" not in fc_src) or replay_has_cas
            ),
            "frozen_pinned": False,
            "required_for_seed": True,
            "note": "Calls verify_source and replay_record on accepted WINDOW_CAPTURE records (default: ncaaf).",
        },
        {
            "name": "challenger.inputs.evidence_bodies_ok",
            "module": "research.sports.challenger.inputs",
            "supports_cas_without_body": "read_evidence_payload" in ci_src,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Uses read_evidence_payload with CAS fallback.",
        },
        {
            "name": "challenger.diagnose.recover_capture_history",
            "module": "research.sports.challenger.diagnose",
            "supports_cas_without_body": ("SavedEvidence" not in cd_src) or saved_has_cas,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Calls SavedEvidence directly; targets frozen 2026-10-21 snapshot (outside seed run dates).",
        },
        {
            "name": "service._evidence_body",
            "module": "research.sports.service",
            "supports_cas_without_body": "read_evidence_payload" in svc_src,
            "frozen_pinned": False,
            "required_for_seed": True,
            "note": "Uses read_evidence_payload with CAS fallback.",
        },
        {
            "name": "ops.v3.CasSavedEvidence",
            "module": "research.sports.ops.v3.evidence_io",
            "supports_cas_without_body": hasattr(V3IO, "CasSavedEvidence"),
            "frozen_pinned": True,
            "required_for_seed": False,
            "note": "CAS-only reader for v3 (does not require .body); v2 replay remains on replay.py.",
        },
        {
            "name": "ops.backup._evidence_refs",
            "module": "research.sports.ops.backup",
            "supports_cas_without_body": ".body" not in bk_src,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Lists .body paths for capture_v2 records; KalshiEdgeLab-SportsBackup task is currently Disabled.",
        },
        {
            "name": "capture_v3.evidence.load_response",
            "module": "research.sports.capture_v3.evidence",
            "supports_cas_without_body": True,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Reads v3 receipts via read_evidence_payload (raw_capture_v3_cas / evidence_blobs_v3_cas).",
        },
        {
            "name": "verify_archive.mode_b",
            "module": "research.storage.verify_archive",
            "supports_cas_without_body": True,
            "frozen_pinned": False,
            "required_for_seed": False,
            "note": "Inventory-driven archive-only verification; does not require original .body files.",
        },
    ]


def build_protected_reference_index(
    candidates: list[dict[str, Any]],
    *,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
    capture_dev_dir: Path | None = None,
    prospective_snapshot_dir: Path | None = None,
    score_dir: Path | None = None,
    scan_prospective_snapshot: bool = True,
    check_runs: bool = True,
    check_dev: bool = True,
    protected_sample_limit: int = 8,
) -> dict[str, Any]:
    """Build a deterministic path-level protected-source index over ``candidates``.

    Protects exact normalized canonical paths (not unrelated paths sharing only a
    SHA-256 digest). Also detects dynamic ``candle_requests``, redirected
    ``evidence_root`` values, ``capture_v2_dev`` and ``prospective_review_asof``
    snapshot references, shared inodes with protected paths, and unresolved
    (zero-byte, unreadable, or evidence-missing) artifacts conservatively.
    """
    from research.sports.live import capture as CP

    repo_res = Path(repo_root).resolve()
    ev_root = (Path(evidence_root) if evidence_root is not None else (repo_res / "data/cache/sports/raw_capture_v2")).resolve()
    cap_dir = (Path(capture_dir) if capture_dir is not None else (repo_res / "data/sports/phase2/capture_v2")).resolve()
    dev_dir = (
        Path(capture_dev_dir) if capture_dev_dir is not None else (repo_res / "data/sports/phase2/capture_v2_dev")
    ).resolve()
    sc_dir = (
        Path(score_dir) if score_dir is not None else (repo_res / "data/sports/phase2/capture_v2_scores/finalized")
    ).resolve()
    snap_dir = (
        Path(prospective_snapshot_dir)
        if prospective_snapshot_dir is not None
        else (repo_res / "data/results/prospective_review_asof/sports_capture_v2")
    )

    cand_by_norm: dict[str, dict[str, Any]] = {}
    cand_by_run: dict[str, list[str]] = {}
    cand_by_inode: dict[str, list[str]] = {}
    cand_runs: set[str] = set()
    ev_root_norm = _norm_path(ev_root)

    for row in candidates:
        raw_sp = str(row.get("canonical_path") or row.get("source_path") or "")
        if not raw_sp:
            continue
        np = _norm_path(raw_sp)
        cand_by_norm[np] = row
        rid = str(row.get("run_id") or "")
        if not rid:
            parts = Path(raw_sp).parts
            if len(parts) >= 4:
                rid = parts[-4]
        if rid:
            cand_runs.add(rid)
            cand_by_run.setdefault(rid, []).append(np)
        ik = row.get("inode_key") or row.get("verified_inode_key")
        if ik:
            cand_by_inode.setdefault(str(ik), []).append(np)

    protected: dict[str, dict[str, Any]] = {}
    ref_paths_accepted: set[str] = set()
    ref_paths_attempts: set[str] = set()
    ref_paths_other: set[str] = set()
    unresolved_runs: dict[str, list[str]] = {}
    unresolved_artifacts: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    has_unscoped_unresolved = False

    def _add_protection(
        norm_p: str,
        *,
        artifact_rel: str,
        consumers: list[str],
        dep_type: str,
        requires_physical_body: bool,
        cas_fallback_supported: bool,
        frozen: bool,
        verification_status: str,
        record_status: str | None = None,
        competition: str | None = None,
        fin_contracts: int = 0,
        unfin_contracts: int = 0,
        note: str | None = None,
    ) -> None:
        row = cand_by_norm.get(norm_p)
        if row is None:
            return
        cur = protected.get(norm_p)
        if cur is None:
            canon_display = os.path.normpath(str(row.get("canonical_path") or row["source_path"]))
            cur = {
                "canonical_source_path": canon_display,
                "norm_key": norm_p,
                "run_id": str(row.get("run_id") or ""),
                "expected_digest": str(row.get("expected_source_digest") or "").lower(),
                "source_allocated_bytes": int(row.get("source_allocated_bytes") or 0),
                "source_logical_bytes": int(row.get("source_logical_bytes") or 0),
                "referencing_artifacts": set(),
                "referencing_consumers": set(),
                "dependency_types": set(),
                "requires_physical_body": bool(requires_physical_body),
                "cas_fallback_supported": bool(cas_fallback_supported),
                "frozen": bool(frozen),
                "verification_status": verification_status,
                "record_statuses": set(),
                "competitions": set(),
                "finalized_contracts": 0,
                "unfinalized_contracts": 0,
                "notes": set(),
            }
            protected[norm_p] = cur
        if artifact_rel:
            cur["referencing_artifacts"].add(artifact_rel)
        for c in consumers:
            cur["referencing_consumers"].add(c)
        cur["dependency_types"].add(dep_type)
        cur["requires_physical_body"] = cur["requires_physical_body"] or bool(requires_physical_body)
        cur["cas_fallback_supported"] = cur["cas_fallback_supported"] and bool(cas_fallback_supported)
        cur["frozen"] = cur["frozen"] or bool(frozen)
        if verification_status == "unresolved_conservative_protect":
            cur["verification_status"] = verification_status
        if record_status:
            cur["record_statuses"].add(record_status)
        if competition:
            cur["competitions"].add(competition)
        cur["finalized_contracts"] += int(fin_contracts)
        cur["unfinalized_contracts"] += int(unfin_contracts)
        if note:
            cur["notes"].add(note)

    def _record_unresolved(kind: str, fpath: str, reason: str, run_id: str | None) -> None:
        nonlocal has_unscoped_unresolved
        rel = _safe_rel(Path(fpath), repo_res)
        unresolved_artifacts.append({"kind": kind, "path": rel, "reason": reason, "run_id": run_id})
        if run_id and run_id in cand_runs:
            unresolved_runs.setdefault(run_id, []).append(f"{kind}:{reason}:{rel}")
        elif run_id is None and cand_by_norm:
            has_unscoped_unresolved = True

    def _score_counts(rec: dict[str, Any]) -> tuple[int, int]:
        if rec.get("status") != "WINDOW_CAPTURE" or rec.get("mode") != "window":
            return 0, 0
        fin = unfin = 0
        cluster = CP.safe(str(rec.get("cluster") or ""))
        comp = str(rec.get("competition") or "")
        for c in rec.get("contracts") or []:
            cands = c.get("candidates") or {}
            if not any(
                isinstance(cands.get(k), dict) and "p" in cands[k]
                for k in ("frozen", "calibrated", "market", "blend")
            ):
                continue
            sp = sc_dir / comp / cluster / f"{c['ticker']}.json"
            if sp.is_file():
                fin += 1
            else:
                unfin += 1
        return fin, unfin

    def _inspect_record_evidence(
        rec: dict[str, Any],
        *,
        artifact_rel: str,
        kind: str,
        consumers: list[str],
        frozen: bool,
        fin: int = 0,
        unfin: int = 0,
    ) -> tuple[int, int, int, int]:
        """Return (hits, dynamic_extra_hits, redirected_hits, digest_mismatch_hits)."""
        nonlocal dyn_extra, redir_hits, digest_mism
        rid = str(rec.get("run_id") or "")
        if not rid:
            return 0, 0, 0, 0
        roots = _resolve_ev_root_for_record(rec, repo_res, ev_root)
        status = str(rec.get("status") or "")
        comp = str(rec.get("competition") or "")
        evs = rec.get("evidence") or []
        ev_keys: set[tuple[str, str]] = set()
        hits = d_hits = r_hits = m_hits = 0

        for e in evs:
            if not isinstance(e, dict):
                continue
            key = str(e.get("key") or "")
            src = str(e.get("source") or "kalshi")
            if not key or len(key) < 2:
                continue
            ev_keys.add((src, key))
            rec_sha = str(e.get("sha256") or "").lower()
            for rbase, is_redir in roots:
                bp = os.path.join(str(rbase), src, key[:2], f"{key}.body")
                np = _norm_path(bp)
                if np not in cand_by_norm:
                    continue
                hits += 1
                dep_type = (
                    "redirected_evidence_root"
                    if is_redir
                    else (
                        "direct_accepted_evidence"
                        if kind == "accepted"
                        else (
                            "direct_attempt_evidence"
                            if kind == "attempts"
                            else f"direct_{kind}_evidence"
                        )
                    )
                )
                if is_redir:
                    r_hits += 1
                    redir_hits += 1
                if kind == "accepted":
                    ref_paths_accepted.add(np)
                elif kind == "attempts":
                    ref_paths_attempts.add(np)
                else:
                    ref_paths_other.add(np)
                cand_sha = str(cand_by_norm[np].get("expected_source_digest") or "").lower()
                note = None
                if rec_sha and cand_sha and rec_sha != cand_sha:
                    m_hits += 1
                    digest_mism += 1
                    note = f"record_sha_mismatch:{rec_sha[:16]}!={cand_sha[:16]}"
                    if len(anomalies) < 200:
                        anomalies.append(
                            {
                                "type": "digest_mismatch_with_record",
                                "path": cand_by_norm[np].get("source_path"),
                                "artifact": artifact_rel,
                                "record_sha256": rec_sha,
                                "candidate_sha256": cand_sha,
                            }
                        )
                _add_protection(
                    np,
                    artifact_rel=artifact_rel,
                    consumers=consumers,
                    dep_type=dep_type,
                    requires_physical_body=True,
                    cas_fallback_supported=False,
                    frozen=frozen,
                    verification_status="verified_protected",
                    record_status=status,
                    competition=comp,
                    fin_contracts=fin,
                    unfin_contracts=unfin,
                    note=note,
                )

        # Conservative check for dynamically derived candle_requests not listed in evidence[].
        for cr in rec.get("candle_requests") or []:
            if not isinstance(cr, dict):
                continue
            series = cr.get("series")
            ticker = cr.get("ticker")
            req_ts = cr.get("request_ts")
            if not series or not ticker or req_ts is None:
                continue
            try:
                url, params = D.candle_request(str(series), str(ticker), int(req_ts))
                ckey = request_key(url, params)
            except Exception:  # noqa: BLE001
                continue
            if ("kalshi", ckey) in ev_keys:
                continue
            for rbase, _is_redir in roots:
                bp = os.path.join(str(rbase), "kalshi", ckey[:2], f"{ckey}.body")
                np = _norm_path(bp)
                if np not in cand_by_norm:
                    continue
                hits += 1
                d_hits += 1
                dyn_extra += 1
                ref_paths_other.add(np)
                _add_protection(
                    np,
                    artifact_rel=artifact_rel,
                    consumers=consumers,
                    dep_type="dynamic_candle_request",
                    requires_physical_body=True,
                    cas_fallback_supported=False,
                    frozen=frozen,
                    verification_status="unresolved_conservative_protect",
                    record_status=status,
                    competition=comp,
                    note=f"candle_request_missing_from_evidence_list:{ticker}",
                )
        return hits, d_hits, r_hits, m_hits

    accepted_consumers = [
        "SavedEvidence.get",
        "replay.check_evidence",
        "scoring.score.verify_source",
        "scoring.fitted_check.run",
        "ops.backup._evidence_refs",
    ]
    attempt_consumers = ["replay.check_evidence", "ops.backup._evidence_refs"]
    snapshot_consumers = ["challenger.diagnose.recover_capture_history", "SavedEvidence.get"]

    acc_scanned = acc_zero = acc_bad = acc_non_dict = acc_in_cand = acc_ref_recs = 0
    acc_missing_ev: Counter[str] = Counter()
    comps: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    fin_total = unfin_total = unfin_recs = 0
    sample_records: list[dict[str, Any]] = []
    protected_samples: list[dict[str, Any]] = []
    seen_sample_paths: set[str] = set()
    seen_sample_runs: set[str] = set()
    dyn_extra = redir_hits = digest_mism = 0

    def _maybe_collect_protected_sample(rec: dict[str, Any], artifact_path: str) -> None:
        if len(protected_samples) >= protected_sample_limit:
            return
        if rec.get("status") != "WINDOW_CAPTURE":
            return
        rid = str(rec.get("run_id") or "")
        if not rid or rid in seen_sample_runs:
            return
        for e in rec.get("evidence") or []:
            if not isinstance(e, dict):
                continue
            key = str(e.get("key") or "")
            src = str(e.get("source") or "kalshi")
            url = e.get("url")
            params = e.get("params") if isinstance(e.get("params"), dict) else {}
            sha = str(e.get("sha256") or "").lower()
            if not key or not url or not sha or len(key) < 2:
                continue
            bp = ev_root / rid / src / key[:2] / f"{key}.body"
            np = _norm_path(bp)
            if np in seen_sample_paths:
                continue
            seen_sample_paths.add(np)
            seen_sample_runs.add(rid)
            protected_samples.append(
                {
                    "run_id": rid,
                    "record_path": artifact_path,
                    "canonical_path": str(bp),
                    "norm_key": np,
                    "in_candidate_runs": rid in cand_runs,
                    "entry": {
                        "key": key,
                        "source": src,
                        "url": url,
                        "params": params,
                        "status": e.get("status", 200),
                        "sha256": sha,
                        "bytes": e.get("bytes", 0),
                    },
                }
            )
            return

    # 1. capture_v2/accepted (unfiltered)
    for fpath, sz in _iter_json_files(cap_dir / "accepted"):
        acc_scanned += 1
        if sz == 0:
            acc_zero += 1
            _record_unresolved("accepted", fpath, "zero_byte_json", None)
            continue
        try:
            with open(fpath, "rb") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            acc_bad += 1
            _record_unresolved("accepted", fpath, "unreadable_json", None)
            continue
        if not isinstance(rec, dict):
            acc_non_dict += 1
            _record_unresolved("accepted", fpath, "non_dict_json", None)
            continue
        rid = str(rec.get("run_id") or "")
        st = str(rec.get("status") or "unknown")
        if not rid:
            _record_unresolved("accepted", fpath, "missing_run_id", None)
            continue
        # Collect live protected samples (prioritizing candidate_runs; also keep general fallback)
        if rid in cand_runs or not cand_runs:
            _maybe_collect_protected_sample(rec, fpath)
        if rid not in cand_runs:
            # Still check if an accepted record has a redirected evidence_root into raw_capture_v2/<cand_run>
            raw_er = rec.get("evidence_root")
            if isinstance(raw_er, str) and raw_er.strip():
                cand_er = Path(raw_er) if Path(raw_er).is_absolute() else (repo_res / raw_er)
                if _norm_path(cand_er).startswith(ev_root_norm):
                    rel_er = _safe_rel(Path(fpath), repo_res)
                    _inspect_record_evidence(
                        rec, artifact_rel=rel_er, kind="accepted", consumers=accepted_consumers, frozen=True
                    )
            continue
        acc_in_cand += 1
        evs = rec.get("evidence")
        if evs is None:
            acc_missing_ev[st] += 1
            if st in ("WINDOW_CAPTURE", "EARLY_SNAPSHOT"):
                _record_unresolved("accepted", fpath, f"missing_evidence_on_{st}", rid)
            continue
        if isinstance(evs, list) and not evs and st in ("WINDOW_CAPTURE", "EARLY_SNAPSHOT"):
            acc_missing_ev[f"{st}_empty"] += 1
            _record_unresolved("accepted", fpath, f"empty_evidence_on_{st}", rid)
            continue
        rel = _safe_rel(Path(fpath), repo_res)
        # Pre-check if any evidence key overlaps candidates before scanning score files
        fin, unfin = 0, 0
        raw_hits = False
        for e in evs if isinstance(evs, list) else []:
            if isinstance(e, dict):
                k = str(e.get("key") or "")
                s = str(e.get("source") or "kalshi")
                if len(k) >= 2 and _norm_path(os.path.join(str(ev_root), rid, s, k[:2], f"{k}.body")) in cand_by_norm:
                    raw_hits = True
                    break
        if raw_hits or rec.get("candle_requests") or rec.get("evidence_root"):
            if raw_hits:
                fin, unfin = _score_counts(rec)
            hits, _d, _r, _m = _inspect_record_evidence(
                rec,
                artifact_rel=rel,
                kind="accepted",
                consumers=accepted_consumers,
                frozen=True,
                fin=fin,
                unfin=unfin,
            )
            if hits:
                acc_ref_recs += 1
                comps[str(rec.get("competition") or "unknown")] += 1
                statuses[st] += 1
                if not raw_hits:
                    fin, unfin = _score_counts(rec)
                fin_total += fin
                unfin_total += unfin
                if unfin:
                    unfin_recs += 1
                if len(sample_records) < 10:
                    sample_records.append(
                        {
                            "path": fpath,
                            "run_id": rid,
                            "competition": rec.get("competition"),
                            "status": st,
                            "seed_evidence_hits": hits,
                        }
                    )

    # 2. capture_v2/attempts (unfiltered; detect zero-byte, unreadable, and folder/run_id mismatch)
    att_scanned = att_zero = att_zero_in = att_bad = att_bad_in = att_dir_mm = att_ref_recs = 0
    att_dir = cap_dir / "attempts"
    for fpath, sz in _iter_json_files(att_dir):
        att_scanned += 1
        try:
            rel_att = Path(fpath).relative_to(att_dir).parts
        except ValueError:
            rel_att = ()
        folder_run = rel_att[0] if len(rel_att) >= 2 else None
        if sz == 0:
            att_zero += 1
            if folder_run in cand_runs:
                att_zero_in += 1
                _record_unresolved("attempts", fpath, "zero_byte_json", folder_run)
            elif folder_run is None:
                _record_unresolved("attempts", fpath, "zero_byte_json_unscoped", None)
            continue
        try:
            with open(fpath, "rb") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            att_bad += 1
            if folder_run in cand_runs:
                att_bad_in += 1
                _record_unresolved("attempts", fpath, "unreadable_json", folder_run)
            elif folder_run is None:
                _record_unresolved("attempts", fpath, "unreadable_json_unscoped", None)
            continue
        if not isinstance(rec, dict):
            continue
        rid = str(rec.get("run_id") or "")
        if not rid and folder_run in cand_runs:
            _record_unresolved("attempts", fpath, "missing_run_id_in_attempt", folder_run)
            continue
        if folder_run and rid and rid != folder_run:
            att_dir_mm += 1
            if folder_run in cand_runs:
                _record_unresolved("attempts", fpath, f"dir_mismatch:{folder_run}!={rid}", folder_run)
            if rid in cand_runs:
                _record_unresolved("attempts", fpath, f"dir_mismatch:{folder_run}!={rid}", rid)
        if rid not in cand_runs and folder_run not in cand_runs:
            continue
        rel = _safe_rel(Path(fpath), repo_res)
        hits, _d, _r, _m = _inspect_record_evidence(
            rec, artifact_rel=rel, kind="attempts", consumers=attempt_consumers, frozen=False
        )
        if hits:
            att_ref_recs += 1

    # 3. capture_v2/runs/*.json (run-level summary check for candidate runs)
    runs_scanned = runs_zero = runs_bad = runs_in_cand = runs_with_ev = 0
    seen_run_files: set[str] = set()
    runs_dir = cap_dir / "runs"
    if check_runs and runs_dir.is_dir():
        for fpath, sz in _iter_json_files(runs_dir):
            runs_scanned += 1
            stem = Path(fpath).stem
            if sz == 0:
                runs_zero += 1
                if stem in cand_runs:
                    _record_unresolved("runs", fpath, "zero_byte_run_json", stem)
                continue
            if stem not in cand_runs:
                # Only parse candidate runs to keep scan proportional (non-candidate run files cannot reference cand_runs)
                continue
            seen_run_files.add(stem)
            try:
                with open(fpath, "rb") as fh:
                    rd = json.load(fh)
            except (OSError, ValueError):
                runs_bad += 1
                _record_unresolved("runs", fpath, "unreadable_run_json", stem)
                continue
            if not isinstance(rd, dict):
                runs_bad += 1
                _record_unresolved("runs", fpath, "non_dict_run_json", stem)
                continue
            runs_in_cand += 1
            if "evidence" in rd and rd["evidence"]:
                runs_with_ev += 1
                rel = _safe_rel(Path(fpath), repo_res)
                _inspect_record_evidence(
                    rd, artifact_rel=rel, kind="runs", consumers=["capture_v2.runs"], frozen=False
                )
    runs_missing = sorted(cand_runs - seen_run_files) if (check_runs and runs_dir.is_dir()) else []
    for mrun in runs_missing:
        _record_unresolved("runs", str(runs_dir / f"{mrun}.json"), "missing_run_summary_json", mrun)

    # 4. capture_v2_dev (check whether any dev record points to raw_capture_v2 / candidate runs)
    dev_scanned = dev_bad = dev_ref_recs = 0
    if check_dev and dev_dir.is_dir():
        for fpath, sz in _iter_json_files(dev_dir):
            dev_scanned += 1
            if sz <= 0:
                continue
            try:
                with open(fpath, "rb") as fh:
                    rec = json.load(fh)
            except (OSError, ValueError):
                dev_bad += 1
                continue
            if not isinstance(rec, dict):
                continue
            rid = str(rec.get("run_id") or "")
            raw_er = str(rec.get("evidence_root") or "")
            if rid in cand_runs or (raw_er and "raw_capture_v2" in raw_er and "raw_capture_v2_dev" not in raw_er):
                rel = _safe_rel(Path(fpath), repo_res)
                hits, _d, _r, _m = _inspect_record_evidence(
                    rec, artifact_rel=rel, kind="capture_v2_dev", consumers=["replay.check_evidence"], frozen=False
                )
                if hits:
                    dev_ref_recs += 1

    # 5. prospective_review_asof snapshot (challenger.diagnose.recover_capture_history)
    snap_present = snap_dir.is_dir()
    snap_scanned = snap_bad = snap_ref_recs = 0
    snap_min_run: str | None = None
    snap_max_run: str | None = None
    if scan_prospective_snapshot and snap_present:
        for fpath, sz in _iter_json_files(snap_dir):
            snap_scanned += 1
            if sz <= 0:
                continue
            try:
                with open(fpath, "rb") as fh:
                    rec = json.load(fh)
            except (OSError, ValueError):
                snap_bad += 1
                continue
            if not isinstance(rec, dict):
                continue
            rid = str(rec.get("run_id") or "")
            if rid:
                if snap_min_run is None or rid < snap_min_run:
                    snap_min_run = rid
                if snap_max_run is None or rid > snap_max_run:
                    snap_max_run = rid
            if rid not in cand_runs:
                continue
            rel = _safe_rel(Path(fpath), repo_res)
            hits, _d, _r, _m = _inspect_record_evidence(
                rec, artifact_rel=rel, kind="prospective_snapshot", consumers=snapshot_consumers, frozen=False
            )
            if hits:
                snap_ref_recs += 1

    # 6. Apply conservative run-level protection for any unresolved run.
    for rid, reasons in sorted(unresolved_runs.items()):
        for np in cand_by_run.get(rid, []):
            ref_paths_other.add(np)
            _add_protection(
                np,
                artifact_rel=reasons[0].split(":", 2)[-1] if reasons else "",
                consumers=["unresolved_run_dependency"],
                dep_type="unresolved_run_dependency",
                requires_physical_body=True,
                cas_fallback_supported=False,
                frozen=True,
                verification_status="unresolved_conservative_protect",
                note=";".join(reasons[:3]),
            )

    # 7. Shared-inode safety: if an unreferenced path shares an inode_key with a protected path, protect it too.
    shared_inode_added = 0
    for ik, nps in sorted(cand_by_inode.items()):
        if len(nps) <= 1:
            continue
        prot_peers = [p for p in nps if p in protected]
        if not prot_peers or len(prot_peers) == len(nps):
            continue
        for np in nps:
            if np not in protected:
                shared_inode_added += 1
                ref_paths_other.add(np)
                _add_protection(
                    np,
                    artifact_rel=cand_by_norm[prot_peers[0]].get("source_path", ""),
                    consumers=["shared_inode_with_protected"],
                    dep_type="shared_inode_with_protected",
                    requires_physical_body=True,
                    cas_fallback_supported=False,
                    frozen=protected[prot_peers[0]]["frozen"],
                    verification_status="verified_protected",
                    note=f"inode_key={ik}",
                )

    # Finalize protected records into JSON-serializable deterministic dicts.
    final_protected: dict[str, dict[str, Any]] = {}
    unresolved_prot_count = 0
    for np in sorted(protected):
        cur = protected[np]
        arts = sorted(cur["referencing_artifacts"])
        cons = sorted(cur["referencing_consumers"])
        dtypes = sorted(cur["dependency_types"])
        if cur["verification_status"] == "unresolved_conservative_protect":
            unresolved_prot_count += 1
        fin_c = cur["finalized_contracts"]
        unfin_c = cur["unfinalized_contracts"]
        if fin_c == 0 and unfin_c == 0:
            settle_state = "none_or_non_window"
        elif unfin_c == 0:
            settle_state = "all_finalized"
        else:
            settle_state = f"unfinalized:{unfin_c}"
        final_protected[np] = {
            "canonical_source_path": cur["canonical_source_path"],
            "run_id": cur["run_id"],
            "expected_digest": cur["expected_digest"],
            "source_allocated_bytes": cur["source_allocated_bytes"],
            "source_logical_bytes": cur["source_logical_bytes"],
            "referencing_artifact": arts[0] if arts else "",
            "referencing_artifacts": arts,
            "associated_record_count": len(arts),
            "referencing_consumer": cons[0] if cons else "",
            "referencing_consumers": cons,
            "dependency_type": dtypes[0] if len(dtypes) == 1 else "+".join(dtypes),
            "dependency_types": dtypes,
            "requires_physical_body": cur["requires_physical_body"],
            "cas_fallback_supported": cur["cas_fallback_supported"],
            "frozen": cur["frozen"],
            "verification_status": cur["verification_status"],
            "record_statuses": sorted(cur["record_statuses"]),
            "competitions": sorted(cur["competitions"]),
            "finalized_contracts": fin_c,
            "unfinalized_contracts": unfin_c,
            "settlement_state": settle_state,
            "notes": sorted(cur["notes"]),
            "future_compatibility_requirements": (
                "Retain physical .body path on C: until frozen sports_phase2_capture_v2 "
                "SavedEvidence/replay.check_evidence are served by a verified replay workspace "
                "on D: or a separately approved protocol update."
                if cur["frozen"]
                else "Retain physical .body path or resolve consumer/artifact dependency before retirement."
            ),
        }

    # Path-level vs digest-level sharing audit.
    prot_digests = {
        str(cand_by_norm[np].get("expected_source_digest") or "").lower()
        for np in final_protected
    }
    unref_digests: set[str] = set()
    unref_sharing_digest = 0
    ref_alloc = 0
    unref_alloc = 0
    for np, row in cand_by_norm.items():
        alloc = int(row.get("source_allocated_bytes") or 0)
        d = str(row.get("expected_source_digest") or "").lower()
        if np in final_protected:
            ref_alloc += alloc
        else:
            unref_alloc += alloc
            unref_digests.add(d)
            if d in prot_digests:
                unref_sharing_digest += 1
    shared_digests = prot_digests & unref_digests

    return {
        "protected": final_protected,
        "unresolved_runs": unresolved_runs,
        "unresolved_artifacts": unresolved_artifacts[:200],
        "unresolved_artifact_count": len(unresolved_artifacts),
        "has_unscoped_unresolved": has_unscoped_unresolved,
        "anomalies": anomalies,
        "sample_records": sample_records,
        "protected_samples": protected_samples,
        "stats": {
            "scanned_accepted_records": acc_scanned,
            "accepted_zero_byte": acc_zero,
            "accepted_unreadable": acc_bad,
            "accepted_non_dict": acc_non_dict,
            "accepted_in_candidate_runs": acc_in_cand,
            "accepted_missing_evidence_by_status": dict(sorted(acc_missing_ev.items())),
            "referencing_accepted_records": acc_ref_recs,
            "referencing_statuses": dict(sorted(statuses.items())),
            "referencing_competitions_count": len(comps),
            "referencing_top_competitions": comps.most_common(15),
            "scanned_attempt_records": att_scanned,
            "attempts_zero_byte": att_zero,
            "attempts_zero_byte_in_candidate_runs": att_zero_in,
            "attempts_unreadable": att_bad,
            "attempts_unreadable_in_candidate_runs": att_bad_in,
            "attempts_dir_mismatch": att_dir_mm,
            "referencing_attempt_records": att_ref_recs,
            "runs_scanned": runs_scanned,
            "runs_zero_byte": runs_zero,
            "runs_unreadable": runs_bad,
            "runs_in_candidate_runs": runs_in_cand,
            "runs_missing_for_candidates": len(runs_missing),
            "runs_with_evidence_key": runs_with_ev,
            "dev_scanned": dev_scanned,
            "dev_unreadable": dev_bad,
            "dev_referencing_records": dev_ref_recs,
            "snapshot_present": snap_present,
            "snapshot_scanned": snap_scanned,
            "snapshot_unreadable": snap_bad,
            "snapshot_min_run": snap_min_run,
            "snapshot_max_run": snap_max_run,
            "snapshot_referencing_records": snap_ref_recs,
            "dynamic_candle_extra_refs": dyn_extra,
            "redirected_evidence_root_refs": redir_hits,
            "digest_mismatch_with_record": digest_mism,
            "shared_inode_with_protected_added": shared_inode_added,
            "referenced_seed_bodies": len(final_protected),
            "referenced_seed_bodies_accepted": len(ref_paths_accepted),
            "referenced_seed_bodies_attempts": len(ref_paths_attempts),
            "referenced_seed_bodies_other": len(ref_paths_other),
            "unresolved_protected_bodies": unresolved_prot_count,
            "unreferenced_seed_bodies": len(cand_by_norm) - len(final_protected),
            "referenced_allocated_bytes": ref_alloc,
            "unreferenced_allocated_bytes": unref_alloc,
            "window_capture_finalized_contracts": fin_total,
            "window_capture_unfinalized_contracts": unfin_total,
            "window_capture_unfinalized_records": unfin_recs,
            "shared_digest_stats": {
                "unique_protected_digests": len(prot_digests),
                "unique_unreferenced_digests": len(unref_digests),
                "digests_shared_between_protected_and_unreferenced": len(shared_digests),
                "unreferenced_paths_sharing_digest_with_protected": unref_sharing_digest,
            },
        },
    }


def verify_protected_samples_live(
    protected_samples: list[dict[str, Any]],
    *,
    excluded_candidate_norms: set[str],
    evidence_root: Path,
) -> dict[str, Any]:
    """Verify sampled live protected ``.body`` paths remain present and readable by frozen readers."""
    ev_root = Path(evidence_root).resolve()
    results: list[dict[str, Any]] = []
    overlap_count = 0
    saved_ok = 0
    replay_ok = 0
    for sample in protected_samples:
        np = sample["norm_key"]
        in_target = np in excluded_candidate_norms
        if in_target:
            overlap_count += 1
        rid = sample["run_id"]
        entry = sample["entry"]
        run_root = ev_root / rid
        item: dict[str, Any] = {
            "run_id": rid,
            "canonical_path": sample["canonical_path"],
            "record_path": sample["record_path"],
            "in_target_manifest": in_target,
            "in_candidate_runs": bool(sample.get("in_candidate_runs")),
            "body_exists": Path(sample["canonical_path"]).is_file(),
        }
        try:
            raw_se = D.SavedEvidence(run_root, [entry]).get(entry["source"], entry["url"], entry["params"])
            item["saved_evidence_ok"] = hashlib.sha256(raw_se.body).hexdigest() == entry["sha256"]
        except (D.EvidenceError, EvidenceMissing, OSError) as exc:
            item["saved_evidence_ok"] = False
            item["saved_evidence_error"] = f"{type(exc).__name__}: {exc}"[:200]
        try:
            RP.check_evidence({"evidence": [entry]}, run_root)
            item["replay_check_evidence_ok"] = True
        except (RP.ReplayRefused, EvidenceMissing, OSError) as exc:
            item["replay_check_evidence_ok"] = False
            item["replay_check_evidence_error"] = f"{type(exc).__name__}: {exc}"[:200]
        if item["saved_evidence_ok"]:
            saved_ok += 1
        if item["replay_check_evidence_ok"]:
            replay_ok += 1
        results.append(item)
    ok = (
        overlap_count == 0
        and saved_ok == len(results)
        and replay_ok == len(results)
    )
    return {
        "n": len(results),
        "ok": ok,
        "overlap_with_target_manifest": overlap_count,
        "saved_evidence_ok": saved_ok,
        "replay_check_evidence_ok": replay_ok,
        "samples": results,
    }


def scan_capture_v2_references(
    entries: list[dict[str, Any]],
    *,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
    prospective_snapshot_dir: Path | None = None,
    scan_prospective_snapshot: bool = True,
) -> dict[str, Any]:
    """Count candidate ``.body`` entries referenced by capture_v2 and snapshot records."""
    idx = build_protected_reference_index(
        entries,
        repo_root=repo_root,
        evidence_root=evidence_root,
        capture_dir=capture_dir,
        prospective_snapshot_dir=prospective_snapshot_dir,
        scan_prospective_snapshot=scan_prospective_snapshot,
    )
    out = dict(idx["stats"])
    out["sample_records"] = idx["sample_records"]
    out["has_unscoped_unresolved"] = idx["has_unscoped_unresolved"]
    out["unresolved_runs"] = idx["unresolved_runs"]
    out["unresolved_artifact_count"] = idx["unresolved_artifact_count"]
    out["unresolved_artifacts"] = idx["unresolved_artifacts"]
    out["anomalies"] = idx["anomalies"]
    out["protected_samples"] = idx["protected_samples"]
    return out


def simulate_body_exclusion_samples(
    entries: list[dict[str, Any]],
    *,
    evidence_root: Path,
    archive_blobs_root: Path,
    scratch_dir: Path,
    max_samples: int = 8,
) -> dict[str, Any]:
    """Copy representative sibling ``.meta.json`` (without ``.body``) into scratch and test readers."""
    sim_root = scratch_dir / "sim_exclusion"
    if sim_root.exists():
        shutil.rmtree(sim_root, ignore_errors=True)
    sim_root.mkdir(parents=True, exist_ok=True)

    # Pick spread across entries including distinct sources/digests
    picks: list[dict[str, Any]] = []
    seen_d: set[str] = set()
    step = max(1, len(entries) // max_samples)
    for row in entries[::step]:
        d = str(row["expected_source_digest"]).lower()
        if d in seen_d:
            continue
        seen_d.add(d)
        picks.append(row)
        if len(picks) >= max_samples:
            break

    results: list[dict[str, Any]] = []
    ev_root = evidence_root.resolve()
    old_env = os.environ.get("KALSHI_ARCHIVE_DIR")
    # archive_blobs_root is <archive_dir>/sports/evidence_blobs_v1
    inferred_archive_dir = archive_blobs_root.parent.parent
    try:
        os.environ["KALSHI_ARCHIVE_DIR"] = str(inferred_archive_dir)
        for row in picks:
            sp = Path(row["source_path"]).resolve()
            mp = sp.parent / (sp.name[:-5] + ".meta.json")
            digest = str(row["expected_source_digest"]).lower()
            rel = sp.relative_to(ev_root)
            run_id, source, kk, fname = rel.parts
            key = fname[:-5]
            dst_meta = sim_root / run_id / source / kk / f"{key}.meta.json"
            dst_body = sim_root / run_id / source / kk / f"{key}.body"
            if not mp.is_file():
                results.append(
                    {
                        "source_path": str(sp),
                        "run_id": run_id,
                        "source": source,
                        "key": key,
                        "sha256": digest,
                        "meta_missing": True,
                        "read_evidence_payload_ok": False,
                        "read_evidence_payload_error": f"meta missing: {mp}",
                    }
                )
                continue
            dst_meta.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(mp, dst_meta)
            assert not dst_body.exists()
            meta = json.loads(dst_meta.read_text(encoding="utf-8"))
            url = meta.get("url")
            params = meta.get("params") or {}

            item: dict[str, Any] = {
                "source_path": str(sp),
                "run_id": run_id,
                "source": source,
                "key": key,
                "sha256": digest,
            }
            # 1. read_evidence_payload (explicit archive_blobs_root)
            try:
                got = read_evidence_payload(
                    dst_body, dst_meta, expected_sha256=digest, absolute_blob_root=archive_blobs_root
                )
                item["read_evidence_payload_ok"] = hashlib.sha256(got).hexdigest() == digest
            except Exception as exc:  # noqa: BLE001
                item["read_evidence_payload_ok"] = False
                item["read_evidence_payload_error"] = f"{type(exc).__name__}: {exc}"[:200]

            # 2. Fetcher.cached (uses KALSHI_ARCHIVE_DIR fallback)
            if url:
                try:
                    f = Fetcher(root=sim_root / run_id, cache_only=True)
                    raw = f.cached(source, url, params if params else None)
                    item["fetcher_cached_ok"] = (
                        raw is not None and hashlib.sha256(raw.body).hexdigest() == digest
                    )
                    if raw is None and params == {}:
                        raw2 = f.cached(source, url, {})
                        item["fetcher_cached_ok"] = (
                            raw2 is not None and hashlib.sha256(raw2.body).hexdigest() == digest
                        )
                except Exception as exc:  # noqa: BLE001
                    item["fetcher_cached_ok"] = False
                    item["fetcher_cached_error"] = f"{type(exc).__name__}: {exc}"[:200]
            else:
                item["fetcher_cached_ok"] = None

            # 3. SavedEvidence.get (expected to fail if frozen .body-only)
            if url:
                rec_key = request_key(url, params)
                entry = {
                    "key": rec_key,
                    "source": source,
                    "url": url,
                    "params": params,
                    "status": meta.get("status", 200),
                    "sha256": digest,
                    "bytes": meta.get("bytes", 0),
                }
                if rec_key == key:
                    try:
                        raw_se = D.SavedEvidence(sim_root / run_id, [entry]).get(source, url, params)
                        item["saved_evidence_ok"] = hashlib.sha256(raw_se.body).hexdigest() == digest
                    except (D.EvidenceError, EvidenceMissing, OSError) as exc:
                        item["saved_evidence_ok"] = False
                        item["saved_evidence_error"] = f"{type(exc).__name__}: {exc}"[:200]
                    # 4. replay.check_evidence
                    try:
                        RP.check_evidence({"evidence": [entry]}, sim_root / run_id)
                        item["replay_check_evidence_ok"] = True
                    except (RP.ReplayRefused, EvidenceMissing, OSError) as exc:
                        item["replay_check_evidence_ok"] = False
                        item["replay_check_evidence_error"] = f"{type(exc).__name__}: {exc}"[:200]
                else:
                    item["saved_evidence_ok"] = None
                    item["replay_check_evidence_ok"] = None
            results.append(item)
    finally:
        if old_env is None:
            os.environ.pop("KALSHI_ARCHIVE_DIR", None)
        else:
            os.environ["KALSHI_ARCHIVE_DIR"] = old_env

    return {
        "n": len(results),
        "scratch_dir": str(sim_root),
        "read_evidence_payload_ok": sum(1 for r in results if r.get("read_evidence_payload_ok")),
        "fetcher_cached_ok": sum(1 for r in results if r.get("fetcher_cached_ok")),
        "saved_evidence_ok": sum(1 for r in results if r.get("saved_evidence_ok")),
        "saved_evidence_failed": sum(1 for r in results if r.get("saved_evidence_ok") is False),
        "replay_check_evidence_ok": sum(1 for r in results if r.get("replay_check_evidence_ok")),
        "replay_check_evidence_failed": sum(
            1 for r in results if r.get("replay_check_evidence_ok") is False
        ),
        "samples": results,
    }


def verify_reference_compatibility(
    entries: list[dict[str, Any]],
    *,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
    prospective_snapshot_dir: Path | None = None,
    archive_blobs_root: Path,
    scratch_dir: Path,
    max_samples: int = 8,
) -> dict[str, Any]:
    """Run full non-destructive reference-compatibility assessment.

    Demonstrates both:
    - Protected live referenced bodies (outside ``entries``) remain accessible to
      frozen ``SavedEvidence.get`` and ``replay.check_evidence``.
    - Candidate unreferenced bodies remain recoverable via CAS-aware consumers
      (``read_evidence_payload`` and ``Fetcher.cached``) when ``.body`` is absent.
    """
    ev_root = evidence_root or (repo_root / "data/cache/sports/raw_capture_v2")
    consumers = inspect_consumer_capabilities()
    capture_scan = scan_capture_v2_references(
        entries,
        repo_root=repo_root,
        evidence_root=ev_root,
        capture_dir=capture_dir,
        prospective_snapshot_dir=prospective_snapshot_dir,
    )
    protected_samples = capture_scan.pop("protected_samples", [])
    target_norms = {
        _norm_path(str(e.get("canonical_path") or e.get("source_path") or ""))
        for e in entries
    }
    protected_check = verify_protected_samples_live(
        protected_samples,
        excluded_candidate_norms=target_norms,
        evidence_root=ev_root,
    )
    sim = simulate_body_exclusion_samples(
        entries,
        evidence_root=ev_root,
        archive_blobs_root=archive_blobs_root,
        scratch_dir=scratch_dir,
        max_samples=max_samples,
    )

    body_only_required = [
        c["name"] for c in consumers if c["required_for_seed"] and not c["supports_cas_without_body"]
    ]
    reasons: list[str] = []
    if sim["n"] > 0 and sim["read_evidence_payload_ok"] != sim["n"]:
        reasons.append("read_evidence_payload_simulated_exclusion_failed")
    fetcher_tested = [s for s in sim["samples"] if s.get("fetcher_cached_ok") is not None]
    if fetcher_tested and sim["fetcher_cached_ok"] != len(fetcher_tested):
        reasons.append("fetcher_cached_simulated_exclusion_failed")
    if capture_scan.get("has_unscoped_unresolved"):
        reasons.append("unscoped_unresolved_capture_v2_artifact")
    if capture_scan.get("unresolved_runs"):
        reasons.append(
            f"unresolved_run_dependencies: {len(capture_scan['unresolved_runs'])} runs "
            f"({sorted(capture_scan['unresolved_runs'])[:5]})"
        )
    if protected_check["n"] > 0 and not protected_check["ok"]:
        reasons.append(
            "protected_live_sample_verification_failed: "
            f"overlap={protected_check['overlap_with_target_manifest']} "
            f"saved_ok={protected_check['saved_evidence_ok']}/{protected_check['n']} "
            f"replay_ok={protected_check['replay_check_evidence_ok']}/{protected_check['n']}"
        )
    if capture_scan["referenced_seed_bodies"] > 0 and body_only_required:
        reasons.append(
            "required_body_only_consumers_reference_seed_bodies: "
            f"{capture_scan['referenced_seed_bodies']} seed files referenced by "
            f"{capture_scan['referencing_accepted_records']} accepted and "
            f"{capture_scan['referencing_attempt_records']} attempt records; "
            f"body-only consumers={body_only_required}"
        )

    blocked = bool(reasons)
    return {
        "schema": "kel_du1b3c_reference_compatibility_v1",
        "checked_at": _iso(),
        "ok": not blocked,
        "reference_blocked": blocked,
        "classification": "REFERENCE_BLOCKED" if blocked else "REFERENCE_COMPATIBLE",
        "reasons": reasons,
        "body_only_required_consumers": body_only_required,
        "consumers": consumers,
        "capture_v2_scan": capture_scan,
        "protected_sample_verification": protected_check,
        "simulated_exclusion": sim,
        "production_files_untouched": True,
    }
