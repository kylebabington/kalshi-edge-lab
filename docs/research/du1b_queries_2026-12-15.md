# DU-1B research query results (2026-12-15)

RESEARCH_ONLY / NO_BET. **Sample-level only.** No edge claimed. v2/v3 not merged.

Source: `...\reports\research_queries.json`

## Executable now (that were expensive on raw JSON trees)

- Counts by competition/sport and unique tickers (v2/v3 separately)
- Settlement/status distributions
- Missing label / model_p counts
- Duplicate observation detection by content hash
- Capture journal status mix + evidence/contract cardinality stats
- Raw meta status/storage_location and byte quantiles
- Body payload kind triage + CAS-hit flags
- Candle ticker coverage and timestamp range

## Sample findings (not population)

- v3: 290 SETTLED_NO, 10 PENDING in 300-row sample; 0 missing model_p; 10 missing labels
- v2: SETTLED_NO 173, SETTLED_YES 126, NONBINARY 1
- Raw meta sample: all `storage_location=archive`, status 200
- Body sample: 30/30 JSON with CAS exact-byte found
- Candles: 80 tickers, 3125 rows; **0** usable spread_close values in this sample
- Journals sample skewed toward DUPLICATE_ATTEMPT (selection limitation)

## Limitations

- `v3 model_p` bucket query errored in recorded run (type coercion); code fixed afterward
- Spread stats unavailable for selected candles
- Observation frequency / time-to-settlement not fully answerable without additional fields/joins
