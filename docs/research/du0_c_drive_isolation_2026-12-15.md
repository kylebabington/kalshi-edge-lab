# DU-0 C: storage isolation and write-path audit (2026-12-15)

RESEARCH_ONLY / NO_BET. Design evaluation only. Production roots, TEMP/TMP, pagefile, admission thresholds, and collectors were **not** changed.

## Architectural targets (proposed future; feasibility)

| Target | Proposed | Feasible? | Evidence |
|---|---|---|---|
| C: preferred free | ≥ 100 GiB | **Achievable only after C: reclaim** | Now 85.5 GiB free; need ~15+ GiB more free without filling D: indefinitely |
| C: normal minimum | ≥ 75 GiB | **Met today** | 85.5 GiB free |
| Kalshi-specific C: footprint | ≤ 5 GiB | **Not met; requires DU-1A/B + conversion** | Remaining C: evidence/journals ≫ 5 GiB (raw_v2 alone tens of GiB) |
| D: reserve | ≥ 50 GiB + op workspace | **Met today** | 159.9 GiB free; personal D: use still competes |
| Combined Kalshi physical | ≤ 150 GiB | **Uncertain / likely unmet without retirement** | Blobs 79.4 + C: raw_v2 tens + journals ~7 + v3 ~6 + archive/preserve → near or over 150 if counted honestly |
| No uncontrolled C: bulk writes | Required | **Not enforced in code today** | Hardcoded `REPO_ROOT/data/...` paths; tempfile → Windows TEMP on C: |
| No silent D:→C: fallback | Required | **Not implemented** | Fail-closed design proposed below |

Moving all bulk to D: without retirement **fails** objective 3 (combined reduction).

## Legacy read roots vs active write roots

Changing `KALSHI_DATA_DIR` / `KALSHI_CACHE_DIR` alone does **not** isolate the system.

### What `load_roots()` covers

[research/storage/roots.py](../../research/storage/roots.py): `data_dir` ← `KALSHI_DATA_DIR` else `repo/data`; `cache_dir` ← `KALSHI_CACHE_DIR` else `data/cache`; archive ← CLI / `KALSHI_ARCHIVE_DIR` / `storage_policy.local.json`.

Used by storage migrate/verify/health paths. **Not** the sole path authority for sports/weather collectors.

### Hardcoded C: paths (would break or keep writing C: if only env changed)

Examples (non-exhaustive):

- [research/sports/core.py](../../research/sports/core.py): `RAW_ROOT`, `SPORTS_DATA`, `NORMALIZED`, `PREDICTIONS`, `RESULTS`, blob roots under `REPO_ROOT / "data" / ...`
- [research/sports/ops/v3/config.py](../../research/sports/ops/v3/config.py) and [research/sports/capture_v3/config.py](../../research/sports/capture_v3/config.py): capture/score/evidence/blob dirs
- [research/sports/manifest.py](../../research/sports/manifest.py): phase2 results/journals
- Weather: `cache.REPO_ROOT / "data" / "weather" / ...` in calibration, snapshots, phase modules
- Many scripts/API routes resolve `REPO_ROOT/data/...` directly

**Future architecture (do not implement in DU-0):**

| Root role | Purpose |
|---|---|
| Legacy read-only C: | Existing datasets remain readable during transition |
| Existing D: data | `kalshi-edge-lab-data`, archive, preserve |
| Protected immutable evidence | Never auto-delete; path may be on D: |
| D:-only active bulk-write | New captures, new CAS, new journals |
| D:-only temp/spill | Project-scoped TEMP for Kalshi processes; DuckDB spill |
| D:-only warehouse | Parquet/DuckDB |

Migration must preserve evidence path resolution order (legacy `.body` → local CAS → archive), frozen-protocol pins, and settlement joins. No orphaned records.

## Write-path audit

| Write class | Present location | Growth | Redirectable now? | Mechanism | Risk if mis-set | Proposed permanent | Fail-closed |
|---|---|---|---|---|---|---|---|
| Sports capture bodies/meta | C: raw_capture_v2 / v3 | High if resumed | Partial | Hardcoded + optional roots | Break replay | D: bulk-write | Refuse if D: bad |
| Evidence CAS v1 | D: via junction | High if resumed | Done for store | Junction | Broken junction → write fail or wrong volume | D: only; validate target | Verify volume serial |
| Evidence CAS v3 | C: | High if resumed | Needs code | Hardcoded | | D: | |
| Capture/score journals | C: data/sports | Medium–high | Needs code | Hardcoded | Lost UI/API | D: (bulk) | |
| Settlement evidence | C: | Medium | Needs code | Hardcoded | | D: | |
| Weather Phase 7 / calibration | C: data/weather | Low while paused | Needs code | Hardcoded | Break Phase 7 reproduce | D: for bulk; tiny pins careful | |
| HTTP caches (candles, weather, raw/) | C: data/cache | Medium | Partial via CACHE_DIR | Mixed | Cache miss storms | D: | |
| Inventory | Missing on C:; pages on D: preserve | | | | | D: read + controlled rebuild | |
| Storage logs / admission | C: data/logs/storage | Low | Should move bulk reports | Relative to repo | | Small OK on C:; large on D: | |
| Watcher / NTFS / p-reports | D: inventory-preserve | Low | Already D: | Absolute | | Stay D: | |
| `tempfile.TemporaryDirectory()` / `mkstemp` | **Windows TEMP on C:** (collectors, capture, measure_v3, challenger, weather ops) | Spikes | Needs `dir=` or process env | Project-scoped only | Silent C: fill | D: scratch | Refuse unset scratch |
| SQLite inventory reconcile | Temp under cache | Spike | Must force D: | Code | WAL on C: | D: scratch | |
| DuckDB / Parquet (future) | N/A | High | N/A | Must configure | Default C: disaster | D: only | Refuse if on C: |
| Pytest large artifacts | Often %TEMP% | Spike | pytest base tmp | | | D: for large | |
| Git / .venv | C: repo | Low if disciplined | N/A | | Large untracked | Stay C: within ≤5 GiB Kalshi budget | |
| Sports-state backup | `%USERPROFILE%\.kel` | Blocked oversized | backup_dir | | | Evaluate D:; not archive substitute | |
| Scheduled task CWD | Repo on C: | | Task env must set Kalshi dirs | | Tasks write C: | Env → D: writes | |
| Archive migrate staging | D: archive | | | | | D:; never C: bulk | |

**Do not** modify global Windows TEMP/TMP. Prefer process-scoped env in task wrappers and CLI.

## External-drive / D: fail-closed (design)

Refuse bulk writes when D: is disconnected, unavailable, read-only, below reserve, unexpected letter, unexpected volume serial, missing required directories, or insufficient predicted workspace.

Also evaluate (future):

- Project-scoped TEMP/TMP for Kalshi processes
- DuckDB memory + temp-directory limits
- Concurrent-operation reservations
- Runtime reserve monitoring
- Junction target verification (resolve reparse → volume)
- Interrupted write / conversion recovery
- Verify-before-publish for partitions
- Prevention of silent fallback to Windows TEMP
- Awareness of C: pagefile growth under RAM pressure (do not disable pagefile)

Filesystem: archive reliability assessments describe exFAT on the external volume — weaker atomic rename; prior false-miss during verify. Design verified publication accordingly.

## Remaining C: bulk ranking

| Rank | Class | Size evidence | Research value | Preferred future approach |
|---|---|---|---|---|
| 1 | raw_capture_v2 bodies | P13 alloc ≥33.6 GiB (timed_out); logical ≥26–67 GiB | Exact replay of pinned windows | **Prefer direct C→D analytical conversion** of partitions; raw relocation only if TIER_1 required; unfinished D: skeleton is not a copy |
| 2 | capture_v3_cas_scores + v3 blobs | ~2.6 + ~5.6 GiB | Prospective scores | Compact extract on D:; retain pinned journals until validated |
| 3 | capture_v2 scores + records | ~2.2 GiB | Prospective pilot | Same |
| 4 | normalized/predictions/phase trees | inside ~6.9 GiB sports | Frozen Phase 1/2 | Relocate carefully or extract; pins |
| 5 | results/ | 1.49 GiB | Regenerable + historical outputs | D: research outputs; many DERIVABLE |
| 6 | settlement/challenger/candles/weather/logs | &lt;1 GiB combined measured | Mixed | D: caches; Phase 7 small but TIER_1 pins |
| 7 | evidence_blobs_v1 junction | 0 on C: | | Validate only |

Three options per class (future): (1) verified relocation, (2) direct conversion + authorized retirement, (3) temporary retain. Prefer (2) when it reduces **combined** physical use.

## ≤5 GiB Kalshi C: feasibility

**Not feasible without DU-1A (redirect writes + temp) and DU-1B/DU-2 (remove or convert bulk).** Feasible end-state: code + venv + small logs + fixtures + optional tiny status JSON only.
