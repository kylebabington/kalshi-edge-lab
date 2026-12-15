# DU-1B ranked reclamation queue (2026-12-15)

RESEARCH_ONLY / NO_BET. **Deletion not authorized.** Full JSON: pilot `reports/reclamation_queue.json`.

## Path to 100 GiB free C: / ≥15 GiB reclaim

At end-of-pilot C: free ~82.8 GiB → need ~**17.2 GiB** more for 100 GiB preferred.

| Question | Answer |
|---|---|
| Credible ≥15 GiB path? | **Yes, conditional** |
| Primary lever | `raw_capture_v2` ≥**25.75 GiB** allocated (partial inventory) |
| Secondary | v3+v2 scores + candles ~**4.2 GiB** after TIER acceptance |
| Verified reclaimable today | **0 GiB** (policy + backup blockers) |

Condition: digest reconciliation proving enough bodies are either (A) exact-byte preserved in accepted CAS with policy, or (B) independently backed up off-volume — then separate retirement auth. Sample 30/30 CAS hits must **not** be extrapolated as 100% of the class.

## Ranked candidates (by physical allocated)

1. **raw_capture_v2 bodies** (~25.75+ GiB, partial) — MIXED tier; Approach A/B/C assessed on sample; blockers: retirement token, independent backup, incomplete census, frozen pins
2. **evidence_blobs_v3_cas** (~3.62 GiB, partial) — TIER_1 CAS; not a C: reclaim via conversion alone
3. **capture_v3_cas_scores** (~2.64 GiB) — TIER_3-leaning; analytical parquet demonstrated (~8× phys on sample)
4. **results** (~1.49 GiB) — TIER_3 / derivable; not converted this pilot
5. **capture_v2_scores** (~1.47 GiB) — TIER_3-leaning; ~4.7× sample phys
6. **capture_v2_records** (~0.71 GiB) — TIER_2 + linked TIER_1 body deps; do not double-count with bodies
7. **candles** (~0.07 GiB) — small; ~32× sample phys; historical rebuildability uncertain

## Blocker categories

- **Technical:** partial raw_v2 inventory; no full-class convert within 2 GiB pilot budget; digest set-diff not built
- **Missing evidence:** bodies without verified CAS copy remain unique exact bytes; hash ≠ bytes
- **Policy/auth:** `authorized_to_delete_bodies_now=false`; same-volume D: archive ≠ independent backup; no class-specific retirement approval

## Next executable action (still not retirement)

Complete raw_capture_v2 allocated recount + C: body digest set difference vs D: `evidence_blobs_v1` / archive; publish partition classifications (A-eligible vs must-retain). Expand analytical warehouse for scores. Draft off-volume backup requirements for any irreversible retirement proposal.
