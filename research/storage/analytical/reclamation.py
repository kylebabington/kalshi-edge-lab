"""Ranked reclamation queue from inventory + conversion benchmarks.

Does not authorize retirement. RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_reclamation_queue(
    *,
    inventory: dict[str, Any],
    conversion_results: list[dict[str, Any]],
    body_assessment: dict[str, Any] | None,
    c_free_bytes: int | None,
    c_preferred_bytes: int = 100 * 1024**3,
) -> dict[str, Any]:
    need = None
    if c_free_bytes is not None:
        need = max(0, c_preferred_bytes - int(c_free_bytes))

    by_class = {c.get("class_id"): c for c in inventory.get("classes") or []}
    conv_by_id = {r.get("candidate_id"): r for r in conversion_results}

    queue: list[dict[str, Any]] = []

    def add(
        *,
        rank_hint: int,
        class_id: str,
        path: str,
        physical: int,
        tier: str,
        deps: list[str],
        duplicates: str,
        replacement: str,
        sample_efficiency: dict[str, Any] | None,
        extrapolated: bool,
        uncertainty: str,
        backup: str,
        validation: str,
        blockers: list[str],
        next_action: str,
        auth: str,
        technical_blockers: list[str] | None = None,
        evidence_blockers: list[str] | None = None,
        policy_blockers: list[str] | None = None,
    ) -> None:
        retained_d = 0
        if sample_efficiency:
            retained_d = int(sample_efficiency.get("additional_retained_d_bytes") or 0)
            # Extrapolate carefully
            src_s = int(sample_efficiency.get("source_allocated_bytes") or 0)
            if extrapolated and src_s > 0 and physical > 0:
                scale = physical / src_s
                est_d = int(retained_d * scale)
                est_net = physical - est_d
            else:
                est_d = retained_d
                est_net = (
                    int(sample_efficiency.get("potential_net_combined_reduction_bytes") or 0)
                    if not extrapolated
                    else physical - retained_d
                )
        else:
            est_d = 0
            est_net = 0

        queue.append(
            {
                "rank_hint": rank_hint,
                "source_class": class_id,
                "source_location": path,
                "current_physical_allocated_bytes": physical,
                "preservation_tier": tier,
                "dependencies": deps,
                "existing_duplicate_or_archive": duplicates,
                "required_analytical_replacement": replacement,
                "measured_sample_efficiency": sample_efficiency,
                "estimated_replacement_footprint_bytes": est_d,
                "estimation_is_extrapolated": extrapolated,
                "uncertainty": uncertainty,
                "backup_requirements": backup,
                "required_validation": validation,
                "retirement_blockers": blockers,
                "blocker_categories": {
                    "technical": technical_blockers or [],
                    "missing_evidence": evidence_blockers or [],
                    "policy_authorization": policy_blockers
                    or ["authorized_to_delete_bodies_now=false / no retirement token"],
                },
                "potential_gross_c_recovery_bytes": physical,
                "potential_combined_physical_recovery_bytes": est_net if extrapolated else (
                    int(sample_efficiency.get("potential_net_combined_reduction_bytes") or 0)
                    if sample_efficiency
                    else None
                ),
                "next_executable_action": next_action,
                "required_separate_authorization": auth,
                "verified_vs_extrapolated": "extrapolated" if extrapolated else "sample_measured",
            }
        )

    # Scores v3
    inv = by_class.get("capture_v3_cas_scores") or {}
    conv = conv_by_id.get("scores_v3") or {}
    add(
        rank_hint=10,
        class_id="capture_v3_cas_scores",
        path=str(inv.get("path") or "data/sports/phase2/capture_v3_cas_scores"),
        physical=int(inv.get("allocated_bytes") or 0),
        tier="TIER_3_RESEARCH_VALUE (partition-dependent; protect if pinned)",
        deps=["score_sha256 references", "prediction/evidence digests", "settlement refs"],
        duplicates="no full duplicate known; analytical parquet is new derived copy",
        replacement="sports_scores_v3 parquet on D: warehouse",
        sample_efficiency=conv.get("benchmark"),
        extrapolated=True,
        uncertainty="high until full-class conversion + dependency scan",
        backup="validated analytical set may be independently protectable; raw JSON still needed until policy accepts TIER_3",
        validation="full-class analytical equivalence + pin scan",
        blockers=[
            "retirement authorization false",
            "full conversion not done",
            "dependency scan incomplete",
        ],
        next_action="DU-2: convert remaining v3 score partitions; scan frozen pins",
        auth="class-specific retirement authorization after validation",
        technical_blockers=["full-class conversion pending"],
        evidence_blockers=["pin/dependency scan incomplete"],
    )

    inv = by_class.get("capture_v2_scores") or {}
    conv = conv_by_id.get("scores_v2") or {}
    add(
        rank_hint=20,
        class_id="capture_v2_scores",
        path=str(inv.get("path") or "data/sports/phase2/capture_v2_scores"),
        physical=int(inv.get("allocated_bytes") or 0),
        tier="TIER_3_RESEARCH_VALUE (partition-dependent)",
        deps=["source_record_sha256", "settlement_evidence", "protocol pins"],
        duplicates="none verified as independent",
        replacement="sports_scores_v2 parquet",
        sample_efficiency=conv.get("benchmark"),
        extrapolated=True,
        uncertainty="high",
        backup="analytical backup feasible if accepted as research SoR",
        validation="full-class equivalence; do not merge with v3",
        blockers=["retirement authorization false", "full conversion pending"],
        next_action="Convert remaining v2 scores; separate from journals",
        auth="separate retirement auth",
        technical_blockers=["full-class conversion pending"],
    )

    inv = by_class.get("capture_v2_records") or {}
    conv = conv_by_id.get("capture_records") or {}
    add(
        rank_hint=25,
        class_id="capture_v2_records",
        path=str(inv.get("path") or "data/sports/phase2/capture_v2"),
        physical=int(inv.get("allocated_bytes") or 0),
        tier="TIER_2_LOSSLESS_INFORMATION (+ linked TIER_1 bodies)",
        deps=["evidence[] sha256 pins to raw_capture_v2", "record_sha256"],
        duplicates="none",
        replacement="sports_capture_records parquet (analytical; nested evidence JSON retained as text)",
        sample_efficiency=conv.get("benchmark"),
        extrapolated=True,
        uncertainty="medium-high; nested evidence may need TIER_1 bodies",
        backup="records alone insufficient if bodies required for replay",
        validation="replay dependency audit per record",
        blockers=["linked body TIER_1 deps", "retirement auth false"],
        next_action="Map evidence digests to CAS; classify partitions",
        auth="separate",
        evidence_blockers=["raw body pins may still be required"],
    )

    inv = by_class.get("candles") or {}
    conv = conv_by_id.get("candles") or {}
    add(
        rank_hint=40,
        class_id="candles",
        path=str(inv.get("path") or "data/cache/candles"),
        physical=int(inv.get("allocated_bytes") or 0),
        tier="TIER_3_RESEARCH_VALUE (historical candles not freely rebuildable)",
        deps=["research quote_at_cutoff consumers"],
        duplicates="none",
        replacement="candles parquet",
        sample_efficiency=conv.get("benchmark"),
        extrapolated=True,
        uncertainty="low-medium (small class)",
        backup="parquet may be independently protectable",
        validation="spread/OHLC analytical equivalence",
        blockers=["retirement auth false", "rebuildability uncertain"],
        next_action="Full candle convert if reclaim worth ops cost",
        auth="separate",
        technical_blockers=["small absolute reclaim"],
    )

    # raw_capture_v2 — prominent
    inv = by_class.get("raw_capture_v2") or {}
    body_agg = (body_assessment or {}).get("aggregate") or {}
    meta_conv = conv_by_id.get("raw_capture_v2_meta") or {}
    physical = int(inv.get("allocated_bytes") or 0)
    a_frac = float(body_agg.get("approach_a_fraction") or 0)
    add(
        rank_hint=1,
        class_id="raw_capture_v2_bodies",
        path=str(inv.get("path") or "data/cache/sports/raw_capture_v2"),
        physical=physical,
        tier="MIXED: verified CAS hits may satisfy TIER_1 via existing copy; others remain TIER_1 on C:",
        deps=[
            "sha256 pins from capture records/scores",
            "frozen replay",
            "meta.storage descriptors",
        ],
        duplicates=(
            f"sample approach_a exact-byte verified fraction={a_frac}; "
            "D: evidence_blobs_v1 / archive may hold digests (same-volume ≠ independent backup)"
        ),
        replacement=(
            "Prefer resolve-to-CAS for exact bytes; analytical meta + body_extract parquet for research; "
            "do not treat hash-only as byte replacement"
        ),
        sample_efficiency={
            **(meta_conv.get("benchmark") or {}),
            "body_sample_allocated_bytes": body_agg.get("source_allocated_bytes"),
            "body_sample_approach_a_fraction": a_frac,
            "additional_retained_d_bytes": int(body_agg.get("approach_c_output_bytes") or 0)
            + int((meta_conv.get("benchmark") or {}).get("additional_retained_d_bytes") or 0),
            "potential_net_combined_reduction_bytes": None,
        },
        extrapolated=True,
        uncertainty=(
            "very high for full class; sample CAS hit rate may not generalize; "
            "inventory walk may be partial"
        ),
        backup=(
            "Independent off-volume backup of unique exact evidence still required before "
            "irreversible retirement; analytical extracts are not exact-byte backups"
        ),
        validation=(
            "digest-complete inventory vs CAS/archive; pin reference integrity; "
            "per-partition approach A/B/C decision"
        ),
        blockers=[
            "authorized_to_delete_bodies_now=false",
            "independent backup missing",
            "unknown fraction without CAS copy",
            "frozen protocol replay deps",
            inv.get("partial") and "inventory partial" or None,
        ],
        next_action=(
            "DU-2C-prep: complete allocated recount; build digest set difference "
            "C: bodies vs D: CAS/archive; classify retireable vs must-retain partitions"
        ),
        auth="explicit body-retirement authorization + off-volume backup policy",
        technical_blockers=[
            "partial inventory" if inv.get("partial") else "full digest reconciliation pending",
            "no parallel full convert within 2 GiB pilot budget",
        ],
        evidence_blockers=[
            "bodies without verified CAS copy remain unique exact evidence",
            "hash alone does not replace bytes",
        ],
        policy_blockers=[
            "retirement token false",
            "same-volume D: archive not independent backup",
        ],
    )

    # Filter None blockers
    for item in queue:
        item["retirement_blockers"] = [b for b in item["retirement_blockers"] if b]

    queue.sort(key=lambda x: (-int(x["current_physical_allocated_bytes"] or 0), x["rank_hint"]))
    for i, item in enumerate(queue, 1):
        item["rank"] = i

    # Path to 15 GiB / 100 GiB free
    total_potential = sum(int(x["current_physical_allocated_bytes"] or 0) for x in queue)
    scores_potential = sum(
        int(x["current_physical_allocated_bytes"] or 0)
        for x in queue
        if x["source_class"] in ("capture_v3_cas_scores", "capture_v2_scores", "candles")
    )
    pathway = {
        "c_free_bytes": c_free_bytes,
        "c_preferred_bytes": c_preferred_bytes,
        "bytes_needed_for_100gib_free": need,
        "fifteen_gib_bytes": 15 * 1024**3,
        "credible_15gib_path": None,
        "explanation": "",
        "best_attainable_next_target_bytes": None,
    }
    # Credible path: raw_capture is the only class large enough alone; scores+journals help but may be <15
    raw_phys = int((by_class.get("raw_capture_v2") or {}).get("allocated_bytes") or 0)
    if raw_phys >= 15 * 1024**3:
        pathway["credible_15gib_path"] = True
        pathway["explanation"] = (
            f"raw_capture_v2 reports ~{raw_phys / 1024**3:.2f} GiB allocated on C: "
            f"(partial={bool((by_class.get('raw_capture_v2') or {}).get('partial'))}). "
            "A credible path to ≥15 GiB exists ONLY after digest reconciliation proves "
            "sufficient unique bytes are either (a) already exact-byte preserved in CAS with "
            "accepted policy, or (b) independently backed up, plus separate retirement auth. "
            "Sample conversion alone does not unlock retirement. "
            f"Scores/candles combined ~{scores_potential / 1024**3:.2f} GiB may contribute "
            "smaller reclaim after TIER_3 acceptance."
        )
        pathway["best_attainable_next_target_bytes"] = raw_phys
    elif total_potential >= 15 * 1024**3:
        pathway["credible_15gib_path"] = True
        pathway["explanation"] = (
            "Combined classes exceed 15 GiB allocated, but overlapping deps and incomplete "
            "inventory mean verified reclaimable bytes are not yet proven. "
            "Largest lever remains raw_capture_v2 after CAS reconciliation."
        )
        pathway["best_attainable_next_target_bytes"] = total_potential
    else:
        pathway["credible_15gib_path"] = False
        pathway["explanation"] = (
            f"Measured attributed C: candidates total ~{total_potential / 1024**3:.2f} GiB "
            f"(inventory may be partial). Not yet a verified ≥15 GiB reclaimable set. "
            "Complete raw_capture_v2 allocated recount and CAS digest diff before claiming 15 GiB."
        )
        pathway["best_attainable_next_target_bytes"] = total_potential

    return {
        "schema": "kel_du1b_reclamation_queue_v1",
        "research_only": True,
        "no_bet": True,
        "created_at": _iso(),
        "deletion_authorized": False,
        "pathway_to_100gib_free_c": pathway,
        "queue": queue,
        "overlap_notes": [
            "capture records pin evidence digests into raw_capture_v2 — do not double-count reclaim",
            "scores reference records/evidence — retiring scores does not free bodies",
            "evidence_blobs_v1 junction bytes are on D:, not C:",
            "meta and body files share directories but are distinct physical files",
        ],
    }
