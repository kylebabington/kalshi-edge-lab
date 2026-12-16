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
    ]


def scan_capture_v2_references(
    entries: list[dict[str, Any]],
    *,
    repo_root: Path = REPO_ROOT,
    evidence_root: Path | None = None,
    capture_dir: Path | None = None,
) -> dict[str, Any]:
    """Count seed ``.body`` entries referenced by capture_v2 accepted/attempt records."""
    ev_root = (evidence_root or (repo_root / "data/cache/sports/raw_capture_v2")).resolve()
    cap_dir = (capture_dir or (repo_root / "data/sports/phase2/capture_v2")).resolve()
    score_dir = (repo_root / "data/sports/phase2/capture_v2_scores/finalized").resolve()

    seed_keys: dict[tuple[str, str, str], dict[str, Any]] = {}
    seed_runs: set[str] = set()
    for row in entries:
        sp = Path(row["source_path"])
        try:
            rel = sp.resolve().relative_to(ev_root)
        except ValueError:
            rel = sp.relative_to(ev_root)
        if len(rel.parts) != 4 or not rel.parts[3].endswith(".body"):
            continue
        run_id, source, _kk, fname = rel.parts
        key = fname[:-5]
        seed_keys[(run_id, source, key)] = row
        seed_runs.add(run_id)

    ref_keys_accepted: set[tuple[str, str, str]] = set()
    ref_keys_attempts: set[tuple[str, str, str]] = set()
    comps: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    recs_accepted = 0
    recs_attempts = 0
    unfinalized_contracts = 0
    finalized_contracts = 0
    unfinalized_recs = 0
    sample_records: list[dict[str, Any]] = []
    scanned_accepted = 0
    scanned_attempts = 0

    candidates = ("frozen", "calibrated", "market", "blend")
    for kind in ("accepted", "attempts"):
        folder = cap_dir / kind
        if not folder.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(folder):
            if kind == "attempts":
                # attempts/<run_id>/... — skip unrelated run_ids quickly.
                rel_dp = Path(dirpath).relative_to(folder)
                if rel_dp.parts and rel_dp.parts[0] not in seed_runs:
                    continue
            for fn in filenames:
                if not fn.endswith(".json"):
                    continue
                fp = Path(dirpath) / fn
                try:
                    if fp.stat().st_size == 0:
                        continue
                    rec = json.loads(fp.read_bytes().decode("utf-8"))
                except (OSError, ValueError):
                    continue
                if kind == "accepted":
                    scanned_accepted += 1
                else:
                    scanned_attempts += 1
                if not isinstance(rec, dict):
                    continue
                rid = rec.get("run_id")
                if rid not in seed_runs:
                    continue
                hits = 0
                for ev in rec.get("evidence") or []:
                    t = (rid, ev.get("source") or "kalshi", ev.get("key") or "")
                    if t in seed_keys:
                        hits += 1
                        if kind == "accepted":
                            ref_keys_accepted.add(t)
                        else:
                            ref_keys_attempts.add(t)
                if not hits:
                    continue
                if kind == "accepted":
                    recs_accepted += 1
                    comps[str(rec.get("competition") or "unknown")] += 1
                    statuses[str(rec.get("status") or "unknown")] += 1
                    if rec.get("status") == "WINDOW_CAPTURE" and rec.get("mode") == "window":
                        todo = 0
                        for c in rec.get("contracts") or []:
                            cands = c.get("candidates") or {}
                            if not any(isinstance(cands.get(k), dict) and "p" in cands[k] for k in candidates):
                                continue
                            from research.sports.live import capture as CP

                            cluster = CP.safe(str(rec.get("cluster") or ""))
                            sp = score_dir / str(rec.get("competition")) / cluster / f"{c['ticker']}.json"
                            if sp.is_file():
                                finalized_contracts += 1
                            else:
                                unfinalized_contracts += 1
                                todo += 1
                        if todo:
                            unfinalized_recs += 1
                    if len(sample_records) < 10:
                        sample_records.append(
                            {
                                "path": str(fp),
                                "run_id": rid,
                                "competition": rec.get("competition"),
                                "status": rec.get("status"),
                                "seed_evidence_hits": hits,
                            }
                        )
                else:
                    recs_attempts += 1

    all_ref = ref_keys_accepted | ref_keys_attempts
    ref_alloc = sum(int(seed_keys[t].get("source_allocated_bytes") or 0) for t in all_ref)
    total_alloc = sum(int(r.get("source_allocated_bytes") or 0) for r in entries)
    return {
        "scanned_accepted_records": scanned_accepted,
        "scanned_attempt_records": scanned_attempts,
        "referenced_seed_bodies": len(all_ref),
        "referenced_seed_bodies_accepted": len(ref_keys_accepted),
        "referenced_seed_bodies_attempts": len(ref_keys_attempts),
        "unreferenced_seed_bodies": len(seed_keys) - len(all_ref),
        "referenced_allocated_bytes": ref_alloc,
        "unreferenced_allocated_bytes": total_alloc - ref_alloc,
        "referencing_accepted_records": recs_accepted,
        "referencing_attempt_records": recs_attempts,
        "referencing_statuses": dict(statuses),
        "referencing_competitions_count": len(comps),
        "referencing_top_competitions": comps.most_common(15),
        "window_capture_finalized_contracts": finalized_contracts,
        "window_capture_unfinalized_contracts": unfinalized_contracts,
        "window_capture_unfinalized_records": unfinalized_recs,
        "sample_records": sample_records,
    }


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
    archive_blobs_root: Path,
    scratch_dir: Path,
    max_samples: int = 8,
) -> dict[str, Any]:
    """Run full non-destructive reference-compatibility assessment."""
    ev_root = evidence_root or (repo_root / "data/cache/sports/raw_capture_v2")
    consumers = inspect_consumer_capabilities()
    capture_scan = scan_capture_v2_references(
        entries, repo_root=repo_root, evidence_root=ev_root, capture_dir=capture_dir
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
        "simulated_exclusion": sim,
        "production_files_untouched": True,
    }
