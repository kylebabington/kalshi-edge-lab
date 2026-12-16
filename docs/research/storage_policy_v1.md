# Storage policy and disk protection (v1)

RESEARCH_ONLY / NO_BET. Operational storage rules for Kalshi Edge Lab. This document does **not** change any frozen experimental protocol, model, prediction journal, or evaluation method.

## Related: DU-0 data utilization discovery (2026-12-15)

Discovery-only assessment of C:/D: isolation, retention tiers, warehouse design, and roadmap:

- [du0_current_state_2026-12-15.md](du0_current_state_2026-12-15.md)
- [du0_data_inventory_2026-12-15.md](du0_data_inventory_2026-12-15.md)
- [du0_c_drive_isolation_2026-12-15.md](du0_c_drive_isolation_2026-12-15.md)
- [du0_research_opportunities_2026-12-15.md](du0_research_opportunities_2026-12-15.md)
- [du0_retention_classification_2026-12-15.md](du0_retention_classification_2026-12-15.md)
- [du0_analytical_warehouse_2026-12-15.md](du0_analytical_warehouse_2026-12-15.md)
- [du0_reclamation_feasibility_2026-12-15.md](du0_reclamation_feasibility_2026-12-15.md)
- [du0_roadmap_2026-12-15.md](du0_roadmap_2026-12-15.md)

DU-0 does **not** change the live delete rules, admission thresholds, collectors, or roots below. Proposed C: isolation and higher free-space targets are design recommendations only until a later milestone implements them.

## Related: DU-1A storage isolation (2026-12-15) — implemented, not production-activated

Full report: [du1a_storage_isolation_2026-12-15.md](du1a_storage_isolation_2026-12-15.md).

**Status: PARTIAL.** Centralized intents, fail-closed D: volume validation, workspace reservations, and project-scoped TEMP are implemented and tested. Production remapping and bulk-write authorization remain **disabled**. Disabled remapping does **not** authorize legacy C: bulk writes — integrated paths refuse instead.

Key modules: `research/storage/intent.py`, `volume.py`, `resolve.py`, `workspace.py`, `temp.py`, `guard.py`. CLI: `python -m research.storage.run isolation-status`.

Frozen protocol-pinned collectors (`collector_v3`, `live/capture`, hardcoded capture roots) were **not** edited; direct invocation remains a residual risk documented in the DU-1A report. Collectors/tasks/pause flag unchanged.

## Related: DU-1B analytical pilot (2026-12-15) — PARTIAL

Executive report: [du1b_pilot_2026-12-15.md](du1b_pilot_2026-12-15.md). Also: inventory, conversion benchmark, equivalence, queries, reclamation queue siblings.

**Status: PARTIAL.** Invocation-scoped `analytical_writes_authorized` enables warehouse-only writes (not collectors). DuckDB 2.0.1 added. Bounded real samples converted to Parquet under `D:\kalshi-edge-lab-data\warehouse\du1b_pilot\`. No source deletion/relocation/compaction. Production bulk flags remain off. Retirement unauthorized.

CLI: `python -m research.storage.du1b_pilot --authorize-analytical-pilot AUTHORIZE_ANALYTICAL_PILOT`.

## Related: DU-1B.1 raw evidence eligibility (2026-12-15) — PARTIAL

Report: [du1b1_eligibility_2026-12-15.md](du1b1_eligibility_2026-12-15.md).

Resumable C: `raw_capture_v2` body census vs D: CAS/archive digests. Among 206,144 examined bodies (~47.25 GiB allocated), **100% had CAS presence**; 0 unique-only. All remain **BACKUP_BLOCKED**; retirement unauthorized. Artifacts under `D:\kalshi-edge-lab-data\warehouse\du1b1_eligibility\`.

CLI: `python -m research.storage.du1b1_eligibility --authorize-analytical-pilot AUTHORIZE_ANALYTICAL_PILOT`.

## Related: DU-1B.2 retirement readiness (2026-12-15) — PASS

Report: [du1b2_readiness_2026-12-15.md](du1b2_readiness_2026-12-15.md).

Priority cohort ~22.51 GiB on C: fully reconstructed from D: CAS (65,889/65,889 digests). Status: `TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION`. Not eligible under current policy until independent backup + operator auth. No retirement executed.

CLI: `python -m research.storage.du1b2_readiness --authorize-analytical-pilot AUTHORIZE_ANALYTICAL_PILOT`.

## Related: DU-1B.3 bounded independent recovery on C: (2026-12-15) — operator exception

Report: [du1b3_independent_backup_2026-12-15.md](du1b3_independent_backup_2026-12-15.md).

**Narrow exception only.** The operator authorized one compressed, immutable, independently recoverable backup of the exact verified DU-1B.2 priority cohort on C:, as an exception to the D:-only bulk-storage architecture.

| Rule | Value |
|---|---|
| Authorized purpose | Independent recovery package for sealed cohort `du1b2_priority_target_20gib` |
| Permitted backup root | `C:\KalshiRecovery\du1b2_priority_20gib\<run_id>\` only |
| Approved cohort | DU-1B.2 priority target + seed manifests (exact checksums) |
| Maximum allocation | **3 GiB** physically allocated under the recovery namespace |
| Preferred footprint | ~measured unique compressed CAS (~1.31 GiB) + essential recovery metadata |
| Authorization | Invocation-scoped `AUTHORIZE_DU1B3_BOUNDED_RECOVERY` only — **not** persisted |
| Physical independence | Required (`VERIFIED` distinct physical disks for C: and D:) |
| Automatic growth | **Forbidden** |
| Collector authorization | **Not** granted by this exception |
| Unrelated bulk C: writes | **Still prohibited** (historical `portable_backup` C: staging refusal preserved) |
| Retirement authorization | **Still false** — backup success does not authorize deletion |
| Monitoring | Enforce C: ≥75 GiB operating reserve, D: ≥50 GiB reserve, 3 GiB package ceiling |
| Recovery verification | Package checksums + full logical reconstruction from package only (no D: CAS fallback) |

This exception does **not** authorize general C: bulk writes, collector output on C:, raw capture storage on C:, analytical warehouse storage on C:, unbounded scratch on C:, general-purpose archive creation on C:, or additional backup cohorts without separate approval.

CLI: `python -m research.storage.du1b3_backup --authorize AUTHORIZE_DU1B3_BOUNDED_RECOVERY`.

## Why this exists

The 2026-11-02 sports integrity audit showed that treating sha256-pinned capture bodies under `data/cache/sports/raw_capture_v2/` as a disposable HTTP cache destroyed irreplaceable evidence (Oct 23–29 unrestorable). Disk exhaustion also interrupted collectors. This policy separates **immutable evidence** from **reconstructable caches** and makes cleanup refuse the former by default.

## Classification

| Class | Meaning | Auto-delete? |
|---|---|---|
| `immutable_evidence` | Write-once / sha256-pinned capture, settlement, Phase 7 evidence, normalized history, protocols, prediction journals | **Never** |
| `append_only_logs` | Collector cycles, prospective logs, Phase 7 ledgers | **Never** via cleanup |
| `reconstructable_http_cache` | Regenerable HTTP responses (`data/cache/sports/raw/`, weather model caches, inventory/candles, …) | Eligible after dry-run + confirm |
| `temporary` | `*.tmp`, backup staging, pytest residue under the repo | Eligible after dry-run + confirm |
| `generated_report` | Regenerable results under `data/results/` | Not cleaned by default |
| `unknown` | Anything else | Protected (treated like immutable) |

Immutable sports evidence roots:

- `data/cache/sports/raw_capture_v2/`
- `data/cache/sports/raw_settlement_v1/`
- `data/cache/sports/raw_challenger_itf_v1/`
- `data/cache/sports/evidence_blobs_v1/`
- `data/sports/phase2/capture_v2/` and `capture_v2_scores/`
- `data/sports/normalized/`, `crosswalk/`, `predictions/`

Immutable weather evidence roots:

- `data/weather/phase7/{records,receipts,evidence,scores,pending_scores,diagnostics}/`
- `data/weather/phase7_historical_replay/`
- `data/weather/checkpoints/`, `snapshots/`, `snapshot_scores/`, `calibration/`

## Commands

Run from the repo root with the project venv:

```powershell
.venv\Scripts\python.exe -m research.storage.run policy
.venv\Scripts\python.exe -m research.storage.run health --write
.venv\Scripts\python.exe -m research.storage.run roots
.venv\Scripts\python.exe -m research.storage.run p0-tmp
.venv\Scripts\python.exe -m research.storage.run cleanup
.venv\Scripts\python.exe -m research.storage.run migrate-evidence --batch-size 5
.venv\Scripts\python.exe -m research.storage.run migrate-evidence --execute --batch-size 5
.venv\Scripts\python.exe -m research.storage.run migrate-evidence --retirement-report
.venv\Scripts\python.exe -m research.storage.run cas-stats
.venv\Scripts\python.exe -m research.storage.run savings
.venv\Scripts\python.exe -m research.storage.run report --out data/logs/storage/last_report.json
```

Archive configuration precedence: CLI `--archive-dir` → `KALSHI_ARCHIVE_DIR` →
`archive_dir` in `data/logs/storage/storage_policy.local.json` → unset (clear error).

```powershell
.venv\Scripts\python.exe -m research.storage.run configure-archive D:\kalshi-archive
.venv\Scripts\python.exe -m research.storage.run build-inventory
.venv\Scripts\python.exe -m research.storage.run migrate-evidence --execute --until-done --batch-size 8
.venv\Scripts\python.exe -m research.storage.run verify-archive --mode auto
.venv\Scripts\python.exe -m research.storage.run retirement-proposal
```

Active captures stay on C:; migration writes blobs only to the archive volume. Mode B verification uses the permanent inventory and does **not** require local `.body` files.

### Content-addressed sports evidence (new writes)

New bodies under `raw_capture_v2` / `raw_settlement_v1` / `raw_challenger_itf_v1` are stored once under `data/cache/sports/evidence_blobs_v1/` (gzip when smaller). Per-run `.meta.json` receipts keep timestamps and provenance. Legacy `{key}.body` files remain readable. Dedup never replaces a live network capture — only identical received bytes share a blob.

### Regenerable cache budget

Defaults: **10 GiB** global regenerable cap (`KALSHI_STORAGE_MAX_CACHE_GB`) and **7-day** retention (`KALSHI_STORAGE_CACHE_RETENTION_DAYS`). Immutable evidence is excluded. Optional roots: `KALSHI_DATA_DIR`, `KALSHI_CACHE_DIR`, `KALSHI_ARCHIVE_DIR`.

### Cleanup safety

- **Dry-run is the default.** No files are deleted unless both `--execute` and `--confirm DELETE` are passed.
- Before/after free space is recorded on the plan.
- Every candidate path is listed.
- Paths classified immutable / append-only / unknown are never candidates.
- Path classification is the primary protection (immutable prefixes are never candidates). Pass `--strict-refs` to also scan capture/score records for pinned evidence paths (slower; defense in depth).
- Destructive cleanup **refuses while a sports or weather collector lock is held** (does not interrupt active collection).
- Optional overrides: `data/logs/storage/storage_policy.local.json` (warning/critical bytes, per-cache age and size caps).

```powershell
# Review only
.venv\Scripts\python.exe -m research.storage.run cleanup

# After reviewing the candidate list — and only when collectors are idle:
.venv\Scripts\python.exe -m research.storage.run cleanup --execute --confirm DELETE
```

## Disk-health monitoring

`health` reports free space, warning/critical level, largest reconstructable cache directories (time-budgeted walks), estimated growth bytes/day from `data/logs/storage/disk_usage_history.jsonl`, and collector lock state.

Defaults:

- Warning below **10 GiB** free
- Critical below **2 GiB** free

Sports collector status (`data/logs/sports/collector_status.json`) includes a `disk_health` snapshot. When the level is `critical`, a new sports cycle **skips starting** capture and settlement (exit code 4) so evidence writes are not attempted on a full volume. Weather `post_cycle` also records `disk_health` beside the backup result.

## Cache write safety

Sports `Fetcher` writes body + `.meta.json` through an atomic temp+replace pair (`research.storage.write.write_cache_pair`):

- On disk-full / ENOSPC, temps are removed and `DiskFullError` is raised; no partial body is left as a cache hit.
- Under evidence roots (`raw_capture_v2`, `raw_settlement_v1`, `raw_challenger_itf_v1`), writes are **write-once**: different bytes are refused; identical bytes are a no-op.
- A failed meta replace rolls back the body so `cached()` cannot serve a body without matching meta.

This prevents a single failed cache write from silently corrupting pinned evidence or producing an invalid prediction from partial bytes.

## Recovery procedures

1. **Free space without touching evidence.** Prefer `%TEMP%\pytest-of-kyleb` and repo `*.tmp` / reconstructable caches via dry-run cleanup. Never delete `raw_capture_v2` or `raw_settlement_v1` to make space.
2. **Restore sports capture evidence** only from a legitimate byte-identical source (local `~/.kel/sports-state-backup-v2` clone for runs through 2026-10-22). Copy into the live evidence root; verify sha256 against the capture record; replay one record before bulk settlement.
3. **Do not fabricate** missing historical HTTP bodies. Unrestorable windows stay as records that refuse replay.
4. **Quarantine 0-byte JSON** under attempts/ (move aside) so settlement `scan()` does not crash; document them as truncated originals rather than rewriting capture content.
5. After restore and disk headroom, resume collectors. Re-run `python -m research.storage.run health --write`.

## What this does not change

- Frozen protocols under `research/sports/protocols/` and weather Phase 7 protocol bytes
- Phase 1 / Phase 2 / live capture code hashes for evaluation
- Prediction journals, accepted capture records, finalized scores
- RESEARCH_ONLY / NO_BET / SHADOW ONLY posture

## Implementation map

| Module | Role |
|---|---|
| `research/storage/policy.py` | Path classification |
| `research/storage/config.py` | Retention and thresholds (10 GiB / 7 d defaults) |
| `research/storage/write.py` | Atomic / write-once body+meta writes |
| `research/storage/cas.py` | Content-addressed evidence blobs + legacy/archive read |
| `research/storage/migrate_evidence.py` | Batched historical migrate to archive CAS (no source delete) |
| `research/storage/cas_stats.py` | CAS vs legacy effectiveness measurements |
| `research/storage/roots.py` | `KALSHI_*_DIR` roots + archive availability |

### Evidence consumers (compatibility)

Readers supporting CAS fallback resolve evidence in order: legacy `.body` → local CAS → archive CAS (when `KALSHI_ARCHIVE_DIR` available). Verified CAS-capable call sites: `Fetcher.cached`, `read_evidence_payload`, `challenger.inputs.evidence_bodies_ok`, `service._evidence_body`, and v3 `ops.v3.CasSavedEvidence`. Missing archive when only an archive copy remains raises a clear error (never silent success). Note: `SavedEvidence` (`research/sports/live/discover.py`) and `replay.check_evidence` (`research/sports/live/replay.py`) — and callers such as `scoring.score.verify_source`, `scoring.fitted_check.run`, and `challenger.diagnose.recover_capture_history` — were reverted to `.body`-only in commit `cae629d` to preserve the frozen `sports_phase2_capture_v2` `live_code_hash`; `ops.backup._evidence_refs` also lists `.body` paths.
| `research/storage/refs.py` | Required evidence path set |
| `research/storage/cleanup.py` | Dry-run default cleanup planner (includes inventory `*.tmp`) |
| `research/storage/health.py` | Disk health assessment |
| `research/storage/run.py` | CLI |
| `tests/test_storage.py` | Cleanup safety, CAS, expiration, disk-full, protected evidence |

## Historical retirement record

- **DU-1B.3C (2026-12-15 / run `20261216T143519Z`) — `BLOCKED` (`REFERENCE_BLOCKED`), `0 / 1,234` deleted:** Controlled seed retirement preflight against sealed manifest `du1b2_seed_initial` (`55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b`) passed manifest, source, authoritative `D:` CAS, independent `C:` backup, physical independence, lock, task, and policy gates, plus `5/5` scratch recovery from both `D:` CAS and `C:` backup, but stopped with zero deletions because `371 / 1,234` seed `.body` files are referenced by `324` accepted `WINDOW_CAPTURE` records consumed by `.body`-only frozen `SavedEvidence` / `replay.check_evidence`. See `docs/research/du1b3_seed_retirement_2026-12-15.md`.
- **DU-1B.3C.1 (2026-12-16 / run `20261216T155751Z`) — `PASS` (readiness & preflight only), `0` deleted:** Derived and checksum-sealed LF-only unreferenced manifests on `D:` (`du1b3c1_unreferenced_seed`: `863` files / `403,160,727` B, `46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0`; `du1b3c1_unreferenced_priority`: `80,719` files / `19,244,066,857` B, `e18fa9bcf53a4ad1f161ee877b58e5eb9e546c440945abcf411ef441ec6e908e`; `du1b3c1_unreferenced_priority_remaining`: `79,856` files / `18,840,906,130` B, `a924d9b954ccf2b01c6fd2ce3d37314158820e638a5cc8e62395ca890c15d972`; `du1b3c1_retained_referenced`: `31,670` files / `4,921,298,452` B, `3c524e8a602cd8447ed87e6feed8bcc27023832dd223c2af989a5444c5f3f77b`). Full non-destructive seed preflight passed (`PREFLIGHT_PASS_NO_EXECUTE`, `0` blockers); no derived manifest is authorized for `--execute` (CLI refuses with exit code `2`). See `docs/research/du1b3c1_unreferenced_readiness_2026-12-16.md`.
- **DU-1B.3C.2 (2026-12-16 / run `20261216T193116Z`) — `PASS` (Stage A & Stage B), `863 / 863` retired:** Following explicit manifest-scoped operator authorization for `du1b3c1_unreferenced_seed` (`46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0`), hardened `AUTHORIZED_EXECUTION_MANIFESTS` enforcement into the retirement engine, passed fresh mandatory preflight (`0` blockers), and retired `863 / 863` unreferenced `.body` files (`403,160,727` allocated B, `858,319,046` logical B; `0` failed, `0` unattempted, `0` outside manifest; immediate unlink-window `C:` free-space change `+400,691,200` B; durable ledger `3aba7e3e642e367de68f5eb7dad818368a4fc7040b6fe8002354c016f15b4b11`). Stage B verified `863/863` `.meta.json` intact, `619/619` `D:` CAS digests, unchanged `C:` recovery package (`3/3` tar volumes), `16/16` CAS-aware consumer reads on genuinely retired paths, `8/8` protected frozen-reader checks, `5/5` post-retirement recovery demos from both `D:` CAS and `C:` backup, `863/863` archive inventory rows + `2,000/2,000` sampled Mode B, and all frozen protocol pins. Authorization was closed immediately after (`AUTHORIZED_EXECUTION_MANIFESTS = frozenset()`). See `docs/research/du1b3c2_seed_retirement_execution_2026-12-16.md`.

