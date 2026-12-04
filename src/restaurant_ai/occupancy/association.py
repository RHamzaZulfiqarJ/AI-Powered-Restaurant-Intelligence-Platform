"""Seat association and people per table (Module 2.6, improvements I-01, I-02).

**Seated** (adapted from the plan after measuring Modules 2.4 and 2.5):
eligible (Module 2.5: not standing, not moving, not staff, not in a walkway or
ignore zone) AND at the same place for at least ``seated_dwell_seconds`` (counted from
arriving there, the 2.3 settling time included) AND within
``seat_tolerance`` of a seat. The plan's "Sitting" condition is applied as a veto
only (posture standing excludes, in 2.5): with the legs under the table, posture
is Unknown for most seated customers, so requiring "Sitting" would miss them.

**Assignment.** Every seated person is matched to at most one seat and every seat
to at most one person, minimising the total cost (Hungarian algorithm, I-02):

    cost = distance from the anchor to the seat outline (0 inside)
           + centroid_weight * distance to the seat centre

in **box heights** of the person, so the tolerance holds at any camera distance.
Seats further than ``seat_tolerance`` are not allowed. A seated person with no
allowed seat (or whose seats are all taken) stays **unassigned**: counted for the
room, not for a table. A person whose best seats at two *different* tables cost
almost the same (within ``ambiguity_margin``) is **ambiguous**: assigned, flagged.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.optimize import linear_sum_assignment
from shapely.geometry import Point
from shapely.geometry import Polygon as ShapelyPolygon

from restaurant_ai.core.paths import config_dir
from restaurant_ai.occupancy.anchor import AnchorSource
from restaurant_ai.table_mapping.model import CameraLayout, SeatType

_INFEASIBLE = 1e6


class AnchorPolicy(StrEnum):
    HIPS_THEN_BOX = "hips_then_box"
    BOX = "box"


class AssociationConfig(BaseModel):
    """Contents of ``config/association.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    seated_dwell_seconds: float = Field(
        default=3.0, ge=0, description="Stationary time before an eligible person counts as seated"
    )
    seat_tolerance: float = Field(
        default=0.25, ge=0, description="Max distance to a seat outline, in box heights"
    )
    centroid_weight: float = Field(default=0.1, ge=0, le=1)
    ambiguity_margin: float = Field(
        default=0.1, ge=0, description="Cost difference (box heights) below which two tables tie"
    )
    anchor: AnchorPolicy = AnchorPolicy.HIPS_THEN_BOX
    notes: str = ""


def load_association_config(path: Path | None = None) -> AssociationConfig:
    path = path or config_dir() / "association.json"
    return AssociationConfig.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True, slots=True)
class SeatCandidate:
    """One seated person offered to the assignment."""

    track_id: int
    position: tuple[float, float]  # anchor, normalised
    box_height: float  # normalised (fraction of the image height)
    anchor_source: AnchorSource


@dataclass(frozen=True, slots=True)
class SeatAssignment:
    track_id: int
    seat_id: str
    table_id: str
    seat_type: SeatType
    cost: float  # box heights
    ambiguous: bool  # a seat at another table was almost as close


@dataclass(frozen=True, slots=True)
class TableCount:
    table_id: str
    seated: int
    capacity: int
    ambiguous: int  # seated people at this table flagged ambiguous

    @property
    def over_capacity(self) -> bool:
        return self.seated > self.capacity


@dataclass(frozen=True, slots=True)
class AssociationResult:
    assignments: tuple[SeatAssignment, ...]
    unassigned: tuple[int, ...]  # seated track ids without a seat
    tables: dict[str, TableCount]

    def seat_of(self, track_id: int) -> SeatAssignment | None:
        return next((a for a in self.assignments if a.track_id == track_id), None)


class SeatAssigner:
    def __init__(self, config: AssociationConfig, layout: CameraLayout, aspect: float) -> None:
        """``aspect`` = image width / height: distances are measured in true proportions."""
        self.config = config
        self.layout = layout
        self.aspect = aspect
        self.seats = [(s, t) for t in layout.tables for s in t.seats]
        # Outlines in true proportions (x stretched by the aspect ratio), so a distance
        # is in units of image height whatever its direction.
        self._outlines = [
            ShapelyPolygon([(x * aspect, y) for x, y in s.polygon.shape.exterior.coords])
            for s, _ in self.seats
        ]
        self._centres = [o.centroid for o in self._outlines]

    def costs(self, people: Sequence[SeatCandidate]) -> np.ndarray:
        """(people x seats) cost matrix in box heights; ``_INFEASIBLE`` beyond tolerance."""
        cfg = self.config
        m = np.full((len(people), len(self.seats)), _INFEASIBLE)
        for i, p in enumerate(people):
            if p.box_height <= 0:
                continue
            point = Point(p.position[0] * self.aspect, p.position[1])
            for j, (outline, centre) in enumerate(zip(self._outlines, self._centres, strict=True)):
                to_outline = outline.distance(point) / p.box_height
                if to_outline <= cfg.seat_tolerance:
                    m[i, j] = (
                        to_outline + cfg.centroid_weight * centre.distance(point) / p.box_height
                    )
        return m

    def assign(self, people: Sequence[SeatCandidate]) -> AssociationResult:
        cfg = self.config
        assignments: list[SeatAssignment] = []
        assigned: set[int] = set()
        if people and self.seats:
            cost = self.costs(people)
            rows, cols = linear_sum_assignment(cost)
            for i, j in zip(rows, cols, strict=True):
                if cost[i, j] >= _INFEASIBLE:
                    continue
                seat, table = self.seats[j]
                other_tables = [
                    cost[i, k]
                    for k, (_, t) in enumerate(self.seats)
                    if t.id != table.id and cost[i, k] < _INFEASIBLE
                ]
                # plain bool: a numpy bool would turn table sums into numpy ints, which
                # json cannot serialise (the run summary failed on clip 4385)
                ambiguous = bool(
                    other_tables and min(other_tables) - cost[i, j] < cfg.ambiguity_margin
                )
                assignments.append(
                    SeatAssignment(
                        people[i].track_id,
                        seat.id,
                        table.id,
                        seat.type,
                        float(cost[i, j]),
                        ambiguous,
                    )
                )
                assigned.add(people[i].track_id)
        tables = {}
        for table in self.layout.tables:
            here = [a for a in assignments if a.table_id == table.id]
            tables[table.id] = TableCount(
                table.id, len(here), table.effective_capacity, sum(a.ambiguous for a in here)
            )
        unassigned = tuple(p.track_id for p in people if p.track_id not in assigned)
        return AssociationResult(tuple(assignments), unassigned, tables)
