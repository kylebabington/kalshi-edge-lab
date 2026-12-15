# DU-1B.1 Raw Evidence Deduplication and Reclamation Eligibility (2026-12-15)

RESEARCH_ONLY / NO_BET. Overall: **PARTIAL**.

Run root: `D:\kalshi-edge-lab-data\warehouse\du1b1_eligibility\20261215T173544Z\`

**Confirmed: no source files were deleted, moved, renamed, rewritten, or otherwise retired.**

## Headline

Among **206,144** censused `raw_capture_v2` bodies (709/1641 runs; time-budget stop):

| Metric | Count | Allocated bytes |
|---|---:|---:|
| Examined | 206,144 | 50,728,215,757 (~47.25 GiB) |
| Exact CAS presence (live and/or archive) | 206,144 (100%) | 50,728,215,757 |
| Missing CAS | 0 | 0 |
| Reconstruction verified (sampled) | 2,017 | 631,167,783 (~0.59 GiB) |
| Presence-only (needs more verify) | 204,127 | 50,097,047,974 (~46.66 GiB) |
| Unique / unprotected on C: only | 0 | 0 |

All examined bodies remain **BACKUP_BLOCKED** under current policy (no independent off-volume CAS backup). `authorized_to_delete_bodies_now` remains **false**.

## Free space

| | C: | D: |
|---|---|---|
| Resume session start | 87,069,675,520 (~81.07 GiB) | 171,507,580,928 |
| Session end | 87,626,240,000 (~81.59 GiB) | 170,925,096,960 |
| Need for 100 GiB free C: | ~18.41 GiB | |

(D: briefly unavailable mid-first attempt; census resumed from SQLite checkpoint.)

## Method (reuse)

- Digest catalog from `D:\kalshi-archive\manifests\sports_evidence_cas_v1.jsonl` → **228,709** unique sha256
- O(1) `cas.blob_paths` against live D: CAS + archive CAS (same volume ≠ independent backup)
- Recorded meta digests distinguished from recomputed samples
- Reconstruction via `read_blob` only (sources never hidden/deleted)
- 846-run prospective verify treated as historical certification, not live proof for every object

## Classification queues

| Queue | Files | Allocated |
|---|---:|---:|
| A technically verified redundant | 2,017 | 0.59 GiB |
| B needs archive verification | 204,127 | 46.66 GiB |
| C reference blocked | 0 | 0 |
| D backup blocked (cross-cutting) | 206,144 | 47.25 GiB |
| E unique/protected | 0 | 0 |
| F unknown | 0 | 0 |

Proposed batch manifests: `...\batches\*.jsonl` (2,124 batch files). **Not executable. Not authorized.**

## Path to 100 GiB free C:

- **Can redundant raw bodies alone cover the need?** Yes — A+B ≈ **47.25 GiB** examined CAS-present vs ~**18.41 GiB** needed.
- Fully verified (A) alone: **0.59 GiB** (insufficient until more reconstruction samples).
- Subject to technical validation (B): **46.66 GiB**.
- Subject to backup + operator auth: **entire A+B**.
- Minimum covering batch set: listed in `pathway.json` (accumulates ~18.42 GiB from largest B/A run batches).
- Combined physical unique reduction if C: copies retired: **~0** for unique evidence (bytes already on D:); C: frees; independent copy count drops C+D → D-only.

## Blockers

**Technical:** census incomplete (709/1641 runs); 204,127 presence-only pending reconstruction verification (0 fails in 600+ verify-pass sample).

**Policy:** retirement token false; independent off-volume backup required.

**Operational:** D: blip interrupted first attempt; resumed successfully.

## Tests

`tests/test_storage_du1b1.py` + analytical + isolation: **43 passed, 1 skipped**.

## Next action (not started)

1. Resume census for remaining ~932 runs.
2. Expand reconstruction verify across B-queue (bounded) to grow A.
3. Obtain independent off-volume backup of archive CAS **or** approved class-specific policy revision.
4. Separate operator authorization before any retirement execution.

Stop after DU-1B.1.
