"""Plates on each table: has food, empty, or not visible (Module 4.2).

Every ``interval_seconds`` up to ``tables_per_check`` tables are looked at (more tables
take turns, so the cost per check stays bounded):

1. **Crop** the tabletop (the table outline if no tabletop was mapped) with
   ``crop_margin`` around it, so small plates on a far table are seen at the detector's
   full resolution.
2. **Detect plates** in all crops at once and map the boxes back to the frame. A plate
   counts when its centre lies inside the table outline and its size, relative to the
   tabletop, is plausible (``min_plate_size``-``max_plate_size``): nothing in pixels, so
   it fits any camera.
3. **Classify** each plate (with ``plate_margin`` of context, as in training):
   P(empty) at or above ``empty_threshold`` reads *empty*, below it *has food*.
4. **Track** plates from check to check (same place: IoU >= ``match_iou``, or the smaller
   box mostly inside the other, ``match_contained``: a box that grows or shrinks between
   checks is still the same plate). A plate's
   state changes only when ``confirm_checks`` checks in a row agree, so a hand or arm
   passing over it, or one doubtful reading (soup, a plate-filling dish), never flips it.
   A plate that is not found where people cover it is **not visible** (state kept, never
   "empty"); one not found in plain view ``drop_after_misses`` times is gone, and one
   unseen for ``drop_after_hidden`` checks is gone even if covered (seated guests overlap
   plates in slanted views: a cleared table must not keep ghost plates).
5. **Hands**: while a wrist (pose keypoint, ``hand_conf``) is over a plate, the plate keeps
   its state: a hand reads as food. A plate that has no state yet and is only ever seen with
   a hand over it (a camera at table height sees hands over every plate) gets one after
   ``hand_confirm_checks`` agreeing readings.
6. **Seat**: each plate belongs to the nearest seat of its table.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import CocoKeypoint, Detection
from restaurant_ai.plates.config import PlatesConfig
from restaurant_ai.plates.models import PlateModel
from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.model import CameraLayout, Table

# x1, y1, x2, y2 normalised to the frame
NormBox = tuple[float, float, float, float]


class PlateState(StrEnum):
    HAS_FOOD = "has_food"
    EMPTY = "empty"
    UNKNOWN = "unknown"  # not enough agreeing checks yet


@dataclass(frozen=True, slots=True)
class PlateView:
    """One plate as known now."""

    plate_id: int
    table_id: str
    seat_id: str | None
    box: NormBox
    state: PlateState
    p_empty: float  # last reading
    visible: bool  # found at the last check of its table
    since: datetime  # first seen

    def as_dict(self) -> dict[str, object]:
        return {
            "plate": self.plate_id,
            "table": self.table_id,
            "seat": self.seat_id,
            "box": [round(v, 4) for v in self.box],
            "state": self.state.value,
            "p_empty": round(self.p_empty, 3),
            "visible": self.visible,
            "since": self.since.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class TablePlates:
    """The plates of one table after its last check."""

    table_id: str
    checked_at: datetime | None
    plates: tuple[PlateView, ...]

    @property
    def with_food(self) -> int:
        return sum(p.state is PlateState.HAS_FOOD for p in self.plates)

    @property
    def empty(self) -> int:
        return sum(p.state is PlateState.EMPTY for p in self.plates)

    @property
    def not_visible(self) -> int:
        return sum(not p.visible for p in self.plates)


@dataclass(slots=True)
class _Track:
    plate_id: int
    box: NormBox
    seat_id: str | None
    since: datetime
    readings: deque[bool]  # True = looked empty; the last ``confirm_checks``
    p_empty: float
    state: PlateState = PlateState.UNKNOWN
    visible: bool = True
    misses: int = 0  # checks in a row not found in plain view
    unseen: int = 0  # checks in a row not found at all
    hand_readings: deque[bool] = field(default_factory=deque)  # taken with a hand over it

    def read(self, p_empty: float, threshold: float) -> None:
        self.p_empty = p_empty
        self.readings.append(p_empty >= threshold)
        self.hand_readings.clear()
        self._decide(self.readings)

    def read_with_hand(self, p_empty: float, threshold: float) -> None:
        """A reading with a hand over the plate: never changes a known state."""
        self.p_empty = p_empty
        if self.state is PlateState.UNKNOWN:
            self.hand_readings.append(p_empty >= threshold)
            self._decide(self.hand_readings)

    def _decide(self, readings: deque[bool]) -> None:
        if len(readings) == readings.maxlen:
            if all(readings):
                self.state = PlateState.EMPTY
            elif not any(readings):
                self.state = PlateState.HAS_FOOD

    def view(self, table_id: str) -> PlateView:
        return PlateView(
            self.plate_id, table_id, self.seat_id, self.box, self.state, self.p_empty,
            self.visible, self.since,
        )  # fmt: skip


@dataclass(slots=True)
class _TableMemory:
    table: Table
    surface: Polygon  # tabletop, else outline
    tracks: list[_Track] = field(default_factory=list)
    checked_at: datetime | None = None


def box_iou(a: NormBox, b: NormBox) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def contained(a: NormBox, b: NormBox) -> float:
    """Share of the smaller box that lies inside the other."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / smaller if smaller > 0 else 0.0


def covered_share(box: NormBox, people: Sequence[NormBox]) -> float:
    """Share of ``box`` under the union of ``people`` boxes (on a small grid: exact
    enough, no geometry library)."""
    if not people or box[2] <= box[0] or box[3] <= box[1]:
        return 0.0
    n = 16
    xs = np.linspace(box[0], box[2], n)
    ys = np.linspace(box[1], box[3], n)
    gx, gy = np.meshgrid(xs, ys)
    hit = np.zeros_like(gx, dtype=bool)
    for p in people:
        hit |= (gx >= p[0]) & (gx <= p[2]) & (gy >= p[1]) & (gy <= p[3])
    return float(hit.mean())


class PlateAnalyzer:
    def __init__(
        self,
        layout: CameraLayout,
        config: PlatesConfig,
        image_size: tuple[int, int],
        models: PlateModel,
    ) -> None:
        self.layout, self.config, self.models = layout, config, models
        self.width, self.height = image_size
        self._tables = {
            t.id: _TableMemory(t, t.tabletop if t.tabletop is not None else t.polygon)
            for t in layout.tables
        }
        self._order = list(self._tables)
        self._next = 0
        self._next_id = 1

    # ------------------------------------------------------------------ queries

    def due_tables(self) -> list[str]:
        """The tables the next check looks at (in turn when there are many)."""
        n = min(self.config.tables_per_check, len(self._order))
        return [self._order[(self._next + i) % len(self._order)] for i in range(n)]

    def tables(self) -> dict[str, TablePlates]:
        return {
            tid: TablePlates(tid, m.checked_at, tuple(t.view(tid) for t in m.tracks))
            for tid, m in self._tables.items()
        }

    def views(self) -> tuple[PlateView, ...]:
        return tuple(t.view(tid) for tid, m in self._tables.items() for t in m.tracks)

    # ------------------------------------------------------------------- checks

    def check(
        self, timestamp: datetime, image: Image, people: Sequence[Detection]
    ) -> dict[str, TablePlates]:
        """Look at the due tables in ``image``; returns their plates."""
        due = self.due_tables()
        if not due:
            return {}
        self._next = (self._next + len(due)) % len(self._order)
        regions = [self._crop_region(self._tables[tid].surface) for tid in due]
        crops = [image[y0:y1, x0:x1] for x0, y0, x1, y1 in regions]
        found = self.models.detect(crops)
        candidates: list[tuple[str, NormBox]] = []
        for tid, (x0, y0, _, _), boxes in zip(due, regions, found, strict=True):
            for bx0, by0, bx1, by1, _conf in boxes:
                box = (
                    (bx0 + x0) / self.width, (by0 + y0) / self.height,
                    (bx1 + x0) / self.width, (by1 + y0) / self.height,
                )  # fmt: skip
                if self._owner(box) == tid and self._plausible(self._tables[tid], box):
                    candidates.append((tid, box))
        readings = self.models.classify([self._plate_crop(image, box) for _, box in candidates])
        people_boxes = [
            (p.box.x1 / self.width, p.box.y1 / self.height,
             p.box.x2 / self.width, p.box.y2 / self.height)
            for p in people
        ]  # fmt: skip
        hands = self._wrists(people)
        out = {}
        for tid in due:
            mine = [(box, p) for (t, box), p in zip(candidates, readings, strict=True) if t == tid]
            self._update(self._tables[tid], timestamp, mine, people_boxes, hands)
            mem = self._tables[tid]
            out[tid] = TablePlates(tid, timestamp, tuple(t.view(tid) for t in mem.tracks))
        return out

    # ----------------------------------------------------------------- helpers

    def _wrists(self, people: Sequence[Detection]) -> list[tuple[float, float]]:
        """Wrists seen with at least ``hand_conf``, normalised."""
        out = []
        for p in people:
            if p.keypoints is None:
                continue
            for k in (CocoKeypoint.LEFT_WRIST, CocoKeypoint.RIGHT_WRIST):
                if float(p.keypoints.confidence[k]) >= self.config.hand_conf:
                    x, y = p.keypoints.xy[k]
                    out.append((float(x) / self.width, float(y) / self.height))
        return out

    def _hand_over(self, box: NormBox, hands: Sequence[tuple[float, float]]) -> bool:
        m = self.config.plate_margin
        mx, my = m * (box[2] - box[0]), m * (box[3] - box[1])
        return any(
            box[0] - mx <= x <= box[2] + mx and box[1] - my <= y <= box[3] + my for x, y in hands
        )

    def _read(self, track: _Track, p_empty: float, hands: Sequence[tuple[float, float]]) -> None:
        if self._hand_over(track.box, hands):
            track.read_with_hand(p_empty, self.config.empty_threshold)
        else:
            track.read(p_empty, self.config.empty_threshold)

    def _crop_region(self, surface: Polygon) -> tuple[int, int, int, int]:
        pts = surface.to_pixels(self.width, self.height)
        x0, y0 = pts.min(axis=0)
        x1, y1 = pts.max(axis=0)
        m = self.config.crop_margin * max(x1 - x0, y1 - y0)
        return (
            int(max(0, x0 - m)), int(max(0, y0 - m)),
            int(min(self.width, x1 + m + 1)), int(min(self.height, y1 + m + 1)),
        )  # fmt: skip

    def _owner(self, box: NormBox) -> str | None:
        """The table a plate stands on: crops of neighbouring tables overlap, so a plate
        near the edge is seen from both; only the table whose tabletop (else outline) holds
        its centre, the nearest if several do, keeps it."""
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        on_top = [tid for tid, m in self._tables.items() if m.surface.contains(cx, cy)]
        inside = on_top or [
            tid for tid, m in self._tables.items() if m.table.polygon.contains(cx, cy)
        ]
        if not inside:
            return None

        def gap(tid: str) -> float:
            mx, my = self._tables[tid].surface.centroid
            return math.hypot(mx - cx, my - cy)

        return min(inside, key=gap)

    def _plausible(self, mem: _TableMemory, box: NormBox) -> bool:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if not mem.table.polygon.contains(cx, cy) and not mem.surface.contains(cx, cy):
            return False
        pts = mem.surface.to_pixels(self.width, self.height)
        top = float(max(pts[:, 0].max() - pts[:, 0].min(), pts[:, 1].max() - pts[:, 1].min()))
        side = max((box[2] - box[0]) * self.width, (box[3] - box[1]) * self.height)
        ratio = side / top if top > 0 else 0.0
        return self.config.min_plate_size <= ratio <= self.config.max_plate_size

    def _plate_crop(self, image: Image, box: NormBox) -> Image:
        x0, y0 = box[0] * self.width, box[1] * self.height
        x1, y1 = box[2] * self.width, box[3] * self.height
        m = self.config.plate_margin * max(x1 - x0, y1 - y0)
        crop = image[
            int(max(0, y0 - m)) : int(min(self.height, y1 + m + 1)),
            int(max(0, x0 - m)) : int(min(self.width, x1 + m + 1)),
        ]
        return np.ascontiguousarray(crop)

    def _seat(self, table: Table, box: NormBox) -> str | None:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if not table.seats:
            return None
        return min(table.seats, key=lambda s: s.polygon.distance(cx, cy)).id

    def _update(
        self,
        mem: _TableMemory,
        ts: datetime,
        found: list[tuple[NormBox, float]],
        people: Sequence[NormBox],
        hands: Sequence[tuple[float, float]] = (),
    ) -> None:
        cfg = self.config
        mem.checked_at = ts
        pairs = sorted(
            (
                (box_iou(track.box, box), contained(track.box, box), ti, fi)
                for ti, track in enumerate(mem.tracks)
                for fi, (box, _) in enumerate(found)
            ),
            reverse=True,
        )
        used_t: set[int] = set()
        used_f: set[int] = set()
        for overlap, inside, ti, fi in pairs:
            if overlap < cfg.match_iou and inside < cfg.match_contained:
                continue
            if ti in used_t or fi in used_f:
                continue
            used_t.add(ti)
            used_f.add(fi)
            track = mem.tracks[ti]
            track.box, track.visible, track.misses, track.unseen = found[fi][0], True, 0, 0
            self._read(track, found[fi][1], hands)
        kept: list[_Track] = []
        for ti, track in enumerate(mem.tracks):
            if ti not in used_t:
                track.visible = False
                track.unseen += 1
                if covered_share(track.box, people) < cfg.hidden_coverage:
                    track.misses += 1  # in plain view and not found
                if track.misses >= cfg.drop_after_misses or track.unseen >= cfg.drop_after_hidden:
                    continue
            kept.append(track)
        for fi, (box, p_empty) in enumerate(found):
            if fi in used_f:
                continue
            track = _Track(
                self._next_id, box, self._seat(mem.table, box), ts,
                deque(maxlen=cfg.confirm_checks), p_empty,
                hand_readings=deque(maxlen=cfg.hand_confirm_checks),
            )  # fmt: skip
            self._next_id += 1
            self._read(track, p_empty, hands)
            kept.append(track)
        mem.tracks = kept
