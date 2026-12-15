# DU-0 reclamation feasibility (2026-12-15)

RESEARCH_ONLY / NO_BET. **No deletion or conversion executed.** Separate verified numbers from assumptions.

## Verified now

| Item | Value | Source |
|---|---|---|
| Immediately reclaimable under current auth | **0.0 GiB** | P13 `10_immediately_reclaimable...` |
| Body retirement authorized | **false** | `source_retirement_proposal.json` / P13 |
| Blobs relocated to D: (not deleted) | **79.401 GiB / 261,958 files** | robocopy 2026-12-15 |
| C: free after moves / other activity | **85.4655 GiB** | watcher 15:40Z |
| D: free | **159.8927 GiB** | same |
| D: raw_capture_v2 skeleton | **1,641 empty dirs / 0 files** | DU-0 census |
| Prospective archive verify | 846/846 Mode A+B | 2026-11-30 |
| Independent off-volume backup | **false** | archive reliability / missing `kalshi-archive-backup` |
| Capture growth while paused | ~0 | tasks disabled |

## Historical measurements (not current free-space promises)

| Item | Value | Date |
|---|---|---|
| Body inventory logical sum | 114.4 GiB / 240,894 rows | 2026-11-04 |
| Estimated reclaim if bodies retired | 106.5 GiB logical | proposal |
| Post-NTFS allocated baseline | 57.6 GiB | 2026-11-12 |
| NTFS compress savings (allocated) | 37.93 GiB | 2026-11-17 |
| P13 raw_capture_v2 | logical 66.7 / alloc 33.6 GiB timed_out | 2026-11-30 |
| Inventory removed from C: after D: copy | 24.61 GiB | 2026-11-11 |

## Estimated footprints (labeled)

### Remaining Kalshi-specific on C: (physical)

| Component | Estimate | Certainty |
|---|---|---|
| raw_capture_v2 | alloc **≥ ~34 GiB** (P13 timed_out lower bound); logical higher | Medium — needs full alloc recount in DU-1B |
| evidence_blobs_v1 | **~0 on C:** (junction) | High |
| v3 CAS blobs | **~5.6 GiB** | High (P13 complete) |
| sports journals/scores/normalized | **~6.9 GiB** logical | High (DU-0 complete walk) |
| results/ | **~1.5 GiB** | High |
| settlement + challenger + candles + weather + logs | **~0.8 GiB** | High–medium |
| **C: Kalshi subtotal (order)** | **≳ 45–50+ GiB** excluding unknowns | Medium |

Unknowns: exact current allocated `raw_capture_v2` after NTFS; any other cache dirs not listed; `.venv` / git size (usually small vs evidence).

### Combined C:+D: Kalshi (order of magnitude)

| Component | GiB | Notes |
|---|---|---|
| D: evidence_blobs_v1 | 79.4 | Robocopy |
| D: kalshi-archive CAS | ~2–? | Timed_out historically; may overlap digests |
| D: inventory preserve | ~24.6 historical copy size | Confirm current |
| D: empty skeleton | ~0 | |
| C: remaining (above) | ≳45–50 | |
| **Combined rough** | **≳ 150–160+** if archive+preserve counted fully, or **≳ 125–140** if archive mostly duplicates blobs | **Uncertainty high** |

**Proposed combined target ≤150 GiB:** feasibility **conditional** on (a) not double-counting digest duplicates, and (b) **retiring** large raw after validated extracts — relocation alone likely **fails** the target.

## Direct conversion vs relocation vs retain

| Approach | C: free impact | Combined impact | When appropriate |
|---|---|---|---|
| Verified relocate raw to D: | Positive | **Neutral / worse** if duplicate retained | TIER_1 sole copy move |
| Direct convert → validate → retire source | Positive | **Positive** if output ≪ source | Preferred for scores/caches |
| Temporary retain on C: | None | None | Blockers (pins, backup) |

Avoid intermediate full-size raw copy on D: unless exact-byte preservation requires it. Aborted robocopy must **not** be resumed as the strategy.

## Warehouse footprint expectation

Unknown until DU-2A measures actual ratios. Do **not** invent compression. Scores JSON (~4 GiB v2+v3) may or may not shrink in Parquet; gzip CAS bodies may not shrink further.

## Temporary workspace

Future bulk ops: preflight D: free ≥ 50 GiB reserve + predicted staging + spill + safety margin. Peak C: temp for bulk must be near zero (project scratch on D:).

## Steady-state growth

- Current: ~0 (paused).
- Historical v3: ~0.601 GiB/day footprint (P13) — **not** a resume recommendation.
- Resume criteria: see roadmap DU-7 (research need, budget, D:-only writes, retention) — free space alone insufficient.

## Protected / blockers

- No independent backup of unique evidence
- Retirement tokens not authorized
- Frozen protocol pins
- Same-volume archive/live blobs
- Hardcoded C: write paths
- Unfinished empty D: tree (confusion risk, not a backup)
