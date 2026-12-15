# DU-0 data asset inventory (2026-12-15)

RESEARCH_ONLY / NO_BET. Bounded read-only inventory. Measurement times stated per row. Timed-out walks are **lower bounds**, not totals. Do not treat junctions as C: bytes.

## Method

- Reused: P13 root sizes (2026-11-30), robocopy blob move log (2026-12-15), watcher sample (2026-12-15T15:40Z), Nov 4/12 retirement docs, Nov 30 archive verify.
- New bounded checks: D: `raw_capture_v2` empty census; shallow/time-budgeted logical sizes; Phase 7 nested counts; sports journal sizes.
- Not walked to completion: full allocated size of C: `raw_capture_v2`, full D: blob store (already known from robocopy), full D: personal trees.

## Volume free space

| Volume | Free GiB | As of | Source |
|---|---|---|---|
| C: | 85.4655 | 2026-12-15T15:40:13Z | storage watcher |
| D: | 159.8927 | same | same |

## Storage classes

### A. Sports evidence (bulk)

| Asset | Location | Format | Logical / files | Allocated | Coverage | Source | Settlement | Dedup/compress | Derived equiv | Research deps | Recoverability | Backup | Growth |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| evidence_blobs_v1 | **D:** `kalshi-edge-lab-data\...\evidence_blobs_v1` via C: junction | gzip CAS | **79.401 GiB / 261,958 files** (robocopy 2026-12-15 08:11) | ≈ logical for moved set (NTFS/exFAT specifics UNKNOWN for this tree) | Historical + prospective v2 bodies | Capture HTTP | Via scores | Content-addressed gzip | None compact | Replay, settlement verify | Unique digests; unrestorable if lost | Same-volume archive copy exists for migrated digests; **not independent** | ~0 while paused |
| raw_capture_v2 `.body`/meta | **C:** `data\cache\sports\raw_capture_v2` | body+meta | P13 2026-11-30: logical **66.749 GiB** / 309,844 files (walk **timed_out**). DU-0 45s: ≥130,620 files / ≥26.38 GiB | P13 alloc **33.63 GiB** (timed_out) | Runs through capture stop | Kalshi/ESPN/… | No | NTFS compressed cohort; CAS also | Scores/journals | Frozen capture replay | Unique; Oct 23–29 already lost historically | Retirement unauthorized | Paused |
| D: raw_capture_v2 skeleton | `D:\kalshi-edge-lab-data\...\raw_capture_v2` | empty dirs | **1,641 top dirs, 0 files** (full census, 18.4s) | Negligible | N/A | Aborted robocopy | N/A | N/A | N/A | None | Not a backup | None | Stale skeleton |
| evidence_blobs_v3_cas | C: | gzip CAS | P13 **5.645 GiB** / 217,052 (complete). DU-0 45s ≥4.24 GiB | ≈5.645 | v3 window ~Nov 16–30 | Capture v3 | Via v3 scores | gzip CAS | Scores | v3 replay (protocol not activated) | Unique | No independent | 0 while paused; was ~0.6 GiB/day |
| raw_capture_v3_cas | C: | meta/receipts | P13 0.206 GiB timed_out; mostly pointers | small | same | v3 | No | | | | | | |
| raw_settlement_v1 | C: | body+meta | **0.388 GiB / 61,398 files** (complete) | ≈0.387 | Score-time listings | Settlement | Yes | | Scores | | | | |
| raw_settlement_v3_cas | C: | CAS receipts | P13 0.074 timed_out; DU-0 partial | small | v3 | | | | | | | | |
| raw_challenger_itf_v1 | C: | body+meta | **0.170 GiB / 772 files** | ≈ | ITF challenger | | | | Challenger | | | | |
| Archive CAS | D:\kalshi-archive\sports\evidence_blobs_v1 | gzip | P13 ~2.3 GiB timed_out; later growth UNKNOWN | | Migrated digests | Copy of sources | | Dedup store | | Mode A+B verified 846/846 on 2026-11-30 | Same volume as live blobs | | |

### B. Sports journals / scores (analytical JSON)

| Asset | Location | Logical | Files | Notes |
|---|---|---|---|---|
| capture_v2 records | C: `data\sports\phase2\capture_v2` | 0.710 GiB | 22,496 | Accepted/attempts/runs |
| capture_v2 scores | C: `...\capture_v2_scores` | 1.471 GiB | 107,096 | Settlement-joined candidates |
| capture_v3_cas records | C: | 0.436 GiB | 9,531 | Protocol activated=false |
| capture_v3_cas scores | C: | 2.636 GiB | 48,496 | Largest journal class |
| normalized + crosswalk + predictions | C: `data\sports\...` (normalized alone 0.835 GiB / 943) | sports tree total **6.929 GiB / 189,857 files** | Includes phase2 journals above | Frozen Phase 1/2 pins |
| ITF challenger journals | C: `data\sports\challenger\...` | inside sports total | | Isolated protocols |

### C. Weather

| Asset | Location | Logical | Coverage | Notes |
|---|---|---|---|---|
| Phase 7 cohort | C: `data\weather\phase7` | records 205 / 5.4 MiB; receipts 300; evidence 1044 / 2.0 MiB; scores 205; ledgers appended through **2026-12-01/02** | Window through 2026-12-01 | Frozen pools CSV pinned |
| Calibration + caches | C: `data\weather` + cache | weather tree **0.051 GiB / 3,560 files** | pairs to 2026-12-13 in CSV | Includes CLINYC/KNYC |
| Historical replay | `phase7_historical_replay/` | inside weather | Diagnostic only | |

### D. Market efficiency / explorer caches

| Asset | Location | Logical | Notes |
|---|---|---|---|
| candles | C: `data\cache\candles` | **0.073 GiB / 5,999 files** | Coverage UNKNOWN vs full inventory |
| inventory pages | **D:** `kalshi-inventory-preserve\historical` only | Was 24.61 GiB before 2026-11-11 C: delete | C: `data\cache\inventory` **missing** |
| usable_inventory.jsonl | missing on C: | | Rebuild needs pages on D: |
| results / efficiency CSVs | C: `data\results` | **1.492 GiB / 42,272 files** | Includes sports phase results + Sept 25 efficiency (~1.9 MB observations) |
| explore/activity | C: cache | not separately sized | Open-market crawl |

### E. Ops logs

| Asset | Location | Logical |
|---|---|---|
| data/logs | C: | 0.151 GiB / 1,031 files |
| storage watcher / NTFS / p13–p15 | D:\kalshi-inventory-preserve\logs | Already on D: |

## Unique vs duplicate physical storage

- **Unique on C today:** `raw_capture_v2` bodies (D: skeleton empty); v3 CAS; sports/weather journals; candles; results.
- **Unique informational content also in CAS:** many v2 bodies already mirrored as digests in D: blobs / archive — physical duplicate only where digest verified present; same-volume archive ≠ backup.
- **Junction:** C: `evidence_blobs_v1` does not consume blob bytes on C:; free-space math must attribute 79.401 GiB to D:.
- **Do not double-count** archive CAS + live blobs for “combined unique” without a digest-set difference.

## Combined Kalshi footprint (estimate, not inventory)

See reclamation feasibility report. Rough order: **≥ ~120–160+ GiB** across C+D depending on whether archive digests are counted once, with large uncertainty on current allocated `raw_capture_v2` and D: preserve size. Proposed combined target ≤150 GiB is **tight / likely requires conversion+retirement**, not relocation alone.

## Measurement limitations

- Allocated sizes for NTFS-compressed trees differ from logical; P13 used alloc where available.
- 45-second walks are incomplete.
- D: personal folders (`PICTURES`, `Software`, …) excluded from Kalshi footprint.
- Phase 7 file counts are complete nested walks; final Brier not recomputed in DU-0.
