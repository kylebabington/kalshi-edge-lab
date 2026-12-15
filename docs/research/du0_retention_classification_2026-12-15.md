# DU-0 retention classification and preservation tiers (2026-12-15)

RESEARCH_ONLY / NO_BET. Classification only. **No deletion authorized or executed.** Existing cleanup/retirement gates remain in force.

## Preservation tiers

| Tier | Meaning | Typical backup need | Eligible for raw retirement after? |
|---|---|---|---|
| **TIER_1_EXACT_EVIDENCE** | Original bytes required for frozen-protocol replay or integrity (sha256 pins) | Independent copy of **unique** exact bytes | Only if another exact-byte copy verified off failure domain, or protocol retired |
| **TIER_2_LOSSLESS_INFORMATION** | All research-relevant fields recoverable bit-identical at field level (e.g. normalized JSON ↔ Parquet with documented schema) | Protect the **lossless representation** + provenance | Raw may retire after validated lossless extract + policy approval |
| **TIER_3_RESEARCH_VALUE** | Analytical sufficiency (aggregates, scores, calibrated tables); some raw detail intentionally dropped | Protect research tables + manifests | Raw/lossy sources may retire after explicit approval of accepted loss |

Do **not** auto-mark every raw API body as permanent TIER_1. Ask: does a frozen pin or unresolved integrity dependency require those exact bytes?

Distinguish:

- **Original-byte reproducibility** (TIER_1)
- **Lossless informational equivalence** (TIER_2)
- **Analytical equivalence** (TIER_3 with declared loss)
- **Explicitly approved lossy reduction** (operator-approved)

## Lifecycle class × tier map

| Storage class | Lifecycle class(es) | Tier | Evidence / blockers |
|---|---|---|---|
| Frozen protocols / hypotheses / code pins | PERMANENT_CORE, PROTECTED_RESEARCH | TIER_1 (docs may be portable-hash) | Never modify |
| Phase 7 records/receipts/evidence/scores/pools | PROTECTED_RESEARCH | TIER_1 for pinned evidence & pools; scores TIER_2/1 mix | Protocol write-once |
| Sports normalized / crosswalk / prediction journals | PROTECTED_RESEARCH | TIER_2 (structured); pins may require exact JSON bytes → treat as TIER_1 until proven | Phase 1/2 pins |
| Capture v2/v3 accepted records | PROTECTED_RESEARCH, ACTIVE_PROCESSING | TIER_2 JSON; evidence hashes → linked TIER_1 bodies/CAS | Replay needs evidence resolution |
| Capture scores (v2/v3) | PROTECTED_RESEARCH | **TIER_3** primary research value; keep until warehouse validated | Settlement-joined |
| CAS blobs (unique digests still referenced) | PERMANENT_CORE until unreferenced | TIER_1 while referenced by unsettled integrity needs | Same-volume archive ≠ backup |
| raw_capture_v2 `.body` when digest in CAS+archive verified | REDUNDANT physical; still PROTECTED until retirement auth | TIER_1 satisfied by CAS if readers resolve | `authorized_to_delete_bodies_now: false` |
| D: empty raw_capture_v2 skeleton | REDUNDANT / UNKNOWN junk dirs | N/A | Not evidence; cleanup only after approval that dirs empty |
| HTTP caches (candles, weather runs, sports raw/) | REBUILDABLE **only if** source still public **and** not pinned | TIER_3 / disposable | Do **not** call Kalshi historical candles freely rebuildable |
| Inventory pages on D: preserve | PERMANENT_CORE for now (sole copy) | TIER_2 JSON pages | C: copy deleted 2026-11-11 |
| `data/results/` dumps | DERIVABLE / GENERATED | TIER_3 | Regenerable if inputs exist |
| Efficiency Sept 25 CSVs | DERIVABLE | TIER_3 | Small; keep until warehouse |
| Explorer/activity caches | REBUILDABLE / EXPIRABLE_AFTER_VALIDATION | TIER_3 | Low research pin |
| NTFS/watcher logs on D: | APPEND ops | TIER_3 | Keep for audit |

## Class-specific backup and retirement evaluation (future policy; not executed)

| Category | Independent backup of original bytes? | Future retirement posture |
|---|---|---|
| Unique irreplaceable evidence (unpinned CAS gap, sole inventory pages, unrestorable windows) | **Yes — explicit** | Do not retire |
| Verified physical duplicates (same digest local+archive, same volume) | Backup the **digest set** once off-volume; duplicates are not extra safety | May retire extras after Mode A/B + off-volume copy |
| Losslessly converted datasets | Backup TIER_2 artifact + provenance | Raw eligible after DU-2B validation + auth |
| Rebuildable caches | No | Cleanup under existing dry-run policy |
| Reproducible derived artifacts | Backup optional; code+inputs suffice | Safe to delete regenerable reports |
| Explicit low-value lossy approval | N/A | Only with named operator approval |

Same-volume copies are **never** independent backups.

Opportunity: protecting a smaller analytical representation (scores + provenance Parquet) can be safer and cheaper than keeping multiple large raw trees forever — after validation.

## What cannot be removed now

- Anything under current immutable policy prefixes
- Bodies while `authorized_to_delete_bodies_now` is false
- Phase 7 / frozen sports pins
- Sole inventory preserve on D:
- Any path still required for unresolved integrity

Authorized reclaim today: **0 GiB**.
