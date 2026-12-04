"""Occupancy: people counting (Phase 1) and, later, table/seat occupancy (Phase 2)."""

from restaurant_ai.occupancy.counting import (
    CountEstimate,
    CountingConfig,
    CountSmoother,
    count_people,
    load_counting_config,
)

__all__ = [
    "CountEstimate",
    "CountSmoother",
    "CountingConfig",
    "count_people",
    "load_counting_config",
]
