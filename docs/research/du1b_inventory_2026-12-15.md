# DU-1B bounded physical inventory (2026-12-15)

RESEARCH_ONLY / NO_BET. Measured during pilot run `20261215T170249Z`. Do not invent sizes from DU-0.

Full JSON: `D:\kalshi-edge-lab-data\warehouse\du1b_pilot\20261215T170249Z\reports\inventory.json`

## Method

- Resumable class-by-class walks with time budgets
- Logical + `GetCompressedFileSizeW` allocated bytes
- **Skip** `evidence_blobs_v1` junction as C: bytes (reparse probe only)
- Partial classes preserve progress; incomplete walks marked

## Results (allocated on C:)

| Class | Allocated | Logical | Files | Complete |
|---|---:|---:|---:|---|
| raw_capture_v2 | 27.65 GiB | 54.86 GiB | 243,840 | partial |
| evidence_blobs_v3_cas | 3.62 GiB | 3.62 GiB | 139,520 | partial |
| capture_v3_cas_scores | 2.64 GiB | 2.64 GiB | 48,496 | yes |
| results | 1.49 GiB | 1.49 GiB | 42,272 | yes |
| capture_v2_scores | 1.47 GiB | 1.47 GiB | 107,096 | yes |
| sports_normalized | 0.84 GiB | 0.84 GiB | 943 | yes |
| capture_v2_records | 0.71 GiB | 0.71 GiB | 22,496 | yes |
| sports_predictions | 0.56 GiB | 0.56 GiB | 626 | yes |
| capture_v3_cas_records | 0.44 GiB | 0.44 GiB | 9,531 | yes |
| weather_cache | 0.33 GiB | 0.33 GiB | 6,839 | yes |
| raw_capture_v3_cas | 0.10 GiB | 0.10 GiB | 121,083 | partial |
| candles | 0.07 GiB | 0.07 GiB | 5,999 | yes |
| weather_phase7 | ~9 MiB | ~9 MiB | 1,763 | yes |
| evidence_blobs_v1 | 0 on C: | — | — | junction → D: |

**C: attributed subtotal (incl. partial):** ~40.83 GiB allocated / ~68.03 GiB logical.

Overlap note: meta+body share directories but are distinct files; records pin body digests — do not double-count reclaim.
