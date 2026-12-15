"""Bounded resumable C: physical inventory for DU-1B.

Skips evidence_blobs_v1 junction. Checkpoints progress to pilot reports.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT

from .measure import dir_footprint, free_bytes

# Class definitions: physical locations on C: (repo-relative unless absolute).
INVENTORY_CLASSES: list[dict[str, Any]] = [
    {
        "class_id": "raw_capture_v2",
        "rel": "data/cache/sports/raw_capture_v2",
        "formats": [".body", ".meta.json"],
        "notes": "Largest C: consumer; skip junctions; bodies are TIER_1 candidates",
        "time_budget_s": 90.0,
        "priority": 1,
    },
    {
        "class_id": "evidence_blobs_v3_cas",
        "rel": "data/cache/sports/evidence_blobs_v3_cas",
        "formats": [".gz", ""],
        "notes": "gzip CAS for v3",
        "time_budget_s": 45.0,
        "priority": 2,
    },
    {
        "class_id": "raw_capture_v3_cas",
        "rel": "data/cache/sports/raw_capture_v3_cas",
        "formats": [".meta.json", ".body"],
        "notes": "v3 metas + residual bodies",
        "time_budget_s": 45.0,
        "priority": 2,
    },
    {
        "class_id": "capture_v3_cas_scores",
        "rel": "data/sports/phase2/capture_v3_cas_scores",
        "formats": [".json"],
        "notes": "v3 score JSON",
        "time_budget_s": 45.0,
        "priority": 3,
    },
    {
        "class_id": "capture_v2_scores",
        "rel": "data/sports/phase2/capture_v2_scores",
        "formats": [".json"],
        "notes": "v2 score JSON",
        "time_budget_s": 45.0,
        "priority": 3,
    },
    {
        "class_id": "capture_v2_records",
        "rel": "data/sports/phase2/capture_v2",
        "formats": [".json"],
        "notes": "v2 capture journals/records (independent of scores)",
        "time_budget_s": 45.0,
        "priority": 3,
    },
    {
        "class_id": "capture_v3_cas_records",
        "rel": "data/sports/phase2/capture_v3_cas",
        "formats": [".json"],
        "notes": "v3 capture records",
        "time_budget_s": 30.0,
        "priority": 3,
    },
    {
        "class_id": "sports_normalized",
        "rel": "data/sports/normalized",
        "formats": [".jsonl", ".json"],
        "notes": "normalized sports datasets",
        "time_budget_s": 30.0,
        "priority": 4,
    },
    {
        "class_id": "sports_predictions",
        "rel": "data/sports/predictions",
        "formats": [".jsonl", ".json"],
        "notes": "prediction journals",
        "time_budget_s": 20.0,
        "priority": 4,
    },
    {
        "class_id": "candles",
        "rel": "data/cache/candles",
        "formats": [".json"],
        "notes": "historical candle cache",
        "time_budget_s": 20.0,
        "priority": 5,
    },
    {
        "class_id": "weather_cache",
        "rel": "data/cache/weather",
        "formats": [".json", ".bin", ".gz"],
        "notes": "weather HTTP caches",
        "time_budget_s": 20.0,
        "priority": 6,
    },
    {
        "class_id": "weather_phase7",
        "rel": "data/weather/phase7",
        "formats": [".json", ".jsonl"],
        "notes": "phase7 research data",
        "time_budget_s": 20.0,
        "priority": 6,
    },
    {
        "class_id": "results",
        "rel": "data/results",
        "formats": [".json", ".csv", ".parquet"],
        "notes": "research results",
        "time_budget_s": 20.0,
        "priority": 7,
    },
    {
        "class_id": "evidence_blobs_v1_junction_note",
        "rel": "data/cache/sports/evidence_blobs_v1",
        "formats": [],
        "notes": "JUNCTION to D: — do not count as C: physical; probe only",
        "time_budget_s": 5.0,
        "priority": 0,
        "junction_probe_only": True,
    },
]


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _is_reparse(path: Path) -> bool:
    try:
        import ctypes

        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        return attrs != 0xFFFFFFFF and bool(attrs & 0x400)
    except Exception:
        return path.is_symlink()


def recount_inventory(
    *,
    repo_root: Path = REPO_ROOT,
    checkpoint_path: Path | None = None,
    classes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """One bounded, resumable inventory pass. Writes checkpoint JSON if path given."""
    report: dict[str, Any] = {
        "schema": "kel_du1b_inventory_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "repo_root": str(repo_root),
        "free_space": {
            "c_free_bytes": free_bytes("C"),
            "d_free_bytes": free_bytes("D"),
        },
        "classes": [],
        "notes": [
            "evidence_blobs_v1 junction is not attributed to C: allocated bytes",
            "partial walks preserve progress; sizes are measured not invented",
        ],
    }

    prior: dict[str, Any] = {}
    if checkpoint_path and checkpoint_path.is_file():
        try:
            prior = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            prior = {}

    done_ids = {
        c.get("class_id")
        for c in (prior.get("classes") or [])
        if c.get("complete") and not c.get("partial")
    }

    for spec in sorted(classes or INVENTORY_CLASSES, key=lambda x: x.get("priority", 99)):
        cid = spec["class_id"]
        if cid in done_ids:
            # Carry forward completed class from checkpoint
            for prev in prior.get("classes") or []:
                if prev.get("class_id") == cid:
                    report["classes"].append(prev)
                    break
            continue

        root = repo_root / spec["rel"]
        entry: dict[str, Any] = {
            "class_id": cid,
            "rel": spec["rel"],
            "path": str(root),
            "formats": spec.get("formats"),
            "notes": spec.get("notes"),
            "measured_at": _iso(),
        }

        if spec.get("junction_probe_only"):
            entry["is_reparse_point"] = _is_reparse(root) if root.exists() else None
            entry["exists"] = root.exists()
            entry["attributed_to_c"] = False
            entry["logical_bytes"] = 0
            entry["allocated_bytes"] = 0
            entry["file_count"] = 0
            entry["complete"] = True
            entry["partial"] = False
            entry["note"] = "junction probe only — physical bytes live on D:"
            report["classes"].append(entry)
            _write_checkpoint(checkpoint_path, report)
            continue

        fp = dir_footprint(
            root,
            time_budget_s=float(spec.get("time_budget_s") or 30.0),
            skip_junctions=True,
        )
        entry.update(fp)
        entry["complete"] = not bool(fp.get("partial"))
        entry["date_coverage"] = _sample_date_hints(root, limit=50)
        report["classes"].append(entry)
        _write_checkpoint(checkpoint_path, report)

    report["finished_at"] = _iso()
    report["c_attributed_allocated_bytes"] = sum(
        int(c.get("allocated_bytes") or 0)
        for c in report["classes"]
        if c.get("attributed_to_c", True) and not c.get("junction_probe_only")
    )
    report["c_attributed_logical_bytes"] = sum(
        int(c.get("logical_bytes") or 0)
        for c in report["classes"]
        if c.get("attributed_to_c", True) and c.get("class_id") != "evidence_blobs_v1_junction_note"
    )
    report["partial_classes"] = [c["class_id"] for c in report["classes"] if c.get("partial")]
    _write_checkpoint(checkpoint_path, report)
    return report


def _sample_date_hints(root: Path, *, limit: int = 50) -> dict[str, Any]:
    if not root.exists():
        return {"sample_names": [], "note": "missing"}
    names: list[str] = []
    try:
        for i, p in enumerate(root.rglob("*")):
            if i > 5000:
                break
            if p.is_file():
                names.append(p.name)
                if len(names) >= limit:
                    break
    except OSError:
        pass
    return {"sample_file_names": names[:20], "sampled": len(names)}


def _write_checkpoint(path: Path | None, report: dict[str, Any]) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
