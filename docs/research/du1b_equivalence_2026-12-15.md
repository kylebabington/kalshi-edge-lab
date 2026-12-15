# DU-1B equivalence validation (2026-12-15)

RESEARCH_ONLY / NO_BET. Validation does **not** authorize deletion.

| Candidate | Analytical | Lossless informational | Exact-byte | Lossy | Overall |
|---|---|---|---|---|---|
| scores_v3 | PASS | NOT_CLAIMED (nested JSON as text fields) | FAIL | N/A | PASS |
| scores_v2 | PASS | NOT_CLAIMED | FAIL | N/A | PASS |
| capture_records | PASS | NOT_CLAIMED (contracts/evidence as JSON text) | FAIL | N/A | PASS |
| raw_meta | PASS | NOT_CLAIMED | FAIL | N/A | PASS |
| candles | PASS | NOT_CLAIMED | FAIL | N/A | PASS |
| weather sample | PARTIAL | FAIL | FAIL | PASS (explicit) | PARTIAL |
| body extract C | PARTIAL | FAIL | FAIL | PASS (explicit) | PARTIAL |
| body approach A | — | — | PASS vs CAS digest when hit | — | sample only |
| body approach B | — | PASS for JSON round-trip in sample | FAIL (whitespace/order) | — | sample only |

Checks included: completion markers, row counts, stable IDs, source_path/hash provenance, null counts, duplicate IDs, spot source fields for scores.

Incomplete partitions without `_SUCCESS.json` are not queryable.
