# DU-1B.3C Controlled Seed Evidence Retirement (2026-12-15)

RESEARCH_ONLY / NO_BET. Overall: **BLOCKED (`REFERENCE_BLOCKED`)**.

**Confirmed: zero source `.body` files were deleted, moved, renamed, rewritten, or truncated — neither inside nor outside the authorized seed manifest (`0 / 1,234` retired; `0` deleted outside manifest). No `.meta.json`, capture record, score, CAS/archive object, independent recovery package file, frozen protocol, or pinned live file was modified. No collector was restarted. General retirement and production bulk-write flags remain `false`.**

## Authorization & scope

| Item | Value |
|---|---|
| Token | `AUTHORIZE_DU1B3_SEED_RETIREMENT` (invocation-scoped only; never persisted) |
| Sealed batch ID | `du1b2_seed_initial` |
| Sealed manifest path | `D:\kalshi-edge-lab-data\warehouse\du1b2_readiness\20261215T190548Z\manifests\du1b2_seed_initial.manifest.jsonl` |
| Sealed manifest SHA-256 | `55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b` |
| Authorized file count | `1,234` source `.body` files (`893` unique SHA-256 digests; `307` runs `20261030T165246181669Z`–`20261102T222612644490Z`; `415` `espn` + `819` `kalshi`) |
| Logical / allocated bytes | `1,153,890,871` logical bytes / `537,540,715` allocated bytes (~`512.64 MiB`) |
| Explicit exclusions | `.meta.json` and receipts, capture records/scores, CAS/archive objects, `C:\KalshiRecovery\...`, directories, remaining priority cohort outside seed |
| Hard-stop rule applied | Conditional on all preflight checks passing; required consumer relying exclusively on `.body` classifies seed as `REFERENCE_BLOCKED` and stops with zero deletion |
| Persistent flags | `production_bulk_writes_enabled=false`, `bulk_writes_authorized=false`, `analytical_writes_authorized=false`, `test_bulk_writes_authorized=false`, `source_retirement_proposal.json:authorized_to_delete_bodies_now=false` |

## Why DU-1B.3C is BLOCKED (`REFERENCE_BLOCKED`)

In commit `cae629dfd12222fab50d5a829def212af8b5dff5` (*Add CAS-native sports capture v3 candidate and operations infrastructure*), `SavedEvidence.get` (`research/sports/live/discover.py`) and `replay.check_evidence` (`research/sports/live/replay.py`) were reverted to `.body`-only reads to preserve the frozen `sports_phase2_capture_v2` `live_code_hash` (`f0060654af3b1a38d96607c575f0d27ae8f11fa0f40c84589077a6d6c34305b1`; both files are pinned in `research/sports/live/pins.py`). `tests/test_storage.py` explicitly enforces that both raise (`EvidenceError` / `ReplayRefused`) when `.body` is absent, and `data/logs/storage/cas_native_protocol_proposal.json` documents the same constraint.

Scanning all `capture_v2` records (`10,633` accepted, `785` attempt) revealed direct overlap with the sealed seed manifest:

- **`371 / 1,234` seed `.body` files** (`134,379,988` allocated bytes ≈ `128.15 MiB`) across `91` runs are directly referenced by **`324` accepted `WINDOW_CAPTURE` records** under `data/sports/phase2/capture_v2/accepted/checkpoint/` (`0` attempt hits), spanning `29` competitions.
- Top referencing competitions: `ncaaf` (`102` — the default for `research.sports.scoring.run fitted-check`), `k_kxitfwmatch` (`37`), `k_kxitfdoubles` (`20`), `k_kxitfwdoubles` (`18`), `k_kxebasketballgame` (`16`), `ncaawb` (`16`), `nhl` (`16`), `k_kxatpchallengermatch` (`14`), `nba` (`14`), `nfl` (`11`), `ncaamb` (`10`), `ligue1` (`8`), `laliga` (`7`), `ligaportugal` (`5`), `eredivisie` (`4`).
- All `20,926` contracts across those `324` `WINDOW_CAPTURE` records are already finalized (`0` unfinalized), so `score.run` skips `verify_source`, while direct replay (`replay_record` / `replay_all`), `scoring.score.verify_source`, and `scoring.fitted_check.run` would fail if those `371` `.body` files were deleted.
- **`863 / 1,234` seed `.body` files** (`403,160,727` allocated bytes ≈ `384.48 MiB`) are **unreferenced** by `capture_v2` accepted/attempt records. Because the sealed manifest cannot be silently substituted or filtered during DU-1B.3C, the entire run stopped with zero deletion.

For comparison across the full DU-1B.2 priority cohort (`du1b2_priority_target_20gib`, `112,389` bodies, `24,165,365,309` allocated bytes): `31,670` bodies (`4,921,298,452` bytes ≈ `4.58 GiB`) are referenced by `1,088` accepted records (`0` attempts), and `80,719` bodies (`19,244,066,857` bytes ≈ `17.92 GiB`) are unreferenced.

### Evidence consumer matrix

| Consumer | Frozen / pinned | Supports CAS without `.body` | Live runtime evidence (D: `.meta.json`-only scratch) |
|---|---|---|---|
| `research.sports.core.Fetcher.cached` | Yes | **Yes** | `8 / 8` OK |
| `research.storage.cas.read_evidence_payload` | Yes | **Yes** | `8 / 8` OK |
| `research.sports.service._evidence_body` | No | **Yes** | OK (`status='ok'`, `429,829` B SHA-256 match) |
| `research.sports.challenger.inputs.evidence_bodies_ok` | No | **Yes** | OK (`(True, None, 1, 0)`) |
| `research.sports.ops.v3.evidence_io.CasSavedEvidence` | Yes | **Yes** | OK (`status=200`, `429,829` B SHA-256 match) |
| `research.sports.live.discover.SavedEvidence.get` | Yes | **No (`.body`-only)** | `0 / 8` OK (`EvidenceError: evidence bytes missing`) |
| `research.sports.live.replay.check_evidence` | Yes | **No (`.body`-only)** | `0 / 8` OK (`ReplayRefused: evidence bytes missing`) |
| `research.sports.scoring.score.verify_source` | No | **No (calls `replay.check_evidence`)** | Skipped by `score.run` once contracts finalized |
| `research.sports.scoring.score.verify_scores` | No | N/A (reads `raw_settlement_v1`) | Unaffected |
| `research.sports.scoring.fitted_check.run` | No | **No (calls `verify_source` / `replay_record`)** | Default `ncaaf` has `102` referencing records |
| `research.sports.challenger.diagnose.recover_capture_history` | No | **No (calls `SavedEvidence`)** | Targets frozen `2026-10-21` snapshot (outside seed dates) |
| `research.sports.ops.backup._evidence_refs` | No | **No (lists `.body` paths)** | `KalshiEdgeLab-SportsBackup` task is `Disabled` |

## Canonical preflight results (`20261216T143519Z`)

Every non-reference preflight gate **passed**:

| Check | Result | Detail |
|---|---|---|
| Overall decision | **BLOCKED** | `blockers: ["REFERENCE_BLOCKED"]` (sole blocker) |
| Manifest integrity | PASS | `1,234` rows, `893` unique digests, exact SHA-256 match, `0` path/traversal/reparse/wildcard/duplicate problems |
| Source revalidation (fresh) | PASS | `1,234 / 1,234` live SHA-256, inode, size, `st_nlink == 1` (`0` hardlinks), `1,234` unique live inodes, `0` drift vs manifest, `1,234 / 1,234` `.meta.json` verified |
| Authoritative CAS (`D:\kalshi-archive`) | PASS | `893 / 893` unique digests verified on D: (`exFAT`, serial `2755209020`), `8 / 8` resolver checks OK |
| Independent backup (`C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z`) | PASS | `1,849,553,616` B allocated (`21` files), `3` tar packages verified, `65,889` CAS members, `backup_manifest_v1.json` self-hash `291fb075c591f7e4abb842f3c4f6552d6b6948198d3a95e1165224463e4120a5` (raw file SHA-256 `44941b15774a5f96e543b505b11912ea7fd96c0880b758105b8826b5f455e1e0`), `1,234 / 1,234` seed mappings covered, `893 / 893` unique seed digests reconstructed via streaming with `d_cas_paths_refused` |
| Physical independence | PASS (`VERIFIED`) | `C:` disk `0` (`NVMe`, `PC801 NVMe SK hynix 512GB`, NTFS, serial `3932132661`) vs `D:` disk `1` (`USB`, `Maxone USB 3.0`, serial `DE202412121A3C`, exFAT, serial `2755209020`). Note: protects against single-drive failure, not theft, fire, ransomware, or simultaneous host loss. |
| Locks & scheduled tasks | PASS | `collector_locks.any_busy=false`; `active_conflicting_processes=[]`; `SportsBackup`, `SportsProspective`, `SportsV2Settle`, `WeatherProspective` all `Disabled`; `StorageWatcher` `Running` (read-only) |
| Policy / pause gates | PASS | `sports_capture_storage_pause.json` present (`collector_guard_blocks=true`); all write/retirement flags `false`; legacy `retirement_journal.jsonl` absent |
| Reference compatibility | **FAIL (`REFERENCE_BLOCKED`)** | `371 / 1,234` seed `.body` files referenced by `324` accepted `WINDOW_CAPTURE` records while frozen `SavedEvidence.get` and `replay.check_evidence` require `.body` |
| Exclusive lock cleanup | PASS | `data/logs/storage/du1b3_retirement.lock` cleanly removed on exit |

*Note on prior run `20261216T143024Z`:* An initial preflight run 5 minutes earlier reported `["conflicting_process_active: pid=13636 powershell.exe", "REFERENCE_BLOCKED"]` because `_default_active_processes` excluded only the parent Python PID (`$me`) and matched its own PowerShell probe command line (`$PID`). Adding `-and $_.ProcessId -ne $PID` in `research/storage/du1b3/retire.py` (with regression test `test_default_active_processes_does_not_self_match`) resolved the false positive; `20261216T143519Z` is the canonical run with `["REFERENCE_BLOCKED"]` as the sole blocker.

## Bounded recovery demonstration

Five seed bodies totaling `9,215,843` logical bytes (`6,394,635` + `2,416,082` + `393,458` + `4,580` + `7,088` bytes) were restored **both** from authoritative `D:` CAS and independently from the `C:` recovery package (with `d_cas_paths_refused_for_c_backup_branch`) into `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T143519Z\scratch\recovery_demo\`:

- `from_d_cas`: `5 / 5` OK, byte-exact SHA-256 matches
- `from_c_backup`: `5 / 5` OK, byte-exact SHA-256 matches
- `production_bodies_restored`: `0`

## Artifacts & ledger location (off C:)

- Canonical run dir: `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T143519Z\` (`20` files, `18,474,052` logical bytes)
  - `preflight_report.json` (`27,988` bytes)
  - `execution_report.json` (`6,880` bytes)
  - `scratch/recovery_demo/` (`10` restored files across `from_d_cas` and `from_c_backup`)
  - `scratch/sim_exclusion/` (`8` `.meta.json` copies)
  - `retirement_ledger.jsonl`: **not created** (zero delete intents were opened)
- Initial run dir (retained for audit transparency): `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T143024Z\` (`20` files, `18,474,671` logical bytes)
- Total DU-1B.3C artifact footprint on `D:`: `36,948,723` logical bytes (~`35.24 MiB`); `0` bulk bytes written to `C:`.

## Free-space baseline & gross projections

The independent recovery package (`1,849,553,616` bytes) is **already** present on `C:`, and the seed cohort is a subset of `du1b2_priority_target_20gib` (not additive with it).

- Canonical run `20261216T143519Z` baseline (`before_free == after_free`, zero deletions): `C:` `78,168,096,768` bytes (`72.80 GiB`), `D:` `170,458,611,712` bytes (`158.75 GiB`).
- Post-run spot check: `C:` `77,526,183,936` bytes (`72.20 GiB`), `D:` `170,432,135,168` bytes (`158.73 GiB`). `D:` dropped ~`25.25 MiB` during the canonical run (matching `18,474,052` logical bytes plus exFAT cluster allocation). `C:` is `7.33 GiB` lower than DU-1B.3A/B's `86,034,731,008` bytes (`80.13 GiB`) and slightly below the `75 GiB` `c_normal_min_bytes` monitoring band due to unrelated host/OS variance (`C:\KalshiRecovery` remained unchanged at `21` files / `1,849,553,616` bytes).

| Scenario (gross allocated, no double-counting) | Reclaimable bytes | Projected `C:` free (from `72.80 GiB` run baseline) |
|---|---|---|
| Seed — unreferenced only (`863` files) | `403,160,727` (`384.48 MiB` / `0.38 GiB`) | `78,571,257,495` (`73.18 GiB`) |
| Seed — full (`1,234` files, requires unblocking `371`) | `537,540,715` (`512.64 MiB` / `0.50 GiB`) | `78,705,637,483` (`73.30 GiB`) |
| Priority cohort — unreferenced only (`80,719` files) | `19,244,066,857` (`17.92 GiB`) | `97,412,163,625` (`90.72 GiB`) |
| Priority cohort — full (`112,389` files, requires unblocking `31,670`) | `24,165,365,309` (`22.51 GiB`) | `102,333,462,077` (`95.31 GiB`) |

## Secondary observations (non-blocking for DU-1B.3C)

1. **Stale migration lock:** `data/logs/storage/migrate_evidence.lock` exists from `2026-11-04T20:19:48.257254Z` with dead PID `43128` (`alive=false`). Left untouched during DU-1B.3C.
2. **Stale policy doc claim (corrected):** `docs/research/storage_policy_v1.md` previously claimed `SavedEvidence` and `replay.check_evidence` resolved via CAS; narrowed to match commit `cae629d` behavior.
3. **DU-1B.2 ref-scanner blind spot:** `research/storage/du1b2/refs.py` did not flag `.body`-only consumers (`SavedEvidence`, `replay.check_evidence`, `scoring.score.verify_source`, `scoring.fitted_check`, `challenger.diagnose`, `ops.backup`).

## Proposed next options (awaiting operator decision)

1. **Option 1 (lowest risk, zero frozen-code change):** Seal a **new** manifest containing only the `capture_v2`-unreferenced subset — starting with the `863` unreferenced seed files (`403,160,727` bytes ≈ `384.48 MiB`) to validate end-to-end retirement mechanics, and subsequently up to `80,719` unreferenced priority-cohort files (`19,244,066,857` bytes ≈ `17.92 GiB`), which pushes `C:` well above `75 GiB` without touching any frozen `capture_v2` code.
2. **Option 2 (on-demand restore policy for referenced files):** Keep frozen `capture_v2` replay code unchanged, and define an operator-approved procedure that restores referenced `.body` files from `D:` CAS (or `C:` recovery package) into a scratch or staged tree whenever full v2 replay/fitted-check is needed, before considering retirement of the `371` seed / `31,670` priority referenced bodies (`4.58 GiB`).
3. **Option 3 (protocol-level CAS-native v2/v3 replay reader):** Under a separate explicit protocol decision (not DU-1B.3C), introduce a CAS-native replay reader (or complete migration to `collector_v3` `CasSavedEvidence`) and update frozen pin governance.

## Code & verification summary

- Added `research/storage/du1b3/retire_refs.py`, `research/storage/du1b3/retire.py`, `research/storage/du1b3_retire.py`, and `tests/test_storage_du1b3_retire.py` (20 isolated `tmp_path` tests).
- Pytest across all 8 storage test files (`test_storage_du1b3_retire.py`, `test_storage_du1b3.py`, `test_storage_du1b2.py`, `test_storage_du1b1.py`, `test_storage_isolation.py`, `test_storage_analytical.py`, `test_storage.py`, `test_storage_watcher.py`): **`128 passed`** in `34.91s` (`0` failed, `0` skipped).
- Protocol verification: `sports.live.run verify`, `sports.ops.collector_v3 verify-manifest`, and `weather.collector_ops verify-pins` all passed.
