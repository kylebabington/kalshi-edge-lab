# DU-1A C: storage isolation implementation (2026-12-15)

RESEARCH_ONLY / NO_BET. Implementation milestone. **Stop after DU-1A.** Do not begin DU-1B automatically.

## 1. Assessment: PARTIAL

**PARTIAL** — isolation core is implemented and tested; scheduler-integrated and remediable entry points refuse unauthorized C: bulk writes; frozen protocol-pinned modules still contain hardcoded C: destinations and unscoped TEMP that cannot be edited without breaking pins. Direct `python -m research.sports.ops.collector_v3` (and pinned `live/capture`) remain residual bypass paths outside the new enforcement boundary.

A PASS would require either (a) enforceable control of those frozen entry points without protocol edits, or (b) separately approved protocol bumps. Neither was authorized in DU-1A.

Production activation remains **off**. This does **not** establish that collection is ready to resume.

## 2. Current free space (post-demo observational)

| Volume | Before demo | After demo | Notes |
|---|---|---|---|
| C: | ~85.24 GiB free | ~85.24 GiB free | Δ ≈ −4 KiB (unrelated OS noise possible) |
| D: | ~159.89 GiB free | ~159.89 GiB free | Δ ≈ −256 KiB during demo; demo artifacts cleaned |

Baseline at implementation start: C: 85.252 GiB, D: 159.892 GiB. HEAD `cae629d`.

## 3. Before / after architecture

**Before (DU-0):** `load_roots()` reported data/cache/archive but collectors hardcoded `REPO_ROOT/data/...`; unscoped `tempfile` → Windows TEMP on C:; sports admission was C: free-space + pause only; volume identity existed only in portable backup.

**After (DU-1A):** centralized intents + fail-closed resolve/write; D: volume serial validation; workspace reservations; project-scoped TEMP helpers; admission refuses when bulk writes unauthorized; v2 collector `main` destination audit. Production remapping **not** activated. Disabled remapping does **not** restore legacy C: bulk writes.

## 4. Files created or modified

### Created
- `research/storage/intent.py`
- `research/storage/volume.py`
- `research/storage/resolve.py`
- `research/storage/workspace.py`
- `research/storage/temp.py`
- `research/storage/guard.py`
- `research/storage/du1a_demo.py`
- `tests/test_storage_isolation.py`
- `docs/research/du1a_storage_isolation_2026-12-15.md` (this file)

### Modified
- `research/storage/roots.py`, `config.py`, `admission.py`, `run.py`, `__init__.py`, `portable_backup.py`, `measure_v3_layout.py`
- `research/sports/ops/collector.py`, `backup.py`
- `research/weather/collector_ops.py`
- `kalshi/historical.py`
- `tests/test_storage.py`
- `docs/research/storage_policy_v1.md`

### Preserved pre-existing (not committed)
- Eight untracked DU-0 reports + modified `storage_policy_v1.md` DU-0 pointer section

### Not modified (frozen / constrained)
- Protocol JSON under `research/sports/protocols/` (restored if tests rewrote ops manifest)
- `research/sports/ops/collector_v3.py`, `live/capture.py`, `live/config.py`, `core.py`, `cas.py`, `write.py`, `growth.py`, capture_v3/*, ops/v3/*

## 5. Storage resolver and intents

Intents: `LEGACY_READ`, `PROTECTED_EVIDENCE_READ`, `ANALYTICAL_READ`, `SMALL_OPERATIONAL_WRITE`, `BULK_DATA_WRITE`, `ANALYTICAL_WRITE`, `TEMPORARY_PROCESSING`, `ARCHIVE_WRITE`, `TEST_ARTIFACT_WRITE`, `RECOVERY_WRITE`.

Authorization axes (separate):
1. `production_bulk_writes_enabled` (root remapping activation) — default **false**
2. `bulk_writes_authorized` / `test_bulk_writes_authorized` — default **false** / test-only
3. Legacy read compatibility — always available for existing paths
4. Collector execution — admission + v2 `main` guard
5. Isolated test authorization — fixtures / demo only

## 6. Legacy-read compatibility

`resolve_legacy_read` searches configured legacy roots; identical duplicates OK; conflicting digests raise `LegacyConflictError`. Absolute existing paths remain readable. No production data relocated.

## 7. Hardcoded write-path remediation matrix

| Path / module | Class | DU-1A action |
|---|---|---|
| `collector.scheduling_milestones` | Bulk temp | Routed to project scratch |
| `collector.main` | Bulk execution | Guard: refuse unless authorized + destination audit |
| `weather.collector_ops._scratch_dir` | Bulk temp | Project scratch |
| `measure_v3_layout` | Analytical temp | Project scratch |
| `backup.verify_restore` (work unset) | Bulk temp | `require_scratch_root` |
| `kalshi.historical` inventory SQLite | SQLite spill | `mkstemp_in_scratch` |
| `collector_v3` / `live/capture` TEMP | Frozen | **Not edited**; residual direct-invoke risk |
| `live/config` CAPTURE/EVIDENCE roots | Frozen | **Not edited**; blocked via admission + v2 guard |
| `cas.py` / `write.py` sibling mkstemp | Frozen CAS staging | Documented: inherits destination volume; C: dest residual |
| `core.py` path constants | Frozen | **Not edited** |
| Admission / pause / locks JSON | Small ops | Allowed under 16 MiB ceiling |

## 8. Remaining exceptions and blocked paths

**Bounded exceptions:** small status/lock JSON (≤16 MiB); pytest unit `tmp_path`; frozen CAS sibling staging when destination already on approved volume (e.g. evidence_blobs_v1 → D:).

**Explicitly blocked (integrated):** sports `admit` without bulk auth; v2 `collector.main` without auth; `resolve_write` bulk intents without auth/root/volume.

**Residual uncontrolled (supported CLI still exists):** `python -m research.sports.ops.collector_v3 …`, `live.capture.upcoming` TEMP, other pinned writers. Documented in `guard.ENFORCEMENT_BOUNDARY`.

## 9. Volume identity validation

Live D: probe: serial **2755209020**, filesystem **exFAT**, label maxone (advisory only). Demo and tests refuse missing serial, wrong serial, label-alone, drive mismatch, read-only, traversal, insufficient free space. Junction/symlink escape refused (or resolved outside roots → refuse).

## 10. Admission and reservations

Sports admission now also refuses `bulk_writes_not_authorized` (exit 22) when production bulk flags are false. Pause flag still primary refuse today (`storage_safety_pause_flag`).

Workspace reservations include id, pid, process_start_utc, volume serial, reserved bytes, heartbeats, release state. TTL alone does **not** auto-reclaim; confirmed-dead owners marked `orphan_candidate` for operator release. Accounting: outstanding `reserved_bytes` counted; `already_materialized_bytes` informational (not double-counted against `disk_usage`).

## 11. Temporary workspace

`research.storage.temp` — explicit `dir=`, scoped TEMP/TMP with tempfile cache reset, classification by payload type. Bulk temps require approved scratch. Verified in tests and demo (tmp under D: scratch, not `C:\Users\...\Temp`).

## 12. Integration demonstration

`python -m research.storage.du1a_demo` → **PASS**. Peak workspace **2120 bytes** (≪ 64 MiB). Demo root `D:\kalshi-edge-lab-data\scratch\kel_du1a_demo` cleaned of demo-owned artifacts only. Report: `data/logs/storage/du1a_demo_report.json`.

## 13. Tests

| Suite | Passed | Failed | Skipped | Notes |
|---|---|---|---|---|
| `tests/test_storage_isolation.py` | 27 | 0 | 0 | New |
| `tests/test_storage.py` | 36 | 0 | 0 | Includes updated admission (63 with isolation) |
| `tests/test_storage_watcher.py` | 3 | 0 | 0 | |
| `tests/test_capture_v3_ops.py` + `test_capture_v3.py` | 15 | 0 | 1 | Protocol verify OK; ops test may rewrite ops JSON — restored |
| Live `verify_ops_manifest()` | OK | | | `[]` problems |

**Totals run:** 81 passed, 0 failed, 1 skipped. Not-run suites (weather full, sports capture v2 live, network) are **not** claimed verified.

**Not run:** live collectors, network capture, large FS writes, full weather/sports research recomputes. Skipped ≠ passed.

## 14. Temporary storage consumed

Demo peak **2120 bytes** under D: scratch. No production data deleted/relocated/compacted/converted.

## 15. Production activation status

`production_bulk_writes_enabled=false`, `bulk_writes_authorized=false`. Live `storage_policy.local.json` still only `archive_dir`. **No production root activation.**

## 16. Protected protocol verification

Ops manifest verify: clean. Frozen source files not edited. Ops JSON restored after test side-effect.

## 17. Scheduled tasks and pause flag

| Task | State |
|---|---|
| KalshiEdgeLab-SportsProspective | Disabled |
| KalshiEdgeLab-SportsV2Settle | Disabled |
| KalshiEdgeLab-WeatherProspective | Disabled |
| KalshiEdgeLab-SportsBackup | Disabled |
| KalshiEdgeLab-StorageWatcher | Ready |

Pause flag **present** (`operator_pause_storage_pressure`). Not removed.

## 18. Baseline-relative Git verification

- HEAD still `cae629d` (no commit made).
- DU-0 docs remain untracked/pre-existing.
- DU-1A code changes unstaged; no automatic commit.

## 19. Unresolved blockers

1. Frozen collector_v3 / live capture / hardcoded C: roots cannot be redirected without protocol bumps.
2. Live policy lacks configured `bulk_volume_serial` / scratch roots until operator activation.
3. evidence_blobs_v1 junction already on D:; v3 CAS trees still on C: for any resumed capture.
4. Same-volume archive ≠ independent backup (unchanged from DU-0).

## 20. Recommended DU-1B scope (do not execute here)

Shortest safe path to first authorized reclaim (≥14.79 GiB target subject to refresh):

1. Full allocated recount of `raw_capture_v2` on C: (complete walk; prior walks timed out).
2. Dependency/preservation-tier map for raw_v2 partitions vs journals/scores.
3. First **representative** C:→D: analytical conversion candidates (small partitions), not robocopy resume.
4. Score/journal datasets inventory for compact extract on D:.
5. Empty D: skeleton (1,641 dirs) handling proposal.
6. Draft retirement allowlist only after equivalence + backup posture — **no deletes in DU-1B assessment unless separately authorized**.

## Confirmation

**No pre-existing data was deleted, relocated, compacted, or converted.** Collectors were not restarted. Scheduled tasks were not modified. Pause flag was not removed. Global TEMP/pagefile unchanged. RESEARCH_ONLY / NO_BET maintained.
