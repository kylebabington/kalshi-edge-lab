# DU-1B conversion benchmark (2026-12-15)

RESEARCH_ONLY / NO_BET. Sample-level only. Codec: zstd. Sources unmodified.

Pilot: `D:\kalshi-edge-lab-data\warehouse\du1b_pilot\20261215T170249Z\`

## Summary table

| Candidate | Src files | Src logical | Src alloc | Out logical/alloc | Man+val overhead | Duration s | Phys ratio | Equivalence |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| scores_v3 | 300 | 2,044,910 | 2,044,910 | 256,851 | 58,822 | 8.6 | 7.96 | analytical PASS |
| scores_v2 | 300 | 836,652 | 836,652 | 179,783 | (in manifest) | — | 4.65 | analytical PASS |
| capture_records | 200 | 790,353 | 790,353 | 121,336 | — | — | 6.51 | analytical PASS |
| raw_meta | 250 | 236,421 | 236,421 | 73,466 | — | — | 3.22 | analytical PASS |
| candles | 80 | 1,456,888 | 1,456,888 | 45,869 | — | — | 31.76 | analytical PASS |
| weather | 40 | 119,583 | 119,583 | 6,447 | — | — | 18.55 | lossy PARTIAL |
| bodies A/B/C | 30 | 16,636,092 | 8,369,493 | C extract ~13,419 | — | 329.7 | — | A: exact elsewhere; B: JSON info; C: lossy |

NTFS compression on sampled sources: **0** compressed files observed in score/meta/candle samples.

## Accounting rules applied

- Logical ≠ reclaimable physical
- Potential gross C: recovery = source allocated (if separately retired)
- Net combined = gross − retained D: − manifest overhead
- No double-count of junction targets / hardlinks / shared CAS
- Extrapolation to full class is **not** verified reclaim

## Body approaches

See `reports/raw_body_assessment.json`. Sample CAS exact-byte hit rate **100%** (30/30) — do not generalize without digest census. Same-volume D: archive is not independent backup.
