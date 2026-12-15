"""DU-1B.3 bounded independent recovery package on C:.

Narrow operator-approved exception to D:-only bulk storage. Does not authorize
source retirement, collector execution, or general C: bulk writes.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

AUTH_TOKEN = "AUTHORIZE_DU1B3_BOUNDED_RECOVERY"
PACKAGE_SCHEMA = "kel_du1b3_bounded_recovery_v1"
PACKAGE_VOLUME_SCHEMA = "kel_du1b3_recovery_package_v1"
SCOPE_SCHEMA = "kel_du1b3_recovery_scope_v1"
MAX_PACKAGE_BYTES = 3 * 1024**3
C_OPERATING_RESERVE = 75 * 1024**3
D_RESERVE = 50 * 1024**3
EXPECTED_SEED_MANIFEST_SHA256 = (
    "55e11d5968d750cda249c8505736a04df537aaeb31933c1b21f8aefbf9f5253b"
)
EXPECTED_PRIORITY_MANIFEST_SHA256 = (
    "efe279859067cd692aeb36e848574aeaf2eb304a4ec6d7f269e6c047051d9b64"
)
EXPECTED_D_SERIAL = 2755209020
DEFAULT_RECOVERY_ROOT = r"C:\KalshiRecovery\du1b2_priority_20gib"
DU1B2_ARTIFACT_ROOT = (
    r"D:\kalshi-edge-lab-data\warehouse\du1b2_readiness\20261215T190548Z"
)

__all__ = [
    "AUTH_TOKEN",
    "PACKAGE_SCHEMA",
    "MAX_PACKAGE_BYTES",
    "C_OPERATING_RESERVE",
    "D_RESERVE",
    "EXPECTED_SEED_MANIFEST_SHA256",
    "EXPECTED_PRIORITY_MANIFEST_SHA256",
    "EXPECTED_D_SERIAL",
    "DEFAULT_RECOVERY_ROOT",
    "DU1B2_ARTIFACT_ROOT",
]
