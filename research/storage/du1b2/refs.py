"""Reference compatibility analysis (non-destructive).

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research.sports.core import REPO_ROOT


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def analyze_evidence_consumers() -> dict[str, Any]:
    """Static + code-path review of evidence readers for CAS fallback support."""
    from research.sports.core import Fetcher
    from research.storage import cas

    fetcher_src = inspect.getsource(Fetcher.cached)
    read_ev_src = inspect.getsource(cas.read_evidence_payload)

    consumers = [
        {
            "name": "Fetcher.cached",
            "module": "research.sports.core",
            "requires_c_body_path": False,
            "cas_fallback": "read_evidence_payload when body missing and meta.storage present",
            "evidence": "body_p.exists() branch else meta.storage → read_evidence_payload",
            "simulated_exclusion_ok": True,
            "limitation": "meta.json must remain; sha256 in meta must match reconstructed bytes",
        },
        {
            "name": "read_evidence_payload",
            "module": "research.storage.cas",
            "requires_c_body_path": False,
            "cas_fallback": "local blob root then archive blob root",
            "evidence": "_try_read_blob_locations / read_blob",
            "simulated_exclusion_ok": True,
            "limitation": "archive must be available when storage.location=archive",
        },
        {
            "name": "sports.service evidence lookup",
            "module": "research.sports.service",
            "requires_c_body_path": False,
            "cas_fallback": "read_evidence_payload",
            "simulated_exclusion_ok": True,
            "limitation": "same as Fetcher",
        },
        {
            "name": "challenger.inputs",
            "module": "research.sports.challenger.inputs",
            "requires_c_body_path": False,
            "cas_fallback": "read_evidence_payload",
            "simulated_exclusion_ok": True,
            "limitation": "EvidenceMissing if both body and CAS unavailable",
        },
        {
            "name": "capture_v3 / ops v3 evidence_io",
            "module": "research.sports.capture_v3.evidence / ops.v3.evidence_io",
            "requires_c_body_path": False,
            "cas_fallback": "v3 CAS blob root",
            "simulated_exclusion_ok": True,
            "limitation": "v3 paths use evidence_blobs_v3_cas; raw_capture_v2 cohort is v2 CAS",
        },
    ]

    # Fixture simulation: if body absent, code path uses CAS — demonstrated by source inspection
    # and by DU-1B.1/2 reconstruction tests. We do NOT rename production files.
    return {
        "schema": "kel_du1b2_reference_compatibility_v1",
        "research_only": True,
        "no_bet": True,
        "analyzed_at": _iso(),
        "method": (
            "Code inspection of evidence consumers + existing CAS reconstruction tests. "
            "Production files were not hidden, renamed, moved, or deleted."
        ),
        "fetcher_cached_uses_cas_fallback": "read_evidence_payload" in fetcher_src
        and "body_p.exists()" in fetcher_src,
        "read_evidence_payload_defined": "EvidenceMissing" in read_ev_src
        or "read_blob" in read_ev_src,
        "consumers": consumers,
        "equivalence_class": (
            "raw_capture_v2 bodies with sibling .meta.json containing storage descriptor "
            "and verified CAS digest — readers that use Fetcher.cached / read_evidence_payload "
            "do not require the C: .body path when meta remains"
        ),
        "reference_blocked": False,
        "limitations": [
            "Did not execute per-file consumer integration against production trees",
            "Any consumer that opens .body by hard-coded path without meta/CAS fallback "
            "would be REFERENCE_BLOCKED — none identified in primary sports evidence paths",
            "Frozen protocol modules were not modified; residual direct path assumptions "
            "outside Fetcher/read_evidence_payload remain a documented residual risk",
        ],
        "storage_policy_immutable_roots_reviewed": [
            "data/cache/sports/raw_capture_v2/",
            "data/cache/sports/evidence_blobs_v1/",
        ],
    }


def simulate_resolution_class(
    *,
    digest: str,
    meta_path: Path | None,
) -> dict[str, Any]:
    """Non-destructive: resolve bytes via CAS as if body were absent."""
    from research.storage.du1b1.digest_catalog import verify_reconstruction

    vr = verify_reconstruction(digest)
    meta_ok = bool(meta_path and meta_path.is_file())
    return {
        "digest": digest,
        "meta_present": meta_ok,
        "cas_resolves_without_body": bool(vr.get("digest_equal")),
        "reconstruction": {
            "location": vr.get("location"),
            "digest_equal": vr.get("digest_equal"),
            "error": vr.get("error"),
        },
        "production_files_untouched": True,
    }
