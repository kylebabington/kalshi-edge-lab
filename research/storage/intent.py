"""Storage operation intents for Kalshi Edge Lab isolation.

Distinguishes read vs write, and small operational writes from bulk writes.
Production root remapping is separate from bulk-write authorization.

RESEARCH_ONLY / NO_BET.
"""

from __future__ import annotations

from enum import Enum


class StorageIntent(str, Enum):
    LEGACY_READ = "legacy_read"
    PROTECTED_EVIDENCE_READ = "protected_evidence_read"
    ANALYTICAL_READ = "analytical_read"
    SMALL_OPERATIONAL_WRITE = "small_operational_write"
    BULK_DATA_WRITE = "bulk_data_write"
    ANALYTICAL_WRITE = "analytical_write"
    TEMPORARY_PROCESSING = "temporary_processing"
    ARCHIVE_WRITE = "archive_write"
    TEST_ARTIFACT_WRITE = "test_artifact_write"
    RECOVERY_WRITE = "recovery_write"  # C:→D: recovery; write exclusively to D:


# Intents that may write bulk or staging bytes and must not silently use C:.
BULK_WRITE_INTENTS = frozenset(
    {
        StorageIntent.BULK_DATA_WRITE,
        StorageIntent.ANALYTICAL_WRITE,
        StorageIntent.TEMPORARY_PROCESSING,
        StorageIntent.ARCHIVE_WRITE,
        StorageIntent.TEST_ARTIFACT_WRITE,
        StorageIntent.RECOVERY_WRITE,
    }
)

READ_INTENTS = frozenset(
    {
        StorageIntent.LEGACY_READ,
        StorageIntent.PROTECTED_EVIDENCE_READ,
        StorageIntent.ANALYTICAL_READ,
    }
)


def is_write_intent(intent: StorageIntent) -> bool:
    return intent not in READ_INTENTS


def is_bulk_write_intent(intent: StorageIntent) -> bool:
    return intent in BULK_WRITE_INTENTS


# Intents that analytical_writes_authorized may unlock (warehouse + pilot scratch only).
ANALYTICAL_AUTHORIZED_INTENTS = frozenset(
    {
        StorageIntent.ANALYTICAL_WRITE,
        StorageIntent.TEMPORARY_PROCESSING,
    }
)


def is_analytical_authorized_intent(intent: StorageIntent) -> bool:
    return intent in ANALYTICAL_AUTHORIZED_INTENTS
