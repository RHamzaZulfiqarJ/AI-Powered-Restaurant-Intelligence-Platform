"""Table states (FR-05, improvements I-03/I-04).

Defined in Phase 1 so ground truth can be labelled and scored before the state
machine itself exists (Module 2.7).
"""

from __future__ import annotations

from enum import StrEnum


class TableState(StrEnum):
    EMPTY = "empty"
    OCCUPIED = "occupied"
    AWAY = "away"  # session active, guests briefly not seated (I-03)
    NEEDS_CLEANING = "needs_cleaning"  # guests left, table not yet cleared (I-04)
    UNKNOWN = "unknown"  # not observable (occlusion, camera offline)
    NEEDS_VERIFICATION = "needs_verification"  # conflicting evidence


#: A dining session is in progress: the table is not available to new guests.
SESSION_STATES = frozenset({TableState.OCCUPIED, TableState.AWAY})
#: No guests at the table.
NO_SESSION_STATES = frozenset({TableState.EMPTY, TableState.NEEDS_CLEANING})
#: The system declines to decide.
UNDECIDED_STATES = frozenset({TableState.UNKNOWN, TableState.NEEDS_VERIFICATION})
