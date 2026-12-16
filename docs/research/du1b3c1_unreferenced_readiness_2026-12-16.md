# DU-1B.3C.1 — Unreferenced Evidence Retirement Readiness (2026-12-16)

**Status:** `PASS` (manifest-preparation & non-destructive preflight only)  
**Posture:** `RESEARCH_ONLY / NO_BET`  
**Production source files deleted / moved / renamed / rewritten / retired:** `0`  
**Deletion authorization:** `false` (no derived manifest is authorized for `--execute`)  
**Canonical run root (`D:`):** `D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z`  
**Readiness report:** `D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z\reports\readiness_report.json`  
**Seed preflight run (`20261216T160308Z`):** `D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z\seed_preflight\` (`PREFLIGHT_PASS_NO_EXECUTE`, `0` blockers)

---

## 1. Summary & Resolution of DU-1B.3C `REFERENCE_BLOCKED`

Following operator selection of **Option 1**, DU-1B.3C.1 separates verified unreferenced raw `.body` copies under `data/cache/sports/raw_capture_v2/` from source bodies required by frozen `.body`-only legacy evidence consumers, without modifying any frozen protocol, pinned research code, original DU-1B.2 manifest, independent `C:` recovery package, CAS/archive object, metadata receipt, or production source file.

- **Parent seed (`du1b2_seed_initial`):** `55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b` — `1,234` files, `537,540,715` allocated B (`1,153,890,871` logical B), unchanged.
- **Parent priority (`du1b2_priority_target_20gib`):** `efe279859067cd692aeb36e848574aeaf2eb304a4ec6d7f269e6c047051d9b64` — `112,389` files, `24,165,365,309` allocated B (`48,112,033,235` logical B), unchanged.
  - Note on DU-1B.2 `source_digest_match_recorded`: `50` rows are `true` (all `verified_source_digest == expected_source_digest`), `112,339` rows are `null` (`verified_source_digest` is `null`, not yet re-hashed during DU-1B.2), and `0` rows are `false`. All `863` unreferenced seed files were live-hashed twice during DU-1B.3C.1 (once in `prepare_unreferenced_readiness` and once in `execute_seed_retirement`), and a stratified 100-file live sample of the remaining priority cohort passed `100/100` on both `C:` source and `D:` CAS.
- **All 4 derived manifests are sealed LF-only UTF-8 JSONL** (`manifest_file_sha256 == immutable_manifest_sha256`), with `deletion_authorized: false`, `executable_deletion: false`, and `eligible_under_current_policy: false` recorded in each sibling `.meta.json`.

---

## 2. Sealed Derived Manifests & Protected Index

| Identifier | Path (`D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z\...`) | Full SHA-256 | Files | Allocated Bytes | Logical Bytes | Unique Digests | Unique Runs |
|---|---|---|---:|---:|---:|---:|---:|
| `du1b3c1_unreferenced_seed` | `manifests\du1b3c1_unreferenced_seed.manifest.jsonl` | `46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0` | 863 | 403,160,727 | 858,319,046 | 619 | 264 |
| `du1b3c1_unreferenced_priority` | `manifests\du1b3c1_unreferenced_priority.manifest.jsonl` | `e18fa9bcf53a4ad1f161ee877b58e5eb9e546c440945abcf411ef441ec6e908e` | 80,719 | 19,244,066,857 | 38,494,555,289 | 50,186 | 307 |
| `du1b3c1_unreferenced_priority_remaining` | `manifests\du1b3c1_unreferenced_priority_remaining.manifest.jsonl` | `a924d9b954ccf2b01c6fd2ce3d37314158820e638a5cc8e62395ca890c15d972` | 79,856 | 18,840,906,130 | 37,636,236,243 | 49,703 | 306 |
| `du1b3c1_retained_referenced` | `manifests\du1b3c1_retained_referenced.manifest.jsonl` | `3c524e8a602cd8447ed87e6feed8bcc27023832dd223c2af989a5444c5f3f77b` | 31,670 | 4,921,298,452 | 9,617,477,946 | 17,922 | 191 |
| `protected_reference_index` | `indexes\protected_reference_index.jsonl` | `4c8032f99749a96fa8e11e7fbf0f6bf5475b870ab95b0f93ce4f0949cd88053c` | 31,670 | — (`58,912,756` B file) | — | 17,922 | 191 |

**Overlap & partition identities (all verified `true`):**

- `du1b3c1_unreferenced_seed` is a strict subset of `du1b3c1_unreferenced_priority` (`863 / 863` overlap; `0` missing; `0` digest differences vs priority; `0` duplicate canonical paths; `0` shared-inode groups).
- `863 + 79,856 = 80,719` files; `403,160,727 + 18,840,906,130 = 19,244,066,857` allocated B.
- `80,719 + 31,670 = 112,389` files; `19,244,066,857 + 4,921,298,452 = 24,165,365,309` allocated B.
- Seed exclusion: `371` files (`134,379,988` allocated B, `295,571,825` logical B), 100% due to `direct_accepted_evidence`.
- Priority exclusion: `31,670` files (`4,921,298,452` allocated B, `9,617,477,946` logical B), 100% due to `direct_accepted_evidence`.
- Total new DU-1B.3C.1 footprint on `D:` (including `seed_preflight/`): `371,759,141` B retained (`354.54 MiB <= 512 MiB` limit) and `16,207,979` B scratch (`15.46 MiB <= 512 MiB` limit). (An earlier superseded draft `20261216T154254Z` that erroneously excluded `source_digest_match_recorded=null` rows was removed.)

---

## 3. Consumer Matrix, Reference Scan & Path-vs-Digest Assessment

### Supported consumers

- **`.body`-only on `raw_capture_v2`:** `SavedEvidence.get` (frozen, `research.sports.live.discover`), `replay.check_evidence` (frozen, `research.sports.live.replay`; called by `replay_record` / `replay_all`), `scoring.score.verify_source`, `scoring.fitted_check.run`, `challenger.diagnose.recover_capture_history` (targets the 2026-10-21 snapshot), `ops.backup._evidence_refs` (task `Disabled`).
- **CAS-capable without `.body`:** `Fetcher.cached`, `read_evidence_payload`, `research.sports.service._evidence_body`, `challenger.inputs.evidence_bodies_ok`, `ops.v3.CasSavedEvidence`, `capture_v3.evidence.load_response`, `verify_archive.mode_b`.
- **Distinct evidence roots (unaffected):** `scoring.score.verify_scores` / `check_settlement_evidence` (`raw_settlement_v1`), `phase2.market.is_cached` (`data/cache/sports/raw`), `challenger.capture` (`raw_challenger_itf_v1`), `weather.phase7_historical_replay` (`data/weather/phase7*`).
- **Storage-utility enumerators:** `verify_archive --mode a`, `cas_stats`, `measure_v3_layout`, `migrate_evidence`, `ntfs_compress_prospective`, `analytical.bodies`, `growth.record_capture_growth` (use `verify_archive --mode b` post-retirement).

### Scan results & limitations

- `capture_v2/accepted`: `10,633` scanned (`0` zero-byte, `0` unreadable, `0` non-dict); `1,178` in candidate runs; `1,088` `WINDOW_CAPTURE` records across `76` competitions reference `31,670` unique priority paths (`23,922` finalized contracts, `0` unfinalized contracts, `0` unfinalized records); all `90` candidate-run accepted records without `evidence` have status `MISSED` (skipped by `replay.py:64`).
- `capture_v2/attempts`: `8,088` scanned (`3` zero-byte, all outside candidate runs; `0` unreadable; `0` dir mismatch; `0` referencing candidate paths).
- `capture_v2/runs`: `3,775` scanned (`307 / 307` candidate runs present, `0` zero-byte, `0` unreadable, `0` with `evidence` key).
- `capture_v2_dev`: `43` scanned (`0` referencing, `0` unreadable).
- `data/results/prospective_review_asof/sports_capture_v2`: `8,131` scanned (`20261010T122851133298Z`–`20261021T203615308235Z`, `0` referencing, `0` unreadable).
- `capture_v3_cas`: `905` runs (`20261116T162109131048Z`–`20261130T185135024026Z`), `515` attempt dirs, `0` overlap runs; all 20 sampled accepted records point to `data/cache/sports/raw_capture_v3_cas`.
- `dynamic_candle_extra_refs = 0`, `redirected_evidence_root_refs = 0`, `digest_mismatch_with_record = 0`, `shared_inode_with_protected_added = 0`, `unresolved_artifact_count = 0`, `unresolved_runs = {}`.
- **Path-level vs digest-level independence:** Each physical `.body` path is assessed independently. In the priority cohort, `2,219` unique digests are shared between protected and unreferenced paths (`14,062` unreferenced paths share a digest with a protected path). In the seed cohort, `57` unique digests are shared (`192` unreferenced paths share a digest with a protected path). Referenced paths are always retained; distinct unreferenced paths are included when independently backed up.
- **Limitations:** Only repository-supported readers were audited (external ad-hoc scripts reading `raw_capture_v2/*.body` cannot be auto-discovered); `capture_v3_cas` sampled 20 accepted records after verifying 100% of run filenames and attempt dirs; `service._build_milestone_titles` relies on sibling `.meta.json` and `D:` CAS; `verify_archive --mode b` is required post-retirement; DU-1B.2 `digest_verify.sqlite` and DU-1B.3A/B backup reconstructions are point-in-time (`2026-12-15`) and are not permanently valid.

---

## 4. Backup Coverage & Non-Destructive Seed Preflight

- **Independent `C:` recovery package** (`C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z`, `21` files, `1,849,553,616` allocated B): unchanged. `backup_manifest_v1.json` self-hash `291fb075c591f7e4abb842f3c4f6552d6b6948198d3a95e1165224463e4120a5`, raw SHA-256 `44941b15774a5f96e543b505b11912ea7fd96c0880b758105b8826b5f455e1e0`. All `3` tar volumes passed checksum verification; `65,889` unique digests in `membership_index.jsonl`; embedded parent manifests match disk SHA-256s.
- **Authoritative `D:` CAS (`D:\kalshi-archive`, serial `2755209020`, `exFAT`, `maxone`):** `digest_verify.sqlite` covers `65,889 / 65,889` `ok_archive` (`2026-12-15T19:06:20Z`–`19:41:31Z`).
- **Full non-destructive preflight on `du1b3c1_unreferenced_seed` (`20261216T160308Z`):**
  - Decision: `PASS` (`PREFLIGHT_PASS_NO_EXECUTE`, `blockers: []`, `retired_count: 0`).
  - Manifest & live sources: `863 / 863` validated, `863 / 863` `.meta.json` verified, `863` unique live inodes, `0` hardlinks (`nlink > 1`), `403,160,727` allocated B.
  - Authoritative `D:` CAS: `619 / 619` unique digests re-verified OK; `8 / 8` resolver checks OK.
  - Independent `C:` backup: `619 / 619` unique digests freshly stream-reconstructed OK (`d_cas_paths_refused`); `863 / 863` seed source mappings covered.
  - Scratch recovery demo: `5 / 5` from `D:` CAS OK, `5 / 5` from `C:` backup OK (`production_bodies_restored: 0`).
  - Reference compatibility: `REFERENCE_COMPATIBLE`. Section 9A live protected sample: `8 / 8` distinct runs & `8 / 8` distinct accepted records (`wnba`, `seriea` × 6, `saudi`), `0` overlap with target manifest, `8 / 8` `SavedEvidence.get` OK, `8 / 8` `replay.check_evidence` OK. Section 9B simulated exclusion (unreferenced scratch): `8 / 8` `read_evidence_payload` OK, `8 / 8` `Fetcher.cached` OK (frozen `SavedEvidence` / `replay.check_evidence` fail `8 / 8` on the unreferenced scratch as expected without false-blocking).
  - Physical independence: `VERIFIED` (`C:` disk 0 NVMe vs `D:` disk 1 USB).
  - CLI authorization guard: `du1b3_retire --manifest-path ... --execute --confirm DELETE` returned exit code `2` (`manifest_not_authorized_for_execute: batch_id='du1b3c1_unreferenced_seed'`).

---

## 5. Bounded `C:` Free-Space Diagnostic & Storage Projections

### Low `C:` observation

`C:` free space is currently `below_normal` (below `75 GiB` operating reserve, above `50 GiB` warning threshold; `StorageIntent.RECOVERY_WRITE` permits safe bounded reads and exclusive `D:` recovery writes). Between `2026-12-15T22:56:10Z` (`86,040,408,064` B / `80.13 GiB`) and `2026-12-16T15:26:10Z` (`72,718,602,240` B / `67.72 GiB`), `C:` dropped by `13,321,805,824` B (`-12.41 GiB`), then sat at `73,817,657,344` B (`68.75 GiB`) after DU-1B.3C.1 verification:

- **Unchanged (`+0 B`):** `pagefile.sys` (`31,852,290,048` B / `29.66 GiB`), `hiberfil.sys` (`6,749,077,504` B / `6.29 GiB`), `swapfile.sys` (`16,777,216` B / `0.02 GiB`), Docker/WSL VHDXs (`46.66 GiB` total), `C:\KalshiRecovery` (`1,849,553,616` B / `1.72 GiB`, `21` files).
- **Confirmed small growth:** `Cursor/User/globalStorage/state.vscdb` grew `+109,645,824` B (`+104.57 MiB`, `5,856,395,264` → `5,966,041,088` B); Kalshi repo (excluding `.git`, `.venv`, raw/CAS trees) had `10` modified files totaling `267,759` B (`0.26 MiB`).
- **Unexplained (~`12.3 GiB`):** Not conclusively attributed without elevated `vssadmin` (`latest_vss_event8231_utc` moved to `2026-12-16T08:06:24Z` during an `-0.89 GiB` overnight drop) or a deep system crawl. Largest watcher drops occurred at `2026-12-15T22:59–23:15Z` (`79.94 → 74.59 GiB`), `23:51Z` (`-0.74 GiB`), and `2026-12-16T14:56–15:15Z` (`71.97 → 67.67 GiB`).

### Projections (physical allocated bytes, refreshed at `2026-12-16T16:11Z`)

*All recovery figures are verified potential (not yet observed reclamation). The `1,849,553,616` B recovery package is already resident on `C:` and is NOT subtracted again. Seed recovery is NOT double-counted.*

| Metric | Bytes | GiB / MiB |
|---|---:|---:|
| Current `C:` free (`readiness_report.json` snapshot: `74,093,236,224` B) | 73,817,657,344 | 68.7481 GiB |
| Current `D:` free (`readiness_report.json` snapshot: `170,056,089,600` B) | 170,030,268,416 | 158.3530 GiB |
| Current deficit vs `75 GiB` (`80,530,636,800` B) | 6,712,979,456 | 6.2519 GiB |
| Current deficit vs `100 GiB` (`107,374,182,400` B) | 33,556,525,056 | 31.2519 GiB |
| New unreferenced seed recovery (`863` files) | 403,160,727 | 0.3755 GiB (384.48 MiB) |
| Remaining unreferenced priority recovery (`79,856` files) | 18,840,906,130 | 17.5470 GiB |
| Total unreferenced recovery (`80,719` files) | 19,244,066,857 | 17.9224 GiB |
| Projected `C:` free after seed | 74,220,818,071 | 69.1235 GiB |
| Projected `C:` free after full unreferenced retirement | 93,061,724,201 | 86.6705 GiB (`+11.6705 GiB` vs 75 GiB) |
| Referenced allocation retained (`31,670` files) | 4,921,298,452 | 4.5833 GiB |
| Additional recovery needed to reach `100 GiB` after full unreferenced retirement | 14,312,458,199 | 13.3295 GiB |

---

## 6. Executable Retirement Sequence (Later Authorization Only)

1. **Stage A — Unreferenced seed (`863` files, `403,160,727` B):** After explicit operator authorization tied to `du1b3c1_unreferenced_seed` SHA-256 `46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0`, allowlist the pair in `AUTHORIZED_EXECUTION_MANIFESTS` (`research/storage/du1b3_retire.py`) with an explicit token, revalidate all 863 sources/CAS/backup/references immediately before deletion, and execute via `execute_seed_retirement(..., execute=True)` with stop-on-error and durable JSONL ledger on `D:`.
2. **Stage B — Seed post-retirement verification:** Verify the durable ledger (`863` retired, `0` failed, `0` outside manifest), observed `C:` free-space reclamation, surviving `.meta.json` receipts, `D:` CAS integrity (`verify_archive --mode b`), sampled `C:` backup recovery, protected reference paths (`SavedEvidence.get` / `replay.check_evidence`), and frozen protocol pins. Do not auto-advance to Stage C.
3. **Stage C — Remaining unreferenced priority (`79,856` files, `18,840,906,130` B):** After separate operator authorization tied to `du1b3c1_unreferenced_priority_remaining` (`a924d9b954ccf2b01c6fd2ce3d37314158820e638a5cc8e62395ca890c15d972`) or deterministic sealed sub-batches derived from it, run bounded, resumable, stop-on-error batches reusing the same retirement engine. Immediately prior to each batch, perform full per-source live SHA-256/inode/size/nlink/reparse/`.meta.json` validation (all `79,856` rows have `source_digest_match_recorded` either `null` or `true` from 2026-12-15), fresh authoritative `D:` CAS digest reconstruction, fresh `C:` backup tar/digest verification, and a fresh `capture_v2` reference scan.

### Preserved referenced evidence (`31,670` files, `4,921,298,452` B)

All `31,670` referenced `.body` files stay untouched in place and are cataloged in `du1b3c1_retained_referenced.manifest.jsonl` (`3c524e8a602cd8447ed87e6feed8bcc27023832dd223c2af989a5444c5f3f77b`). A future bounded, ephemeral replay workspace on `D:` (staging required `.body` files from `D:` CAS for frozen `SavedEvidence` / `replay.py` invocation without altering frozen code) may eventually reclaim this remaining `4.58 GiB`, subject to demonstrating exact frozen-protocol compatibility and separate milestone authorization.

---

## 7. Verification Record

- **Storage regression suite:** `137 passed, 0 failed, 0 skipped, 0 deselected` across all 9 `tests/test_storage*.py` files (including 9 new tests in `tests/test_storage_du1b3c1.py`); `42` unrelated non-storage test files in `tests/` were not run.
- **Frozen protocol pins:** `sports.live.run verify` OK (`313` competitions), `sports.ops.collector_v3 verify-manifest` OK (`protocol_hash=2d4ed290...`, `activated=false`), `weather.collector_ops verify-pins` OK (`protocol_sha256=cc33e71d...`, `calibration_integrity_ok=true`, `method_integrity_ok=true`).
- **Tasks & flags:** `SportsBackup`, `SportsProspective`, `SportsV2Settle`, `WeatherProspective` all `Disabled`; `StorageWatcher` `Running`. `sports_capture_storage_pause.json` present; `du1b3_retirement.lock` absent; all 4 `StorageConfig` write flags `false`; `source_retirement_proposal.json` `authorized_to_delete_bodies_now=false`.
