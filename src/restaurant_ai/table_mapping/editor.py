"""Editable layout draft used by ``scripts/layout/map_layout.py`` (no GUI here).

The draft is plain mutable data; :meth:`LayoutDraft.build` turns it into a validated
:class:`CameraLayout`, so the editor can hold half-finished work and a save only
succeeds when the whole layout is valid.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from restaurant_ai.table_mapping.geometry import NormPoint
from restaurant_ai.table_mapping.model import CameraLayout, ReferenceFrame, SeatType, ZoneKind


@dataclass
class SeatDraft:
    id: str
    type: SeatType
    points: list[NormPoint]


@dataclass
class TableDraft:
    id: str
    points: list[NormPoint]
    label: str = ""
    group: str | None = None
    tabletop: list[NormPoint] | None = None
    capacity: int | None = None
    seats: list[SeatDraft] = field(default_factory=list)


@dataclass
class ZoneDraft:
    id: str
    kind: ZoneKind
    points: list[NormPoint]
    label: str = ""


@dataclass
class LayoutDraft:
    camera_id: str
    reference: ReferenceFrame
    author: str = ""
    notes: str = ""
    tables: list[TableDraft] = field(default_factory=list)
    zones: list[ZoneDraft] = field(default_factory=list)

    # ---------------------------------------------------------------- conversion

    @classmethod
    def from_layout(cls, layout: CameraLayout) -> LayoutDraft:
        return cls(
            camera_id=layout.camera_id,
            reference=layout.reference,
            author=layout.author,
            notes=layout.notes,
            tables=[
                TableDraft(
                    id=t.id,
                    points=list(t.polygon.points),
                    label=t.label,
                    group=t.group,
                    tabletop=list(t.tabletop.points) if t.tabletop else None,
                    capacity=t.capacity,
                    seats=[SeatDraft(s.id, s.type, list(s.polygon.points)) for s in t.seats],
                )
                for t in layout.tables
            ],
            zones=[ZoneDraft(z.id, z.kind, list(z.polygon.points), z.label) for z in layout.zones],
        )

    def build(self) -> CameraLayout:
        """Validated layout; raises ``pydantic.ValidationError`` with all problems."""
        return CameraLayout.model_validate(
            {
                "camera_id": self.camera_id,
                "reference": self.reference,
                "created_at": datetime.now(UTC),
                "author": self.author,
                "notes": self.notes,
                "tables": [
                    {
                        "id": t.id,
                        "label": t.label,
                        "group": t.group,
                        "polygon": t.points,
                        "tabletop": t.tabletop,
                        "capacity": t.capacity,
                        "seats": [
                            {"id": s.id, "type": s.type, "polygon": s.points} for s in t.seats
                        ],
                    }
                    for t in self.tables
                ],
                "zones": [
                    {"id": z.id, "kind": z.kind, "label": z.label, "polygon": z.points}
                    for z in self.zones
                ],
            }
        )

    # ---------------------------------------------------------------- editing

    def _ids(self) -> set[str]:
        ids = {t.id for t in self.tables} | {z.id for z in self.zones}
        return ids | {s.id for t in self.tables for s in t.seats}

    def _next_id(self, prefix: str) -> str:
        used = self._ids()
        n = 1
        while f"{prefix}{n}" in used:
            n += 1
        return f"{prefix}{n}"

    def add_table(self, points: list[NormPoint]) -> TableDraft:
        table = TableDraft(self._next_id("T"), list(points))
        self.tables.append(table)
        return table

    def add_seat(
        self, table: TableDraft, seat_type: SeatType, points: list[NormPoint]
    ) -> SeatDraft:
        seat = SeatDraft(self._next_id(f"{table.id}-S"), seat_type, list(points))
        table.seats.append(seat)
        return seat

    def add_zone(self, kind: ZoneKind, points: list[NormPoint]) -> ZoneDraft:
        zone = ZoneDraft(self._next_id("Z"), kind, list(points))
        self.zones.append(zone)
        return zone

    def delete(self, item: TableDraft | SeatDraft | ZoneDraft) -> None:
        if isinstance(item, TableDraft):
            self.tables.remove(item)
        elif isinstance(item, ZoneDraft):
            self.zones.remove(item)
        else:
            for t in self.tables:
                if item in t.seats:
                    t.seats.remove(item)
                    return
            raise ValueError(f"seat {item.id} not in layout")
