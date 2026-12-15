# DU-0 research opportunity matrix (2026-12-15)

RESEARCH_ONLY / NO_BET. Feasibility from existing artifacts only. No new evaluation runs. No profitable edge is claimed.

## Utilization summary

| Dataset | Used in completed work? | Underutilized? |
|---|---|---|
| Phase 6 / 7 weather artifacts | Phase 6 summary; Oct 21 interim Phase 7 | **Yes** — full window through 2026-12-01 unscored in a final write-up |
| Sports Phase 1/2 journals | Full result docs | Mostly utilized; still useful as baselines |
| Capture v2 scores | Oct 21 review + scoring checks | **Yes** — post-Oct-21 through settle stop |
| Capture v3 scores | Not in published research docs | **Yes** — exploratory only; not confirmatory vs v2 without comparability proof |
| Efficiency observations (Sept 25) | Local CSVs only | Partial — small sample; inventory pages relocated |
| Candles cache | Efficiency + sports market sample | Coverage unknown |
| CLINYC/KNYC pairs | Transfer experimental | Ongoing append; not a market-price study |

## Opportunity matrix

For each: required data, fields, gaps, granularity, existing impl, leakage, validation, compute, raw retention, compact sufficient?

### 1. Market probability calibration

- **Required:** usable inventory + candles + fees + results
- **Available:** Sept 25 `observations.csv` (~3.8k lines), midquote/category summaries; candle files (5,999); fee cache
- **Missing:** `usable_inventory.jsonl` on C:; full inventory only as D: preserve pages; unknown candle coverage
- **Granularity:** hourly candles; horizons 7d–1h before close
- **Existing:** `efficiency_backtest.py`
- **Leakage:** candle `end_period_ts <= target`; fee miss skips market
- **Validation:** event-clustered; sample labels already weak/preliminary
- **Compute:** low–medium if inventory restored on D:
- **Raw retain?** Inventory pages unique on D:. Candles useful but not TIER_1 for all research
- **Compact OK?** Yes for scored observations Parquet
- **Priority:** Medium after inventory access path; blocked for full-universe refresh until DU-1/3

### 2. Efficiency by category

- Same stack; `category_summary.csv` exists (mostly weak/insufficient labels)
- **Priority:** After (1)

### 3. Time-to-settlement

- Fields exist on inventory (`close_time`, `settlement_ts`, `can_close_early`)
- No dedicated study; efficiency uses close_time horizons
- **Priority:** Low–medium; needs inventory

### 4. Sports market behavior

- Strong normalized history + Phase 1/2 + prospective scores
- Oct 21: frozen **worse** than market mid (+0.032 event-equal Brier)
- Fees/slippage **not** in sports metrics
- **Confirmatory vs exploratory:** Phase 1/2 frozen = confirmatory within their protocols. Capture extension = availability/exploratory unless pre-registered
- **v2 vs v3:** Do **not** merge without demonstrating comparability (storage, activation, window rules)
- **Priority:** High for DU-1D close-out of saved scores

### 5. Weather forecast vs market

- Forecast side rich; Phase 6/7 **explicitly no prices**
- Opportunities code can compare later; not a result
- Transfer KNYC→CLINYC still experimental
- **Priority:** Medium after Phase 7 close-out; requires price as-of rules

### 6. Liquidity / spread

- Efficiency has spread, volume terciles; no depth
- Sports: volume_fp; mid not spread-based score
- **Priority:** Low–medium; limited by hourly book

### 7. Microstructure

- Hourly only; ~9% bars with trades (2026-10-08 probe); no tape/book
- **Priority:** Low without new data collection (collection not justified by free space alone)

### 8. Volatility / price movement

- Candle OHLC present; no vol features built
- **Priority:** Low

### 9. Historical vs prospective validation

- Weather: Phase 6 historical vs Phase 7 prospective — **highest value unfinished research**
- Sports: Phase 2 EVAL reuses inspected year; capture v2 is pilot
- Report missing observations, settlements, coverage, selection bias, protocol deviations in close-outs
- **Priority:** Highest — DU-1C then DU-1D

### 10. Execution / transaction costs

- Efficiency: 1-contract taker fees both sides
- Sports: explicitly excluded
- Depth unavailable → no realistic queue position
- **Priority:** Medium for efficiency path; label limitations clearly

## Ranked research priorities (DU-0)

1. **Phase 7 close-out** (DU-1C) — frozen protocol; artifacts through Dec 1–2; read-heavy; parallel-safe if no bulk C: writes
2. **Sports prospective close-out** (DU-1D) — v2 confirmatory pilot metrics; v3 exploratory separately; no naive merge
3. Inventory/candle coverage audit → only then broader calibration (DU-3/4)
4. Weather-vs-price and fee-aware sports — later, after warehouse extracts

## Parallelism rule

Research may proceed alongside isolation in later milestones when **demonstrably read-heavy**, bounded temp on D:, and not threatening reserves or protected pins. DU-0 itself performs no research evaluation beyond artifact inspection.
