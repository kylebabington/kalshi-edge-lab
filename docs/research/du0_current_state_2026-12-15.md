# DU-0 current-state assessment (2026-12-15)

RESEARCH_ONLY / NO_BET. Discovery only. No data deleted, relocated, converted, or compacted. Collectors and frozen protocols were not modified.

## Assessment

**DU-0 status: PASS** for discovery and documentation. Implementation of isolation, conversion, and reclamation is out of scope and not started.

## Primary objectives (priority order)

1. Protect and reclaim C: storage.
2. Extract meaningful research value from existing data.
3. Reduce **combined** physical storage across C: and D: (not merely move growth to D:).
4. Establish a bounded data lifecycle.
5. Preserve research integrity.
6. Determine whether future collection is justified.

## Project posture

| Item | Evidence |
|---|---|
| Classification | RESEARCH_ONLY / NO_BET / SHADOW ONLY across weather, sports, efficiency |
| Branch / HEAD | `main` @ `cae629d` (“Add CAS-native sports capture v3 candidate…”) |
| Working tree at DU-0 start | **Clean** (`git status` empty). Earlier planning assumed dirty; that assumption is obsolete as of this baseline |
| Latest research commit before v3 | `64a5166` Phase 7 historical replay (2026-11-04) |
| Collectors | Capture, weather, settle, backup tasks **Disabled**. Storage watcher enabled |
| Pause flag | Present: `operator_pause_storage_pressure` |
| Admission | Refused on pause flag (not on critical free space) |

## Phase / milestone status (reconciled)

| Track | Status as of 2026-12-15 | Notes |
|---|---|---|
| Weather Phases 1–5 | Implemented; API evidence stamps partially UNKNOWN in README | Not DU-0 work |
| Weather Phase 6 v2.1 | Written; shadow CI includes zero; not promoted | |
| Weather Phase 7 prospective | Window **2026-10-03 → 2026-12-01**. Artifacts present through early Dec. Only published cut: 2026-10-21 review (`INSUFFICIENT`) | Final close-out = DU-1C |
| Phase 7 historical replay | Separate tree; never primary cohort | |
| Sports Phase 1 / 2 | Frozen protocols + results; RESEARCH_ONLY | |
| Sports capture v2 | Production protocol bytes still say manual scheduler; ops amendment registered task | Task no longer points at v2 |
| Sports capture v3 CAS | Protocol `activated: false`; task pointed at v3 wrapper; last run 2026-11-30 | Unactivated protocol + scheduler-side path |
| Market efficiency | Sept 25, 2026 sample CSVs exist; no committed “edge found” claim | ROI negative on sample |
| Storage policy v1 | Active; cleanup dry-run default; body retirement unauthorized | |

## Disk snapshot (verified)

Source: `D:\kalshi-inventory-preserve\logs\storage_watcher\latest.json` at **2026-12-15T15:40:13Z**.

| Volume | Free | Total used (volume) |
|---|---|---|
| C: | **85.4655 GiB** (91,767,889,920 bytes) | ~390 GiB used of ~476 GiB |
| D: | **159.8927 GiB** (171,683,479,552 bytes) | ~306 GiB used of ~466 GiB |

RAM: ~15.7 GiB physical (watcher memory sample earlier today). Pagefile resides on C: (~30 GiB allocated class); not modified.

Proposed future free-space targets (not implemented): C: preferred ≥100 GiB, normal minimum 75 GiB; D: reserve ≥50 GiB + op workspace. Current C: free is inside the proposed “normal” band but below preferred 100. Existing code still uses 30/20 advisory, 10 warn, 2 critical, 20 GiB capture reserve.

## Analytical capability

- No pandas / Polars / DuckDB / Parquet in `requirements.txt` or imports.
- Analysis: stdlib `csv` / `json` / `jsonl`; temporary SQLite only for inventory reconcile (deleted after use).
- Storage stack: CAS, migrate-without-delete, NTFS compress (executed once), admission, watcher, retirement gates.

## Contradictions / discrepancies

1. Docs/policy still say active capture stays on C:; DU-0 architecture target puts bulk data on D: with fail-closed behavior.
2. Capture v2 protocol still pins `scheduler: none`; ops amendment + later v3 task contradict that sentence (bytes intentionally frozen).
3. Planning assumed dirty tree; baseline at execution is clean at `cae629d`.
4. `usable_inventory.jsonl` absent on C:; watcher hot-file probe fails; historical pages live under `D:\kalshi-inventory-preserve\historical\`.
5. Same-volume D: holds both live blobs (`kalshi-edge-lab-data`) and archive (`kalshi-archive`); not an independent backup.
6. Aborted `raw_capture_v2` robocopy left 1,641 empty run directories on D: (0 files). C: still holds bodies.

## What DU-0 did not do

No deletion, relocation resume, conversion, compaction, dependency install, collector enable, task change, protocol edit, root redirect, admission threshold change, or Windows TEMP/pagefile change.
