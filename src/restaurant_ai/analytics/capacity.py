"""Capacity readout: current occupancy against configured capacity (Module 1.6).

A pure function of (count, capacity). Over-capacity is **flagged, never clipped**:
``percent`` can exceed 100 and ``over_by`` says by how many people. A missing
capacity yields an explicit ``UNKNOWN`` readout instead of an exception, so a
misconfigured site keeps counting while the problem is visible.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from restaurant_ai.core.venue import CapacitySettings
    from restaurant_ai.table_mapping.model import CameraLayout


class CapacityStatus(StrEnum):
    UNKNOWN = "unknown"  # no capacity configured
    AVAILABLE = "available"
    NEAR_FULL = "near_full"  # percent >= near_full_percent, below capacity
    FULL = "full"  # count == capacity
    OVER_CAPACITY = "over_capacity"  # count > capacity — flagged for verification


@dataclass(frozen=True, slots=True)
class CapacityReadout:
    count: int
    capacity: int | None
    available: int | None  # free places, never negative
    over_by: int  # people above capacity (0 if within)
    percent: float | None  # count / capacity * 100, not clipped
    status: CapacityStatus

    def as_dict(self) -> dict[str, object]:
        return {
            "count": self.count,
            "capacity": self.capacity,
            "available": self.available,
            "over_by": self.over_by,
            "percent": None if self.percent is None else round(self.percent, 1),
            "status": self.status.value,
        }


def capacity_readout(
    count: int, capacity: int | None, *, near_full_percent: float = 90.0
) -> CapacityReadout:
    """Occupancy readout for ``count`` people against ``capacity`` (``None`` = unknown)."""
    if count < 0:
        raise ValueError(f"count must be >= 0, got {count}")
    if capacity is not None and capacity <= 0:
        raise ValueError(f"capacity must be > 0, got {capacity}")
    if not 0 < near_full_percent <= 100:
        raise ValueError(f"near_full_percent must be in (0, 100], got {near_full_percent}")
    if capacity is None:
        return CapacityReadout(count, None, None, 0, None, CapacityStatus.UNKNOWN)

    percent = count / capacity * 100
    if count > capacity:
        status = CapacityStatus.OVER_CAPACITY
    elif count == capacity:
        status = CapacityStatus.FULL
    elif percent >= near_full_percent:
        status = CapacityStatus.NEAR_FULL
    else:
        status = CapacityStatus.AVAILABLE
    return CapacityReadout(
        count=count,
        capacity=capacity,
        available=max(0, capacity - count),
        over_by=max(0, count - capacity),
        percent=percent,
        status=status,
    )


class CapacitySource(StrEnum):
    OVERRIDE = "override"  # command line / API
    SETTINGS_CAMERA = "settings.per_camera"
    SETTINGS_VENUE = "settings.max_people"
    LAYOUT = "layout"  # sum of table capacities in the camera layout (Module 2.1)
    NONE = "none"


def resolve_capacity(
    camera_id: str,
    settings: CapacitySettings,
    layout: CameraLayout | None = None,
    override: int | None = None,
) -> tuple[int | None, CapacitySource]:
    """Capacity of the area a camera sees and where it came from.

    Precedence: explicit override > per-camera setting > venue setting > the camera's
    table layout > unknown. Nothing is assumed: a venue that maps its tables needs no
    separate capacity figure, one that does neither gets an ``unknown`` readout.
    """
    if override is not None:
        if override <= 0:
            raise ValueError(f"capacity override must be > 0, got {override}")
        return override, CapacitySource.OVERRIDE
    if camera_id in settings.per_camera:
        return settings.per_camera[camera_id], CapacitySource.SETTINGS_CAMERA
    if settings.max_people is not None:
        return settings.max_people, CapacitySource.SETTINGS_VENUE
    if layout is not None and layout.tables:
        return layout.capacity, CapacitySource.LAYOUT
    return None, CapacitySource.NONE
