# DU-1B.2 Targeted Reconstruction Verification and Retirement Readiness (2026-12-15)

RESEARCH_ONLY / NO_BET. Overall: **PASS**.

Root: `D:\kalshi-edge-lab-data\warehouse\du1b2_readiness\20261215T190548Z\`

**Confirmed: no pre-existing source was deleted, moved, renamed, rewritten, compacted, or retired.**

## Headline

| Metric | Value |
|---|---|
| Priority cohort allocated on C: | 24,165,365,309 bytes (~**22.51 GiB**) |
| Bodies | 112,389 |
| Unique digests | 65,889 |
| Exact-byte CAS reconstructions OK | **65,889 / 65,889 (0 fail)** |
| Technically verified bodies | **112,389 / 112,389** |
| Unique compressed CAS on D: | 1,403,766,969 bytes (~**1.31 GiB**) |
| Seed batch | 1,234 bodies / ~513 MiB |
| Eligible under current policy | **0 bytes** (BACKUP_BLOCKED) |
| Status | `TECHNICALLY_VERIFIED_PENDING_BACKUP_AND_AUTHORIZATION` |
| Covers ~18.6 GiB need for 100 GiB free C: | **Yes (technically)** |

## Corrected accounting

Retiring verified C: copies **does** reduce combined physical storage by the C: allocated bytes retired (minus any new independent backup). Unique *information* may stay unchanged; independent failure domains drop C+D→D unless an off-volume backup is added.

If this cohort were retired after an independent backup of unique CAS (~1.31 GiB):

- C: recovery ≈ **22.51 GiB**
- Combined physical reduction ≈ **22.51 − 1.31 ≈ 21.2 GiB**
- Failure domains remain 2

## Manifests (not executable)

- Seed: `manifests/du1b2_seed_initial.manifest.jsonl`  
  sha256 `55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b`
- Priority: `manifests/du1b2_priority_target_20gib.manifest.jsonl`  
  sha256 `efe279859067cd692aeb36e848574aeaf2eb304a4ec6d7f269e6c047051d9b64`

Both: `eligible_under_current_policy=false`.

## References

`Fetcher.cached` already falls back to `read_evidence_payload` when `.body` is absent and `meta.storage` exists. Seed simulations 15/15 CAS-resolve without body. `reference_blocked=false` for this equivalence class (limitations documented).

## Operator options

Recommended for review only: **B — independent off-volume backup of unique compressed CAS, then authorized retirement.**  
C (accept single-volume risk) is not authorized and increases residual loss risk.

## Census resume (secondary)

Bodies now **270,003** / ~60.7 GiB allocated in DU-1B.1 DB (still partial; time budget).

## Next action

Create/verify an **off-volume** independent backup of the unique CAS set (~1.31 GiB for this cohort, plus manifests), then seek separate operator authorization for the sealed seed manifest — still no automatic retirement.

Stop after DU-1B.2.
