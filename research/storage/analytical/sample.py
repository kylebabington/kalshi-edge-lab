"""Stratified sample selection for DU-1B conversion candidates.

RESEARCH_ONLY / NO_BET. Read-only selection; does not modify sources.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any, Iterable


def sha256_file(path: Path, *, max_bytes: int | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        remaining = max_bytes
        while True:
            chunk = f.read(1 << 20 if remaining is None else min(1 << 20, remaining))
            if not chunk:
                break
            h.update(chunk)
            if remaining is not None:
                remaining -= len(chunk)
                if remaining <= 0:
                    break
    return h.hexdigest()


def iter_files(
    root: Path,
    *,
    suffixes: Iterable[str] | None = None,
    max_files: int | None = 20000,
    time_budget_s: float | None = 60.0,
) -> list[Path]:
    """Bounded file listing for large trees (e.g. raw_capture_v2)."""
    import time

    if not root.exists():
        return []
    suf = {s.lower() for s in suffixes} if suffixes else None
    out: list[Path] = []
    t0 = time.monotonic()
    for p in root.rglob("*"):
        if time_budget_s is not None and (time.monotonic() - t0) > time_budget_s:
            break
        if max_files is not None and len(out) >= max_files:
            break
        if not p.is_file():
            continue
        if suf is not None:
            name = p.name.lower()
            if not any(name.endswith(s) for s in suf):
                continue
        out.append(p)
    return out


def stratified_sample(
    files: list[Path],
    *,
    max_logical_bytes: int,
    max_files: int | None = None,
    seed: int = 42,
    key_fn=None,
) -> dict[str, Any]:
    """Select a bounded sample with variation across strata (path prefixes).

    Avoids selecting only the smallest files: within each stratum, pick a mix
    of quartiles by size when enough files exist.
    """
    rng = random.Random(seed)
    if not files:
        return {
            "selected": [],
            "logical_bytes": 0,
            "file_count": 0,
            "methodology": "empty",
            "limitations": ["no source files found"],
        }

    sized: list[tuple[Path, int]] = []
    for p in files:
        try:
            sized.append((p, int(p.stat().st_size)))
        except OSError:
            continue

    # Stratum = first two path parts under common parent when possible
    strata: dict[str, list[tuple[Path, int]]] = {}
    for p, sz in sized:
        parts = p.parts
        # Use competition/cluster-ish depth: last 3 parents
        key = "/".join(parts[-4:-1]) if len(parts) >= 4 else str(p.parent)
        if key_fn:
            key = key_fn(p)
        strata.setdefault(key, []).append((p, sz))

    selected: list[Path] = []
    total = 0
    limitations: list[str] = []
    stratum_keys = sorted(strata.keys())
    rng.shuffle(stratum_keys)

    # Round-robin across strata, picking mid/large-biased files
    pointers = {k: 0 for k in stratum_keys}
    prepared: dict[str, list[tuple[Path, int]]] = {}
    for k, items in strata.items():
        items_sorted = sorted(items, key=lambda x: x[1])
        n = len(items_sorted)
        if n <= 4:
            picks = items_sorted[:]
        else:
            # quartiles + random extras
            idxs = {0, n // 4, n // 2, (3 * n) // 4, n - 1}
            picks = [items_sorted[i] for i in sorted(idxs)]
            extras = [x for i, x in enumerate(items_sorted) if i not in idxs]
            rng.shuffle(extras)
            picks.extend(extras)
        rng.shuffle(picks[: max(1, min(3, len(picks)))])  # light shuffle of head
        prepared[k] = picks

    progressed = True
    while progressed:
        progressed = False
        for k in stratum_keys:
            if max_files is not None and len(selected) >= max_files:
                break
            plist = prepared[k]
            idx = pointers[k]
            if idx >= len(plist):
                continue
            p, sz = plist[idx]
            pointers[k] = idx + 1
            if total + sz > max_logical_bytes and selected:
                continue
            if total + sz > max_logical_bytes and not selected:
                # Allow one oversized file only if nothing selected yet and file alone fits policy
                if sz > max_logical_bytes:
                    limitations.append(f"skipped oversized sole candidate {p} ({sz} bytes)")
                    continue
            selected.append(p)
            total += sz
            progressed = True
            if total >= max_logical_bytes:
                break
        if max_files is not None and len(selected) >= max_files:
            break
        if total >= max_logical_bytes:
            break

    if total < max_logical_bytes * 0.1 and sized:
        limitations.append(
            "sample is small relative to class budget; source tree may be sparse or "
            "time/file limits constrained selection"
        )

    return {
        "selected": selected,
        "logical_bytes": total,
        "file_count": len(selected),
        "stratum_count": len(strata),
        "methodology": (
            "stratified round-robin across path prefixes; within stratum prefer "
            "size-quartile representatives then additional files; seed=%d" % seed
        ),
        "limitations": limitations
        + [
            "sample results do not represent the full dataset without supporting evidence",
            f"max_logical_bytes={max_logical_bytes}",
        ],
    }


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
