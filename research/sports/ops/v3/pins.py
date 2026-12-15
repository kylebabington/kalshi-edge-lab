"""Pin checks before every v3 ops capture. Library + ops manifests must hold."""

from __future__ import annotations

from . import config as C
from .manifest import verify_library_protocol, verify_ops_manifest


def check() -> list[str]:
    """Return problems (empty if ok). Refuses unexpected activation or hash drift."""
    problems: list[str] = []
    problems.extend(verify_library_protocol())
    problems.extend(verify_ops_manifest())
    if C.PROTOCOL != "sports_phase2_capture_v3_cas":
        problems.append(f"unexpected ops protocol {C.PROTOCOL}")
    # activated stays false for both candidates; never flip in production.
    try:
        from research.sports.ops.v3 import ACTIVATED
        if ACTIVATED is not False:
            problems.append("ops package ACTIVATED unexpectedly true")
    except Exception as exc:  # noqa: BLE001 — pin check must report import failures
        problems.append(f"ops package import failed: {exc}")
    return problems
