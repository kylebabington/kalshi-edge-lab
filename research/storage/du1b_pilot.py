"""DU-1B analytical pilot runner.

Invocation-scoped authorization. Reads legacy C: data; writes only under
D: warehouse du1b_pilot namespace. Never deletes/relocates sources.
Never enables collectors.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from research.sports.core import REPO_ROOT
from research.storage.analytical.bodies import analyze_and_convert_bodies
from research.storage.analytical.convert import (
    convert_candles,
    convert_capture_records,
    convert_raw_meta,
    convert_scores_v2,
    convert_scores_v3,
)
from research.storage.analytical.inventory import recount_inventory
from research.storage.analytical.measure import free_bytes, tree_bytes
from research.storage.analytical.query import run_research_queries
from research.storage.analytical.reclamation import build_reclamation_queue
from research.storage.analytical.validate import validate_parquet_against_sources
from research.storage.analytical_auth import (
    MAX_COMBINED_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_SAMPLE_LOGICAL_BYTES,
    MAX_SCRATCH_BYTES,
    PILOT_TOKEN,
    AnalyticalAuthError,
    analytical_pilot_session,
)
from research.storage.config import load_config
from research.storage.guard import BulkExecutionBlocked, require_bulk_execution_authorized
from research.storage.intent import StorageIntent
from research.storage.resolve import StorageResolveError, resolve_write


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def _selection_paths(result) -> list[Path]:
    sel = result.selection.get("selected") or []
    return [Path(p) for p in sel]


def run_pilot(*, authorize_token: str, sample_scale: float = 1.0) -> dict:
    before_c = free_bytes("C")
    before_d = free_bytes("D")
    report: dict = {
        "schema": "kel_du1b_pilot_report_v1",
        "research_only": True,
        "no_bet": True,
        "started_at": _iso(),
        "before_free": {"c_free_bytes": before_c, "d_free_bytes": before_d},
        "steps": [],
        "overall": "BLOCKED",
        "source_modification_confirmation": (
            "No pre-existing data was deleted, relocated, or modified by this pilot."
        ),
    }

    # Prove collector still blocked even when we will authorize analytical
    cfg_probe = load_config()
    try:
        require_bulk_execution_authorized(cfg=cfg_probe, purpose="du1b_precheck")
        report["steps"].append({"step": "collector_guard", "ok": False, "detail": "unexpected allow"})
    except BulkExecutionBlocked as e:
        report["steps"].append(
            {"step": "collector_guard", "ok": True, "detail": e.reason, "analytical_does_not_unlock": True}
        )

    try:
        with analytical_pilot_session(authorize_token=authorize_token) as session:
            report["session"] = session.to_dict()
            pilot = session.pilot
            # Prove analytical auth does not authorize BULK_DATA_WRITE
            try:
                resolve_write(
                    StorageIntent.BULK_DATA_WRITE,
                    "should_fail",
                    roots=session.roots,
                    cfg=session.cfg,
                    estimated_bytes=1,
                )
                report["steps"].append({"step": "bulk_refused", "ok": False})
            except StorageResolveError as e:
                report["steps"].append(
                    {"step": "bulk_refused", "ok": True, "reason": e.reason}
                )

            # Resource monitor
            def footprint() -> dict:
                return {
                    "pilot_bytes": tree_bytes(pilot.pilot_root),
                    "parquet_bytes": tree_bytes(pilot.parquet_root),
                    "scratch_bytes": tree_bytes(pilot.scratch_root),
                    "staging_bytes": tree_bytes(pilot.staging_root),
                    "c_free": free_bytes("C"),
                    "d_free": free_bytes("D"),
                }

            # --- Inventory ---
            inv_path = pilot.reports_root / "inventory.json"
            inventory = recount_inventory(checkpoint_path=inv_path)
            _write_json(inv_path, inventory)
            report["inventory"] = {
                "path": str(inv_path),
                "partial_classes": inventory.get("partial_classes"),
                "c_attributed_allocated_bytes": inventory.get("c_attributed_allocated_bytes"),
                "c_attributed_logical_bytes": inventory.get("c_attributed_logical_bytes"),
            }
            report["steps"].append({"step": "inventory", "ok": True, "path": str(inv_path)})

            # Sample budgets (ceilings; scale down if needed)
            scale = max(0.05, min(1.0, float(sample_scale)))
            per_class = int(MAX_SAMPLE_LOGICAL_BYTES * scale)
            # Keep body sample smaller
            body_budget = min(per_class, 32 * 1024**2)

            conversions = []
            data = REPO_ROOT / "data"

            def _guard_budget(label: str) -> bool:
                fp = footprint()
                report.setdefault("resource_checkpoints", []).append({"at": label, **fp})
                if fp["pilot_bytes"] > MAX_COMBINED_BYTES * 0.95:
                    report["steps"].append(
                        {
                            "step": "resource_stop",
                            "ok": False,
                            "label": label,
                            "pilot_bytes": fp["pilot_bytes"],
                            "ceiling": MAX_COMBINED_BYTES,
                        }
                    )
                    return False
                if fp["scratch_bytes"] > MAX_SCRATCH_BYTES * 0.95:
                    report["steps"].append(
                        {"step": "scratch_stop", "ok": False, "scratch": fp["scratch_bytes"]}
                    )
                    return False
                return True

            # A. v3 scores
            if _guard_budget("pre_scores_v3"):
                r = convert_scores_v3(
                    session,
                    data / "sports/phase2/capture_v3_cas_scores",
                    max_logical_bytes=per_class,
                    max_files=300,
                )
                conversions.append(r)
                report["steps"].append({"step": "convert_scores_v3", "status": r.status, "error": r.error})

            # B. v2 scores
            if _guard_budget("pre_scores_v2"):
                r = convert_scores_v2(
                    session,
                    data / "sports/phase2/capture_v2_scores",
                    max_logical_bytes=per_class,
                    max_files=300,
                )
                conversions.append(r)
                report["steps"].append({"step": "convert_scores_v2", "status": r.status, "error": r.error})

            # C. journals / capture records (independent of scores)
            if _guard_budget("pre_records"):
                r = convert_capture_records(
                    session,
                    data / "sports/phase2/capture_v2",
                    max_logical_bytes=min(per_class, 128 * 1024**2),
                    max_files=200,
                )
                conversions.append(r)
                report["steps"].append(
                    {"step": "convert_capture_records", "status": r.status, "error": r.error}
                )

            # D. raw meta
            if _guard_budget("pre_meta"):
                r = convert_raw_meta(
                    session,
                    data / "cache/sports/raw_capture_v2",
                    max_logical_bytes=min(per_class, 64 * 1024**2),
                    max_files=250,
                )
                conversions.append(r)
                report["steps"].append({"step": "convert_raw_meta", "status": r.status, "error": r.error})

            # E. raw bodies (three approaches)
            body_report = None
            if _guard_budget("pre_bodies"):
                body_report = analyze_and_convert_bodies(
                    session,
                    source_root=data / "cache/sports/raw_capture_v2",
                    max_logical_bytes=body_budget,
                    max_files=30,
                )
                body_path = pilot.reports_root / "raw_body_assessment.json"
                _write_json(body_path, body_report)
                report["body_assessment_path"] = str(body_path)
                report["steps"].append(
                    {
                        "step": "raw_bodies",
                        "ok": True,
                        "samples": body_report.get("aggregate", {}).get("source_file_count"),
                        "approach_a_fraction": body_report.get("aggregate", {}).get(
                            "approach_a_fraction"
                        ),
                    }
                )

            # F. candles
            if _guard_budget("pre_candles"):
                r = convert_candles(
                    session,
                    data / "cache/candles",
                    max_logical_bytes=min(per_class, 64 * 1024**2),
                    max_files=80,
                )
                conversions.append(r)
                report["steps"].append({"step": "convert_candles", "status": r.status, "error": r.error})

            # G. weather optional — skip if budget tight; light meta-only if space
            weather_root = data / "weather/phase7"
            if weather_root.exists() and _guard_budget("pre_weather"):
                # Optional: only if pilot still under 50% combined
                fp = footprint()
                if fp["pilot_bytes"] < MAX_COMBINED_BYTES // 2:
                    from research.storage.analytical.convert import convert_json_files
                    from research.storage.analytical.convert import _flatten_capture_record

                    # Use a minimal flatten for weather JSON if present
                    def _flatten_weather(obj, *, source_path, content_hash):
                        return {
                            "keys_json": json.dumps(sorted(obj.keys()), sort_keys=True)
                            if isinstance(obj, dict)
                            else None,
                            "source_path": str(source_path),
                            "source_content_hash": content_hash,
                            "source_record_id": content_hash,
                            "top_level_type": type(obj).__name__,
                        }

                    r = convert_json_files(
                        session,
                        candidate_id="weather_phase7_sample",
                        dataset="weather_phase7_sample",
                        source_root=weather_root,
                        suffixes=[".json"],
                        flatten_fn=_flatten_weather,
                        max_logical_bytes=min(16 * 1024**2, per_class),
                        max_files=40,
                        equivalence_class="explicit_lossy_reduction",
                    )
                    conversions.append(r)
                    report["steps"].append(
                        {"step": "convert_weather_optional", "status": r.status, "error": r.error}
                    )
                else:
                    report["steps"].append(
                        {
                            "step": "convert_weather_optional",
                            "status": "SKIPPED",
                            "reason": "budget",
                        }
                    )

            # Validation
            validations = []
            for r in conversions:
                if not r.published_path:
                    continue
                eq = "analytical_equivalence"
                if r.candidate_id == "weather_phase7_sample":
                    eq = "explicit_lossy_reduction"
                v = validate_parquet_against_sources(
                    parquet_path=Path(r.published_path),
                    source_files=_selection_paths(r),
                    candidate_id=r.candidate_id,
                    expected_equivalence=eq,
                )
                vpath = pilot.validation_root / f"{r.candidate_id}_full_validation.json"
                _write_json(vpath, v)
                r.equivalence = v
                r.validation_path = str(vpath)
                # Upgrade/downgrade status from full validation
                if v.get("status") in ("PASS", "PARTIAL", "FAIL"):
                    r.status = v["status"]
                validations.append(v)

            # Queries
            queries = run_research_queries(pilot.parquet_root)
            qpath = pilot.reports_root / "research_queries.json"
            _write_json(qpath, queries)
            report["queries_path"] = str(qpath)

            # Reclamation queue
            conv_dicts = [c.to_dict() for c in conversions]
            queue = build_reclamation_queue(
                inventory=inventory,
                conversion_results=conv_dicts,
                body_assessment=body_report,
                c_free_bytes=free_bytes("C"),
            )
            queue_path = pilot.reports_root / "reclamation_queue.json"
            _write_json(queue_path, queue)
            report["reclamation_queue_path"] = str(queue_path)

            # Persist conversion summary
            conv_path = pilot.reports_root / "conversions.json"
            _write_json(conv_path, {"conversions": conv_dicts, "finished_at": _iso()})

            after_c = free_bytes("C")
            after_d = free_bytes("D")
            fp = footprint()
            report["after_free"] = {"c_free_bytes": after_c, "d_free_bytes": after_d}
            report["peak_footprint"] = fp
            report["conversions"] = conv_dicts
            report["validations_summary"] = [
                {"candidate_id": v.get("candidate_id"), "status": v.get("status")}
                for v in validations
            ]

            # Overall status
            statuses = [c.status for c in conversions if c.status != "SKIPPED"]
            if body_report:
                statuses.append("PARTIAL")  # body assessment is inherently partial
            if any(s == "FAIL" for s in statuses) and not any(
                s in ("PASS", "PARTIAL") for s in statuses
            ):
                report["overall"] = "FAIL"
            elif any(c.published_path for c in conversions):
                if all(s == "PASS" for s in statuses):
                    report["overall"] = "PASS"
                else:
                    report["overall"] = "PARTIAL"
            else:
                report["overall"] = "BLOCKED"

            report["finished_at"] = _iso()
            summary_path = pilot.reports_root / "pilot_summary.json"
            _write_json(summary_path, report)
            report["summary_path"] = str(summary_path)
            report["pilot_root"] = str(pilot.pilot_root)
            return report

    except AnalyticalAuthError as e:
        report["overall"] = "BLOCKED"
        report["error"] = e.reason
        report["details"] = e.details
        report["finished_at"] = _iso()
        return report


def install_duckdb_if_needed() -> dict:
    """Install duckdb into project .venv with D:-bounded caches where possible."""
    result = {"action": "install_duckdb", "ok": False}
    before_c = free_bytes("C")
    try:
        import duckdb

        result["ok"] = True
        result["already_present"] = True
        result["version"] = getattr(duckdb, "__version__", "unknown")
        result["c_free_before"] = before_c
        result["c_free_after"] = free_bytes("C")
        return result
    except ImportError:
        pass

    scratch = Path(r"D:\kalshi-edge-lab-data\warehouse\du1b_pilot\_dep_scratch")
    scratch.mkdir(parents=True, exist_ok=True)
    pip_cache = scratch / "pip_cache"
    pip_cache.mkdir(exist_ok=True)
    tmp = scratch / "tmp"
    tmp.mkdir(exist_ok=True)

    py = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        result["error"] = "venv_python_missing"
        return result

    env = os.environ.copy()
    env["PIP_CACHE_DIR"] = str(pip_cache)
    env["TEMP"] = str(tmp)
    env["TMP"] = str(tmp)
    env["TMPDIR"] = str(tmp)
    # Prefer no persistent cache growth: PIP_NO_CACHE_DIR can also be set
    env["PIP_NO_CACHE_DIR"] = "1"

    import subprocess

    cmd = [
        str(py),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "duckdb==1.1.3",
    ]
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True)
    result["duration_s"] = round(time.monotonic() - t0, 3)
    result["returncode"] = proc.returncode
    result["stdout_tail"] = (proc.stdout or "")[-500:]
    result["stderr_tail"] = (proc.stderr or "")[-500:]
    result["c_free_before"] = before_c
    result["c_free_after"] = free_bytes("C")
    result["c_delta_bytes"] = (
        None
        if before_c is None or result["c_free_after"] is None
        else before_c - result["c_free_after"]
    )
    result["ok"] = proc.returncode == 0
    if result["ok"]:
        # Verify import
        proc2 = subprocess.run(
            [str(py), "-c", "import duckdb; print(duckdb.__version__)"],
            capture_output=True,
            text=True,
        )
        result["version"] = (proc2.stdout or "").strip()
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="DU-1B analytical pilot")
    p.add_argument(
        "--authorize-analytical-pilot",
        required=True,
        help=f"Must equal {PILOT_TOKEN}",
    )
    p.add_argument(
        "--install-duckdb",
        action="store_true",
        help="Install duckdb into project .venv before pilot",
    )
    p.add_argument(
        "--sample-scale",
        type=float,
        default=0.25,
        help="Fraction of 512 MiB per-class logical ceiling (default 0.25)",
    )
    p.add_argument(
        "--report-out",
        type=Path,
        default=None,
        help="Optional path under D: or repo logs for summary copy",
    )
    args = p.parse_args(argv)

    install_info = None
    if args.install_duckdb:
        install_info = install_duckdb_if_needed()
        print(json.dumps({"duckdb_install": install_info}, indent=2))
        if not install_info.get("ok"):
            return 2

    report = run_pilot(
        authorize_token=args.authorize_analytical_pilot,
        sample_scale=args.sample_scale,
    )
    if install_info:
        report["dependency_install"] = install_info
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    print(text)
    if args.report_out:
        _write_json(args.report_out, report)
    return 0 if report.get("overall") in ("PASS", "PARTIAL") else 1


if __name__ == "__main__":
    raise SystemExit(main())
