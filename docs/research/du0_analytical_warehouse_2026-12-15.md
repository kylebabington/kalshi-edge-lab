# DU-0 proposed analytical warehouse architecture (2026-12-15)

RESEARCH_ONLY / NO_BET. Design only. No DuckDB/Parquet installed or written in DU-0.

## Goals

Efficient queries, compressed columnar storage, partitioning, incremental features, point-in-time correctness, settlement joins, reproducibility, provenance, quality checks, storage budgets, dependency-aware retention, auditable reclamation — on a **16 GB RAM Windows** host with tight C: and external D:.

## Minimum change principle

- Keep JSON/CAS as system of record until a partition is validated.
- Add **one** derived warehouse on D:; do not duplicate collectors.
- Prefer **DuckDB + Parquet** as the first new dependency (single engine for scan/spill/SQL). Polars/pandas not required initially.
- Reuse `research/storage` admission, policy classification, CAS digests, and manifests.

## Root layout (future)

```text
D:\kalshi-edge-lab-data\
  warehouse\
    parquet\<dataset>\dt=YYYY-MM-DD\...
    duckdb\kel_research.duckdb          # optional catalog; may be file-per-domain
    spill\                               # DuckDB temp
    staging\                             # in-progress partitions
    manifests\                           # provenance JSON
    scratch\                             # project TEMP for converters
```

C: never holds warehouse, spill, staging, or large manifests.

## Legacy read / active write

Converters **read** legacy C: (or D:) sources in place. They **write** only under D: warehouse roots. No intermediate full-size raw mirror on D: unless TIER_1 exact-byte preservation requires it.

## Preferred conversion workflow (DU-2+)

1. Read bounded source partition from C: (or verified D:).
2. Write compact analytical representation to D: staging.
3. Validate information preservation + provenance.
4. Verify research dependencies / replay needs for that class.
5. Analytical verification (row counts, joins, PIT).
6. Evaluate backup needs for the **tier** of the output.
7. Separate operator authorization for source retirement.
8. Retire only the approved partition.
9. Measure **C: reclaimed** and **combined physical reclaimed** separately.

Compare against: verified raw relocation; temporary retain on C:.

## Direct conversion feasibility

| Class | Direct C→D convert without full raw mirror? | Notes |
|---|---|---|
| Capture scores JSON | **Yes — preferred** | Already structured; high TIER_3 value |
| Capture records (candidates) | Yes | Large JSON; schema extract |
| Normalized events/contracts | Yes with care | May be TIER_1 JSON bytes if pinned — check pins first |
| raw_capture_v2 bodies | Convert **metadata + extracted fields** to Parquet; bodies stay until TIER_1 deps clear | Do not assume Parquet ≪ gzip CAS |
| Candles | Yes | Small now (78 MiB) |
| Efficiency observations | Yes | Already CSV |
| Phase 7 | Small; keep exact pins; optional score extract | |

## Point-in-time and settlement

- Every fact table carries `as_of` / `prediction_as_of` / candle `end_period_ts` / evidence `received_at` as applicable.
- Settlement is a **separate** table; join at query time with documented rules (binary only, voids excluded, etc.).
- Reject lookahead: same guards as `research/prices.py` and sports feature `available_at`.

## DU-2A benchmark acceptance criteria (mandatory)

Use **representative samples from the largest eligible classes** (at least: capture scores, a raw_capture_v2 meta/body sample, normalized slice).

Report:

| Metric | Required |
|---|---|
| Source logical + allocated bytes | Yes |
| Output logical + allocated bytes | Yes |
| **Actual** compression ratio | Measured; do not assume Parquet &lt; gzip CAS |
| Record counts | Yes |
| Schema / field coverage | Yes |
| Null vs missing-field preservation | Yes |
| Timestamp semantics / precision | Yes |
| Numeric precision | Yes |
| Record multiplicity | Yes |
| Duplicate handling | Yes |
| Point-in-time correctness | Yes |
| Settlement join correctness | Yes |
| Deterministic query equivalence | Yes |
| Source→output provenance | Yes |
| Peak RAM | Yes (limit explicit; ≤ machine headroom) |
| Peak C: and D: temporary consumption | Yes; C: temp must be ~0 for bulk |
| Processing time | Yes |
| Query performance | Yes |
| Known information loss | Explicit |
| Research/replay capabilities preserved or lost | Explicit |
| Storage + memory admission requirements for the job | Preflight constants |

Partition-by-partition: memory limit, temp-disk limit, preflight + runtime free-space checks, interruptible, resumable, verify-before-publish, no uncontrolled duplication.

## Safeguards (design; not implemented in DU-0)

- Project-scoped TEMP pointing at D: scratch
- DuckDB `memory_limit` + `temp_directory` on D:
- Concurrent op reservations
- Runtime reserve monitoring (C: and D:)
- D: volume identity + junction validation
- No silent fallback to Windows TEMP or C: data paths
- Account for pagefile growth under memory pressure (monitor; do not change Windows pagefile)

## Storage budgets

Warehouse growth counts toward **combined ≤150 GiB** Kalshi target. Extracts that do not enable retirement of larger sources are a net loss — DU-2B must show a path to combined reduction.
