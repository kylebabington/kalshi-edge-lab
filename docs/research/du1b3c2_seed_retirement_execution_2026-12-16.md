# DU-1B.3C.2 — Unreferenced Seed Retirement Execution (Stage A & Stage B, 2026-12-16)

**Status:** `PASS` (Stage A & Stage B complete)  
**Posture:** `RESEARCH_ONLY / NO_BET`  
**Canonical execution run root (`D:`):** `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T193116Z`  
**Preflight report:** `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T193116Z\preflight_report.json`  
**Execution report:** `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T193116Z\execution_report.json`  
**Durable ledger:** `D:\kalshi-edge-lab-data\warehouse\du1b3_retirement\20261216T193116Z\retirement_ledger.jsonl`  
**Ledger SHA-256:** `3aba7e3e642e367de68f5eb7dad818368a4fc7040b6fe8002354c016f15b4b11` (`1,973,659` B, `1,737` rows)  
**Files deleted outside authorized manifest:** `0`  
**Final execution authorization state:** **CLOSED** (`AUTHORIZED_EXECUTION_MANIFESTS = frozenset()`; zero manifests authorized for destructive execution)

---

## 1. Exact Operator Authorization & Engine Enforcement

The operator authorized permanent retirement of **only**:

- **Batch identifier:** `du1b3c1_unreferenced_seed`
- **Manifest path:** `D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z\manifests\du1b3c1_unreferenced_seed.manifest.jsonl`
- **Exact SHA-256:** `46e3148b0a086156d7c37cc60c0381711486b5ebc8933e4ec1c2f340a8e3aae0`
- **Expected count / allocated / logical / unique digests:** `863` files / `403,160,727` B (`384.48 MiB`) / `858,319,046` B / `619` unique digests

### Authorization-boundary hardening (prior to Stage A)

- Moved `AUTHORIZED_EXECUTION_MANIFESTS` into `research/storage/du1b3/retire.py` as the single source of truth, re-exported in `research/storage/du1b3_retire.py`, and removed the original blocked `du1b2_seed_initial` (`1,234` files, `55e11d59...`) from executable authorization (preserving its manifest and historical reports unchanged).
- Enforced `(batch_id, manifest_sha256.lower(), int(expected_count)) in AUTHORIZED_EXECUTION_MANIFESTS` inside `validate_authorization()` whenever `execute=True`, preventing direct calls to `execute_seed_retirement()` from bypassing the CLI allowlist via arbitrary `expected_batch_id` / `expected_manifest_sha256` arguments.
- Enforced `1 <= max_sub_batch <= 100` (`DEFAULT_MAX_SUB_BATCH`) on both CLI and engine when `execute=True`, `d_free_bytes >= D_RESERVE` (`50 GiB`) in `_policy_gate_problems()`, hardlink-ambiguity blocking (`hardlink_entries_nlink_gt_1 > 0`) when `execute=True`, and exact `before_execute_free` / `after_execute_free` measurements immediately around the unlink loop.

### Clarification of DU-1B.2 verification record (without rewriting sealed historical artifacts)

DU-1B.3C.1 established that across the `112,389` rows of `du1b2_priority_target_20gib.manifest.jsonl`, DU-1B.2 recorded `source_digest_match_recorded: true` for **`50`** rows (all matching `expected_source_digest`) and `null` for the remaining **`112,339`** rows (`0` mismatches). The four verification tiers are strictly distinct:

1. **Recorded source digest:** digest stored in `meta.json` / DU-1B.2 manifest row metadata without live `.body` re-hashing (`112,339` of `112,389` DU-1B.2 parent rows).
2. **Freshly recomputed live source digest:** live byte-by-byte SHA-256 of the on-disk `.body` file (`50` in DU-1B.2; **all `863/863`** seed files in DU-1B.3C.1 and again in DU-1B.3C.2 preflight; `100/100` stratified sample of remaining priority in DU-1B.3C.1).
3. **Authoritative CAS reconstruction:** decompressing and hashing the stored blob on `D:\kalshi-archive` (serial `2755209020`) — `65,889/65,889` in DU-1B.2 (`2026-12-15`), freshly re-verified `619/619` pre- and post-retirement for `du1b3c1_unreferenced_seed`.
4. **Independent backup reconstruction:** streaming and hashing logical bytes from `C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z` with `D:` CAS fallback refused — `65,889/65,889` in DU-1B.3A/B (`2026-12-15`), freshly re-verified `619/619` in DU-1B.3C.2 preflight.

---

## 2. Fresh Mandatory Preflight & Stage A Execution

Executed under exclusive `du1b3_retirement.lock` (`2026-12-16T19:31:15Z`–`19:38:10Z`, `415.7s`, exit `0`):

- **Fresh preflight (`20261216T193116Z`):** `PASS` (`ELIGIBLE_FOR_SEED_EXECUTION`, `blockers: []`).
  - Manifest checksum, path safety, `C:` volume serial `3932132661`, non-reparse, exact count: `863/863` OK.
  - Live sources & metadata: `863/863` SHA-256 + inode + size validated (`execution_mode: fresh`), `863/863` `.meta.json` present, `863` unique live inodes, `0` hardlinks (`nlink > 1`).
  - Authoritative `D:` CAS (`D:\kalshi-archive`, serial `2755209020`): `619/619` unique digests verified OK, `8/8` resolver checks OK.
  - Independent `C:` backup: `619/619` unique digests freshly stream-reconstructed OK (`d_cas_paths_refused`), `863/863` source mappings covered, `3/3` tar volumes OK.
  - Physical disk independence: `VERIFIED` (`C:` disk 0 NVMe vs `D:` disk 1 USB).
  - Reference compatibility: `REFERENCE_COMPATIBLE` (`10,633` accepted, `8,088` attempts, `8,131` snapshot scanned; `0` referenced seed bodies; `0` dynamic candle / redirected root refs; live protected sample `8/8` `SavedEvidence.get` OK, `8/8` `replay.check_evidence` OK; simulated exclusion `8/8` `read_evidence_payload` & `Fetcher.cached` OK).
  - Policy gates: collectors `Disabled`, `pause` flag present, `StorageConfig` write flags all `false`, `source_retirement_proposal.json` `authorized_to_delete_bodies_now=false`, `D:` free `158.35 GiB >= 50 GiB` reserve; `C:` in `below_normal` recovery band (`66.97 GiB`, permitted for bounded reads & exclusive `D:` writes).
- **Stage A execution (9 sub-batches: `100 × 8 + 63`):**
  - `authorized_count`: **`863`** | `retired_count`: **`863`** | `retired_this_run`: **`863`** | `reconciled_count`: **`0`** | `failed_count`: **`0`** | `unattempted_count`: **`0`** | `files_deleted_outside_manifest`: **`0`**.
  - `logical_bytes_retired`: **`858,319,046` B** | `allocated_bytes_retired`: **`403,160,727` B** (`384.48 MiB`).
  - Every sub-batch confirmed `collector_any_busy: false`, `pause_present: true`, `lock_owned: true`.
  - Durable ledger (`1,737` rows): `PREFLIGHT: 1`, `INTENT: 863`, `RESULT: 863` (all `retired`), `SUBBATCH: 9`, `COMPLETE: 1`; `load_ledger_state` `problems: []`; exact 1-to-1 path match with `du1b3c1_unreferenced_seed.manifest.jsonl` (`0` outside manifest).

---

## 3. Actual Physical Storage Recovery

| Checkpoint | `C:` Free (Bytes / GiB) | `D:` Free (Bytes / GiB) |
|---|---:|---:|
| Pre-CLI (`19:31:15Z`) | `71,952,338,944` (`67.0108 GiB`) | `170,028,171,264` (`158.3511 GiB`) |
| Immediately before first unlink (`before_execute_free`) | `70,308,020,224` (`65.4794 GiB`) | `170,002,612,224` (`158.3273 GiB`) |
| Immediately after last unlink (`after_execute_free`) | `70,708,711,424` (`65.8526 GiB`) | `170,000,646,144` (`158.3254 GiB`) |
| After engine `verify_post_retirement` (`after_free`) | `70,708,314,112` (`65.8523 GiB`) | `170,000,646,144` (`158.3254 GiB`) |
| After full Stage B verification (`19:43:24Z`) | `70,460,780,544` (`65.6217 GiB`) | `169,979,412,480` (`158.3057 GiB`) |

- **Actual allocated bytes retired:** **`403,160,727` B (`384.48 MiB`)**.
- **Observed `C:` change during the unlink loop (`after_execute_free - before_execute_free`):** **`+400,691,200` B (`+382.13 MiB`)** — a difference of **`-2,469,527` B (`-2.36 MiB`, `-0.61%`)** vs expected allocation, attributable to concurrent host disk activity and/or NTFS metadata/resident-file retention during execution.
- **Unrelated host disk variance outside the unlink loop:** during the ~6.5-minute preflight before the first unlink, `C:` decreased by **`-1,644,318,720` B (`-1.5314 GiB`)**, and between `after_execute_free` and Stage B completion `C:` decreased by `-247,930,880` B (`-236.45 MiB`), yielding an end-to-end `C:` delta of `-1,491,558,400` B (`-1.3891 GiB`). Observed net `C:` free space is therefore distinguished from actual retired allocation (`403,160,727` B) and immediate unlink-window reclamation (`+400,691,200` B).
- **Additional `D:` footprint (`20261216T193116Z`):** `2,014,496` B (`1.92 MiB`) audit/ledger/reports + `32,408,725` B (`30.91 MiB`) scratch (including pre- and post-retirement recovery demos and simulated exclusion); total `34,423,221` B (`32.83 MiB`). `D:` total delta `-48,758,784` B (`-46.50 MiB`, incl. exFAT cluster rounding).
- **Current `C:` backup footprint:** unchanged at **`1,849,553,616` B (`21` files)**.

---

## 4. Stage B Post-Retirement Verification

- **Evidence preservation:** `863/863` retired `.body` paths absent; `863/863` sibling `.meta.json` receipts present; `371/371` excluded seed `.body` paths still present; all `31,670` retained-referenced paths have `0` overlap with the retirement ledger (`1,000/1,000` stratified existence sample present).
- **All 6 sealed manifests unchanged:** `du1b2_seed_initial` (`55e11d59...`), `du1b2_priority_target_20gib` (`efe27985...`), `du1b3c1_unreferenced_seed` (`46e3148b...`), `du1b3c1_unreferenced_priority` (`e18fa9bc...`), `du1b3c1_unreferenced_priority_remaining` (`a924d9b9...`), `du1b3c1_retained_referenced` (`3c524e8a...`).
- **Authoritative `D:` CAS (post-retirement):** `619/619` unique retired digests verified and reconstructed to expected bytes (`0` problems).
- **Independent `C:` recovery package (post-retirement):** `backup_manifest_v1.json` raw SHA-256 `44941b15...` OK, self-hash `291fb075...` OK, `1,849,553,616` B, `21` files, `verify_package_level` `3/3` tar checksums OK (`problems: []`).
- **Actual evidence consumers on genuinely retired paths (`16` stratified: `11` `kalshi`, `5` `espn`):** `Fetcher.cached` `16/16` OK (plus engine `verify_post_retirement` `8/8` OK), `read_evidence_payload` `16/16` OK, `service._evidence_body` `16/16` OK (`raw_capture_v2` non-empty), `challenger.inputs.evidence_bodies_ok` `16/16` OK (synthetic record pointing at genuinely retired `.body`). Calling frozen `SavedEvidence.get` on a genuinely retired unreferenced body raised `EvidenceError` as expected.
- **Protected frozen-reader dependencies (post-retirement):** `8/8` distinct runs and `8/8` distinct accepted records present on disk, `0` overlap with ledger, `8/8` `SavedEvidence.get` OK, `8/8` `replay.check_evidence` OK.
- **Recovery demonstrations (into `D:` scratch, zero production paths recreated):** pre-execution `5/5` `D:` CAS & `5/5` `C:` backup OK; **post-retirement** (`scratch\post_recovery_demo`) `5/5` `D:` CAS & `5/5` `C:` backup OK (`prod_recreated: 0`, `D:` CAS fallback refused on `C:` branch).
- **Archive verification (Mode B):** permanent inventory `D:\kalshi-archive\manifests\historical_evidence_inventory_v1.jsonl` (`240,894` rows, SHA-256 `8b734ea46b64b3129e5439c7dd5a26007be2de91e7d44b1194d95a829815e5b6`, `inventory_sha256_ok: true`): **all `863/863`** retired seed rows match `logical_sha256` (`0` mismatches); `verify_archive(mode="b", sample_limit=2000)` passed **`2,000/2,000`** (`1,299` unique hashes, `7` runs, `0` missing, `0` corrupt, `blocking_issues: []`, `sampled: true` — not a full `240,894`-row Mode B pass; manifest-scoped CAS reconstruction covered `619/619` = 100% of retired unique digests).
- **Frozen protocols & system state:** `sports.live.run verify` OK (`313` competitions), `sports.ops.collector_v3 verify-manifest` OK (`protocol_hash=2d4ed290...`, `activated=false`), `weather.collector_ops verify-pins` OK (`protocol_sha256=cc33e71d...`, calibration & method integrity OK). Scheduled tasks: `SportsBackup`, `SportsProspective`, `SportsV2Settle`, `WeatherProspective` all `Disabled`; `StorageWatcher` `Running`. `sports_capture_storage_pause.json` present; `du1b3_retirement.lock` released cleanly (`absent`); all 4 `StorageConfig` write flags `false`; `source_retirement_proposal.json` `authorized_to_delete_bodies_now=false`.

---

## 5. Authorization Closure & Stage C Readiness (Not Executed)

- **Closed authorization:** `AUTHORIZED_EXECUTION_MANIFESTS` in `research/storage/du1b3/retire.py` (shared with `research/storage/du1b3_retire.py`) is reset to **`frozenset()`**. `du1b3c1_unreferenced_seed` is recorded as `COMPLETED_AND_CLOSED` in read-only `COMPLETED_EXECUTION_MANIFESTS`. Re-invoking `--execute` or `execute=True` is refused; non-destructive preflight and ledger inspection (`--resume-ledger` without `--execute`, `load_ledger_state`) remain available.
- **Sealed remaining-priority manifest (not authorized):**
  - Identifier: `du1b3c1_unreferenced_priority_remaining`
  - Path: `D:\kalshi-edge-lab-data\warehouse\du1b3c1_readiness\20261216T155751Z\manifests\du1b3c1_unreferenced_priority_remaining.manifest.jsonl`
  - SHA-256: `a924d9b954ccf2b01c6fd2ce3d37314158820e638a5cc8e62395ca890c15d972`
  - Count / allocated / unique digests: `79,856` files / `18,840,906,130` B (`17.5470 GiB`) / `49,703` unique digests
- **Engine suitability & concrete remaining blockers:** `execute_seed_retirement` supports bounded sub-batches (`<= 100`), durable resumable JSONL ledgers, and stop-on-error, **but** calling it directly once on all `79,856` files would re-hash all `79,856` live `.body` files + `49,703` `D:` CAS blobs + `49,703` `C:` tar members in a single monolithic preflight (potentially hours over USB 3.0 `D:`) and keep a single large execution window open. Concrete remaining blockers:
  1. No explicit operator authorization for Stage C or its sub-batch manifest SHA-256s (`AUTHORIZED_EXECUTION_MANIFESTS` is empty; general `authorized_to_delete_bodies_now=false`).
  2. Fresh per-source live SHA-256/inode/size/nlink/reparse/`.meta.json` validation is not yet complete for the `79,856` files (do not treat DU-1B.2's `null` `source_digest_match_recorded` rows as live verification).
  3. Fresh `D:` CAS reconstruction, fresh `C:` backup tar/digest verification, and fresh `capture_v2` reference scan are required immediately before each authorized batch.
  4. `31,670` referenced `.body` files (`4,921,298,452` B) remain excluded for frozen `.body`-only consumers.
  5. Ongoing unrelated `C:` host disk drops (`-1.53 GiB` during Stage A preflight alone) erode headroom unless diagnosed separately.
- **Recommended batching approach (without executing):** Split `du1b3c1_unreferenced_priority_remaining` deterministically (by sorted run/path, LF-only, checksum-sealed on `D:`) into **`8`–`10` bounded sealed sub-batches of `~8,000`–`10,000` files** (`~1.8`–`2.3 GiB` each, each reusing `execute_seed_retirement` with `--max-sub-batch 100`, durable ledger, and stop-on-error), or `4`–`5` batches of `~16,000`–`20,000` files, authorizing one batch at a time (or a narrow explicitly listed wave), running a single fresh `capture_v2` reference check + per-batch live source/CAS/backup verification immediately before each batch, verifying Mode B and observed `C:` reclamation between batches, and closing each batch's authorization on completion. Do not create any additional backup package.

---

## 6. Updated `C:` Recovery Projections (from Post-Stage-B `70,460,780,544` B / `65.6217 GiB`)

*Verified potential allocation; recovery package already resident on `C:` and not subtracted again; seed already retired and not double-counted.*

- Current deficit vs `75 GiB`: `10,069,856,256` B (`9.3783 GiB`).
- Current deficit vs `100 GiB`: `36,913,401,856` B (`34.3783 GiB`).
- Projected `C:` free after full remaining-priority retirement (`+18,840,906,130` B): **`89,301,686,674` B (`83.1687 GiB`)** — `+8,771,049,874` B (`+8.1687 GiB`) above `75 GiB`.
- Additional recovery needed to reach `100 GiB` after remaining-priority retirement: **`18,072,495,726` B (`16.8313 GiB`)** (and `4,921,298,452` B / `4.5833 GiB` remains retained as referenced evidence).
