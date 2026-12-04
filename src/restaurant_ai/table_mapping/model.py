"""Camera layout: tables, seats, tabletops and zones for one camera view (Module 2.1).

One file per camera (``config/layouts/<camera_id>.json``). A layout is drawn on a
reference frame of that camera; all geometry is normalised to [0, 1] (see
:mod:`geometry`). Validation is strict because a wrong layout silently produces wrong
occupancy for as long as it is deployed:

* ids unique across tables, seats and zones; seats belong to exactly one table
* every polygon valid (≥ 3 points, inside the image, not self-intersecting)
* seat zones of different seats may not overlap by more than ``MAX_SEAT_OVERLAP``
  (otherwise one person could match two seats equally well)

Softer problems (a seat far from its table, a tabletop outside the table area) are
reported by :meth:`CameraLayout.warnings` instead of being rejected.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WithJsonSchema,
    model_validator,
)

from restaurant_ai.table_mapping.geometry import Polygon

MAX_SEAT_OVERLAP = 0.3  # of the smaller seat zone
SEAT_TABLE_MAX_DISTANCE = 0.05  # gap between seat and table outlines; larger is suspicious

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$"


def _to_polygon(value: object) -> Polygon:
    if isinstance(value, Polygon):
        return value
    if not isinstance(value, list | tuple):
        raise ValueError("polygon must be a list of [x, y] points")
    return Polygon(value)


PolygonField = Annotated[
    Polygon,
    BeforeValidator(_to_polygon),
    PlainSerializer(lambda p: p.as_list(), return_type=list),
    WithJsonSchema(
        {
            "type": "array",
            "minItems": 3,
            "items": {
                "type": "array",
                "prefixItems": [
                    {"type": "number", "minimum": 0, "maximum": 1},
                    {"type": "number", "minimum": 0, "maximum": 1},
                ],
                "minItems": 2,
                "maxItems": 2,
            },
            "description": "Polygon in normalised image coordinates [[x, y], ...]",
        }
    ),
]


class SeatType(StrEnum):
    CHAIR = "chair"
    BOOTH = "booth"  # bench / banquette place
    STOOL = "stool"  # bar or high stool
    SOFA = "sofa"
    HIGH_CHAIR = "high_chair"


class ZoneKind(StrEnum):
    STAFF_ONLY = "staff_only"  # behind the bar, kitchen door, service station (I-05)
    WALKWAY = "walkway"  # passage: people here are passing, never seated customers
    IGNORE = "ignore"  # windows, mirrors, screens, outside — detections here are dropped


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)


class Seat(_Model):
    id: str = Field(pattern=ID_PATTERN)
    type: SeatType = SeatType.CHAIR
    polygon: PolygonField = Field(description="Where a seated person's anchor point falls")


class Table(_Model):
    id: str = Field(pattern=ID_PATTERN)
    label: str = ""
    group: str | None = Field(default=None, description="Joinable tables share a group")
    polygon: PolygonField = Field(description="Table area (surface plus a margin)")
    tabletop: PolygonField | None = Field(
        default=None, description="Visible tabletop surface, for left-object analysis (2.9)"
    )
    seats: tuple[Seat, ...] = Field(min_length=1)
    capacity: int | None = Field(
        default=None, ge=1, description="People the table seats; default = number of seats"
    )

    @property
    def effective_capacity(self) -> int:
        return self.capacity if self.capacity is not None else len(self.seats)


class Zone(_Model):
    id: str = Field(pattern=ID_PATTERN)
    kind: ZoneKind
    label: str = ""
    polygon: PolygonField


class ReferenceFrame(_Model):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    source: str = Field(description="Where the reference frame came from, e.g. clip#frame=168")


class CameraLayout(_Model):
    version: int = Field(default=1, ge=1, le=1)
    camera_id: str = Field(pattern=ID_PATTERN)
    reference: ReferenceFrame
    created_at: datetime | None = None
    author: str = ""
    notes: str = ""
    tables: tuple[Table, ...] = ()
    zones: tuple[Zone, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [t.id for t in self.tables] + [s.id for t in self.tables for s in t.seats]
        ids += [z.id for z in self.zones]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate ids in layout: {duplicates}")
        seats = [s for t in self.tables for s in t.seats]
        for i, a in enumerate(seats):
            for b in seats[i + 1 :]:
                overlap = a.polygon.overlap_fraction(b.polygon)
                if overlap > MAX_SEAT_OVERLAP:
                    raise ValueError(
                        f"seats {a.id} and {b.id} overlap by {overlap:.0%} "
                        f"(max {MAX_SEAT_OVERLAP:.0%}); one person could match both"
                    )
        return self

    # ------------------------------------------------------------------ queries

    @property
    def capacity(self) -> int:
        """Seats in view (sum of table capacities): the derived capacity for Module 1.6."""
        return sum(t.effective_capacity for t in self.tables)

    def table(self, table_id: str) -> Table:
        for t in self.tables:
            if t.id == table_id:
                return t
        raise KeyError(table_id)

    def seat_owner(self) -> dict[str, str]:
        """seat id -> table id."""
        return {s.id: t.id for t in self.tables for s in t.seats}

    def zones_at(self, x: float, y: float) -> list[Zone]:
        return [z for z in self.zones if z.polygon.contains(x, y)]

    def content_hash(self) -> str:
        """SHA-256 of the canonical layout content (excluding metadata such as notes).

        Stored with occupancy events and sessions so history can always be tied to
        the exact layout that produced it (plan: "config version hash").
        """
        content: dict[str, Any] = self.model_dump(
            mode="json", include={"version", "camera_id", "reference", "tables", "zones"}
        )
        content["reference"].pop("source", None)
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def warnings(self) -> list[str]:
        """Plausibility problems that do not make the layout invalid."""
        out: list[str] = []
        for t in self.tables:
            for s in t.seats:
                d = t.polygon.distance_to(s.polygon)
                if d > SEAT_TABLE_MAX_DISTANCE:
                    out.append(f"seat {s.id} is far from its table {t.id} ({d:.3f})")
            if t.tabletop is not None and t.polygon.overlap_fraction(t.tabletop) < 0.8:
                out.append(f"tabletop of {t.id} lies mostly outside the table area")
            if t.capacity is not None and t.capacity < len(t.seats):
                out.append(f"table {t.id}: capacity {t.capacity} < {len(t.seats)} seats drawn")
        for z in self.zones:
            for t in self.tables:
                for s in t.seats:
                    if (
                        z.kind is not ZoneKind.WALKWAY
                        and z.polygon.overlap_fraction(s.polygon) > 0.5
                    ):
                        out.append(f"seat {s.id} lies inside {z.kind.value} zone {z.id}")
        return out
