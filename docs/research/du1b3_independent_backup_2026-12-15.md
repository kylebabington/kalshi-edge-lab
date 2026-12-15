# DU-1B.3A/B Bounded Independent Backup on C: (2026-12-15)

RESEARCH_ONLY / NO_BET. Overall: **PASS**.

**Confirmed: no source body was deleted, moved, renamed, rewritten, or compacted. No CAS or archive object was modified. No collector was restarted. No retirement authorization was enabled. No source retirement was executed.**

## Operator decision

The operator selected a compressed independent backup on C: for the technically verified DU-1B.2 retirement cohort instead of purchasing additional storage or accepting single-volume evidence-loss risk. This is a **narrow exception** to the D:-only bulk-storage architecture.

## C: exception scope

| Item | Value |
|---|---|
| Token | `AUTHORIZE_DU1B3_BOUNDED_RECOVERY` (invocation-scoped only) |
| Root | `C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z` |
| Cohort | `du1b2_priority_target_20gib` |
| Ceiling | 3 GiB allocated under recovery namespace |
| Actual allocated | **1,849,553,616 bytes (~1.72 GiB)** |
| Peak allocated | **1,849,547,273 bytes** |
| Does not authorize | collectors, general C: bulk writes, CAS mutation, retirement |

Historical `portable_backup.create_backup` still refuses staging on C: when the archive is elsewhere (regression verified).

## Physical independence

**Status: VERIFIED**

| Volume | Disk # | Bus | Model / serial |
|---|---|---|---|
| C: | 0 | NVMe | PC801 NVMe SK hynix 512GB |
| D: | 1 | USB | Maxone USB 3.0 / DE202412121A3C |

Protects against individual drive failure. Does **not** protect against theft, fire, ransomware, simultaneous device failure, or loss of the entire computer.

## Package schema and location

- Schema: `kel_du1b3_bounded_recovery_v1`
- Package root: `C:\KalshiRecovery\du1b2_priority_20gib\20261215T221912Z`
- Warehouse reports: `D:\kalshi-edge-lab-data\warehouse\du1b3_backup\20261215T221912Z\`
- Manifest SHA-256: `291fb075c591f7e4abb842f3c4f6552d6b6948198d3a95e1165224463e4120a5`

| Package | Role | Bytes | SHA-256 |
|---|---|---|---|
| `volume-0001.tar` | cas | 1,164,707,840 | `5cd2ee5f7cc9d7eb6ed4590b58947ca5fc67fd4a671b199e9628a851b4e2067a` |
| `volume-0002.tar` | cas | 357,529,600 | `5f52863e3674d4adbd308e4a5c32974bc191eed08a9ee51164c8e82906282ef2` |
| `volume-0003.tar` | metadata | 163,665,920 | `a5197e7439bf2403131c62e974caee79ae616a70a8d76d67b6b0ca3c39d038de` |

Membership: `membership_index.jsonl` (65,889 rows). Sealed cohort manifests copied under `cohort_manifests/`.

## Cohort manifests

| Manifest | SHA-256 | Bodies | Allocated |
|---|---|---|---|
| `du1b2_seed_initial` | `55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b` | 1,234 | 537,540,715 |
| `du1b2_priority_target_20gib` | `efe279859067cd692aeb36e848574aeaf2eb304a4ec6d7f269e6c047051d9b64` | 112,389 | 24,165,365,309 |

## Verification

| Check | Result |
|---|---|
| Package checksums / completion markers | OK |
| Unique digests in package | 65,889 |
| Logical reconstruction from package only | **65,889 / 65,889** |
| Missing / corrupt | **0** |
| Source mapping rows (sealed priority manifest) | **112,389** |
| D: CAS fallback during verify | **refused / not used** |
| Bounded sample restoration (D: scratch) | 7/7 OK |

## Recovery procedure (if D: CAS lost after C: body retirement)

1. Keep this package intact on C: (or a verified copy on another independent device).
2. Initialize a replacement evidence store on a new volume (do not overwrite a live authoritative archive without a separate plan).
3. Extract `cas/sha256/...` members from `packages/volume-*.tar` into the new store layout.
4. Restore sealed manifests + `membership_index.jsonl` for source→digest maps and package membership.
5. Verify logical SHA-256 for every required digest from package bytes only.
6. Point evidence readers at the replacement store; confirm capture receipts / sealed mappings resolve.

External dependencies still required for **full research replay** (not claimed here): frozen code/protocols, predictions, normalized history, weather Phase 7. Those remain separately protected.

## Seed / cohort readiness

- Seed: **`READY_FOR_SEPARATE_OPERATOR_RETIREMENT_AUTHORIZATION`**
  - Remaining: exact-manifest operator authorization; `authorized_to_delete_bodies_now` stays false until then.
- Full priority cohort: **`TECHNICALLY_BACKED_UP_PENDING_SEED_RETIREMENT_AND_AUTHORIZATION`**
  - Policy blockers: seed retirement demo must succeed first; no automatic cohort authorization.

Retirement authorization remains **false**. DU-1B.3C not started.

## Storage projections

| Metric | Bytes |
|---|---|
| C: free before (first create start / preflight ≈) | 89,130,926,080 |
| C: free after backup | 86,034,731,008 |
| D: free before | 170,497,802,240 |
| D: free after | 170,489,413,632 |
| Backup allocated | 1,849,553,616 |
| Gross seed C: recovery | 537,540,715 |
| Gross full priority C: recovery | 24,165,365,309 |
| Projected C: free after seed retirement | ≈ 86,572,271,723 (~80.6 GiB) |
| Projected C: free after full priority retirement | ≈ 110,200,096,317 (~102.6 GiB) |
| Margin above 100 GiB after full | ≈ 2.63 GiB |
| Permanent package footprint | 1,849,553,616 |

Net C: free after full retirement uses **post-backup** free space + retired allocated bytes (backup not subtracted twice).

## Tests

- `tests/test_storage_du1b3.py`: 15 passed
- Focused storage suite (du1b3/du1b2/du1b1 + backup/isolation/cas filters): 40 passed, 30 deselected
- Historical C: staging safeguard: still refuses

## Implementation map

| Path | Role |
|---|---|
| `research/storage/du1b3/` | physical independence, auth, package, verify, readiness |
| `research/storage/du1b3_backup.py` | CLI |
| `docs/research/storage_policy_v1.md` | narrow exception documentation |

## Next step

Operator separately authorizes **DU-1B.3C seed retirement** against sealed manifest SHA-256 `55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b` only. Do not generate or execute a production deletion command until that authorization is explicit.
