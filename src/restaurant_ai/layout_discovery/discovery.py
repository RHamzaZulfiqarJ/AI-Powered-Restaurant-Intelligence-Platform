"""Automatic table layout: tables, seats and capacity found by the system itself, and
kept up to date while it runs (decision 2026-12-08: fully automatic, keeps adapting).

Evidence:

* **Furniture** (object model, every ``object_interval_s``): "dining table" boxes that
  stay in place across the recent checks become tables; chairs, couches and benches
  next to a table count towards its places.
* **People** (every frame): where seated people sit, accumulated over time. Places
  used long enough become seats, which finds booths and stools the object model
  misses; places used with no table nearby become *seating areas* (a bar, a desk the
  model does not call a table).

Layout produced (the same ``CameraLayout`` a hand-drawn layout is, so the rest of the
pipeline is unchanged):

* table **area** = the detected table, widened by a margin and by its adjacent places
  (where seated people's hips fall); areas of neighbouring tables never overlap;
* **capacity** = max(places from furniture and from people, an estimate from the
  table's shape);
* **seats** = the area split into ``capacity`` non-overlapping cells, so every seated
  guest at the table is counted whether or not their chair was detected.

Safeguards: a table appears only after consistent detections; a table is removed only
when unseen for ``remove_after_s`` **and** not in use (people occlude tables they sit
at); ids stay stable while a table stays roughly in place (history stays connected);
a new layout is published at most every ``publish_interval_s``.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import MultiPoint, Point
from shapely.geometry import Polygon as ShapelyPolygon
from shapely.geometry import box as shapely_box
from shapely.ops import voronoi_diagram

from restaurant_ai.core.paths import config_dir
from restaurant_ai.detection.open_vocab import TABLE, TableDetectorConfig
from restaurant_ai.detection.types import Detection
from restaurant_ai.occupancy.association import SeatCandidate
from restaurant_ai.table_mapping.model import CameraLayout, SeatType

Box = tuple[float, float, float, float]  # normalised x1, y1, x2, y2

AUTO_SOURCE = "auto"
FORGET_SIT_AFTER_S = 7 * 86_400.0  # a seated place unused for a week is forgotten


class AutoLayoutConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    enabled: bool = True
    object_interval_s: float = Field(default=2.0, gt=0)
    burst_interval_s: float = Field(
        default=0.0, ge=0, description="Object checks while learning (0: every processed frame)"
    )
    burst_s: float = Field(
        default=20.0, ge=0, description="Learning lasts this long after a start or view change"
    )
    update_interval_s: float = Field(
        default=0.0,
        ge=0,
        description="Rebuild the layout from the evidence at most this often (0: every "
        "processed frame); keeps learning the same at any processing rate (4.1)",
    )
    table_classes: tuple[str, ...] = ("dining table", "table")
    table_detector: TableDetectorConfig = Field(
        default_factory=TableDetectorConfig,
        description="Open-vocabulary detector for any kind of table (reported as 'table')",
    )
    seat_classes: dict[str, SeatType] = Field(
        default_factory=lambda: {
            "chair": SeatType.CHAIR,
            "couch": SeatType.SOFA,
            "bench": SeatType.BOOTH,
        }
    )
    min_conf_table: float = Field(default=0.25, ge=0, le=1)
    min_conf_seat: float = Field(default=0.25, ge=0, le=1)
    match_iou: float = Field(default=0.3, gt=0, le=1)
    duplicate_containment: float = Field(default=0.7, gt=0, le=1)
    fragment_gap: float = Field(default=0.01, ge=0)
    max_table_area: float = Field(default=0.6, gt=0, le=1)
    max_seat_gap: float = Field(default=0.1, gt=0)
    absent_ratio: float = Field(default=0.1, ge=0, le=1)
    recall_s: float = Field(default=600.0, ge=0)
    min_shift: float = Field(default=0.02, ge=0)
    peak_window_s: float = Field(default=600.0, gt=0)
    default_capacity: int = Field(default=2, ge=1)
    history: int = Field(default=30, ge=2)
    confirm_hits: int = Field(default=5, ge=1)
    confirm_ratio: float = Field(default=0.4, gt=0, le=1)
    remove_after_s: float = Field(default=1800.0, gt=0)
    min_table_area: float = Field(default=0.003, ge=0)
    table_margin: float = Field(default=0.1, ge=0)
    seat_adjacency: float = Field(default=0.3, ge=0)
    sit_radius: float = Field(default=0.5, gt=0)
    min_sit_s: float = Field(default=30.0, gt=0)
    min_seat_s: float = Field(
        default=10.0,
        ge=0,
        description="A chair adds a place only once its track is this old",
    )
    follow_moves: bool = Field(
        default=True, description="A small camera move shifts the layout instead of clearing it"
    )
    follow_min_inliers: int = Field(
        default=60, ge=1, description="Background points that must agree to follow a move"
    )
    area_min_sit_s: float = Field(default=120.0, gt=0)
    area_link: float = Field(default=1.5, gt=0)
    seat_size: float = Field(default=0.5, gt=0)
    publish_interval_s: float = Field(default=30.0, ge=0)
    max_clusters: int = Field(default=200, ge=1)
    notes: str = ""

    def scaled(self, timer_scale: float) -> AutoLayoutConfig:
        """Time settings scaled (tests and short evaluation replays)."""
        if timer_scale == 1.0:
            return self
        return self.model_copy(
            update={
                k: getattr(self, k) * timer_scale
                for k in (
                    "remove_after_s",
                    "min_sit_s",
                    "min_seat_s",
                    "area_min_sit_s",
                    "publish_interval_s",
                    "peak_window_s",
                )
            }
        )


def load_auto_layout_config(path: Path | None = None) -> AutoLayoutConfig:
    path = path or config_dir() / "auto_layout.json"
    return AutoLayoutConfig.model_validate_json(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ geometry


def iou(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def containment(a: Box, b: Box) -> float:
    """Share of the smaller box inside the other."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    smaller = min(_area(a), _area(b))
    return (w * h) / smaller if smaller > 0 else 0.0


def _suppress(boxes: list[tuple[Box, str, float]], limit: float) -> list[tuple[Box, str, float]]:
    """Drop boxes mostly inside a more confident one (the model often reports a table
    twice: the whole and a part)."""
    kept: list[tuple[Box, str, float]] = []
    for box, kind, conf in sorted(boxes, key=lambda b: b[2], reverse=True):
        if all(containment(box, k[0]) < limit for k in kept):
            kept.append((box, kind, conf))
    return kept


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _clip(b: Box) -> Box:
    return (max(0.0, b[0]), max(0.0, b[1]), min(1.0, b[2]), min(1.0, b[3]))


def _centre(b: Box) -> tuple[float, float]:
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


GRID = 200  # outlines snap to 1/200 of the image: detection jitter does not churn layouts


def _snap(b: Box) -> Box:
    x1, y1, x2, y2 = (min(1.0, max(0.0, round(v * GRID) / GRID)) for v in b)
    return (x1, y1, x2, y2)


def _rect(b: Box) -> list[list[float]]:
    x1, y1, x2, y2 = (round(v, 5) for v in b)
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


# ------------------------------------------------------------------ evidence


@dataclass
class _Track:
    """A piece of furniture seen across object checks."""

    id: int
    kind: str  # "table" or a SeatType value
    boxes: deque[Box]
    hits: deque[bool]
    first_seen: datetime
    last_seen: datetime
    confirmed: bool = False

    @property
    def box(self) -> Box:
        cols = list(zip(*self.boxes, strict=True))
        return (
            sorted(cols[0])[len(cols[0]) // 2],
            sorted(cols[1])[len(cols[1]) // 2],
            sorted(cols[2])[len(cols[2]) // 2],
            sorted(cols[3])[len(cols[3]) // 2],
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "boxes": [list(b) for b in self.boxes],
            "hits": list(self.hits), "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(), "confirmed": self.confirmed,
        }  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any], history: int) -> _Track:
        return cls(
            int(d["id"]), str(d["kind"]),
            deque((tuple(b) for b in d["boxes"]), maxlen=25),
            deque((bool(h) for h in d["hits"]), maxlen=history),
            datetime.fromisoformat(d["first_seen"]), datetime.fromisoformat(d["last_seen"]),
            bool(d["confirmed"]),
        )  # fmt: skip


@dataclass
class _Cluster:
    """A place where seated people's anchors (hips) fall, with the time used."""

    id: int
    x: float
    y: float
    h: float  # typical person height there (fraction of the image height)
    seconds: float
    last_seen: datetime

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x": self.x, "y": self.y, "h": self.h,
                "seconds": self.seconds, "last_seen": self.last_seen.isoformat()}  # fmt: skip

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> _Cluster:
        return cls(int(d["id"]), float(d["x"]), float(d["y"]), float(d["h"]),
                   float(d["seconds"]), datetime.fromisoformat(d["last_seen"]))  # fmt: skip


@dataclass
class _Group:
    """A table or seating area being turned into a layout table."""

    id: str
    core: Box  # the detected table, or the places of a seating area
    area: Box
    own: Box  # the core and the places assigned to it (no margin)
    places: int  # distinct places evidenced by furniture or people
    estimate: int  # capacity from the shape
    seat_type: SeatType
    tabletop: Box | None
    kinds: list[str] = field(default_factory=list)
    points: list[tuple[float, float, str]] = field(default_factory=list)  # place centres
    peak: int = 0  # most people seen seated in the area at once (recently)


class LayoutDiscovery:
    def __init__(
        self, camera_id: str, config: AutoLayoutConfig, image_size: tuple[int, int]
    ) -> None:
        self.camera_id, self.config = camera_id, config
        self.width, self.height = image_size
        self.aspect = self.width / self.height  # true proportions: x * aspect
        self._tables: list[_Track] = []
        self._seats: list[_Track] = []
        self._clusters: list[_Cluster] = []
        self._next_id = 1
        self._capacity: dict[str, int] = {}  # high-water mark per table id
        self._candidate: tuple[CameraLayout, datetime] | None = None
        self._learning_since: datetime | None = None  # start, or the last view change
        self._departed: list[tuple[int, Box, datetime]] = []  # tables that left recently
        self._recent: deque[tuple[datetime, tuple[tuple[float, float], ...]]] = deque(maxlen=5000)
        self._chair_counts: dict[int, deque[tuple[datetime, int]]] = {}  # per table, per check
        self._chair_held: dict[int, deque[tuple[datetime, int]]] = {}  # counts held min_seat_s
        self.published: CameraLayout | None = None
        self._published_at: datetime | None = None
        self.object_checks = 0

    # ------------------------------------------------------------- evidence in

    def observe_objects(self, ts: datetime, detections: Sequence[Detection]) -> None:
        """One object-model check of the whole frame."""
        cfg = self.config
        self.object_checks += 1
        tables: list[tuple[Box, str, float]] = []
        seats: list[tuple[Box, str, float]] = []
        for d in detections:
            box = self._normalise(d)
            table_conf = (  # the open-vocabulary detector has its own threshold
                cfg.table_detector.conf if d.class_name == TABLE else cfg.min_conf_table
            )
            if d.class_name in cfg.table_classes and d.confidence >= table_conf:
                tables.append((box, "table", d.confidence))
            elif d.class_name in cfg.seat_classes and d.confidence >= cfg.min_conf_seat:
                seats.append((box, cfg.seat_classes[d.class_name].value, d.confidence))
        self._tables = self._merge(
            self._match(self._tables, _suppress(tables, cfg.duplicate_containment), ts)
        )
        seen = _suppress(seats, cfg.duplicate_containment)
        self._seats = self._merge(self._match(self._seats, seen, ts))
        self._count_chairs(ts, [box for box, _, _ in seen])

    def _count_chairs(self, ts: datetime, chairs: list[Box]) -> None:
        """Chairs next to each table **in this check**. One picture cannot show the
        same chair twice, so this count has no duplicates, unlike tracks: a hand-held
        camera made the same chairs new tracks again and again (a table reached 20
        places, 2026-12-09). A count becomes evidence once held for ``min_seat_s``."""
        cfg = self.config
        tables = [t for t in self._tables if t.confirmed]
        counts = dict.fromkeys((t.id for t in tables), 0)
        for box in chairs:
            best, best_d = None, math.inf
            for t in tables:
                d = self._gap(t.box, box, furniture=True)
                if d < best_d:
                    best, best_d = t.id, d
            if best is not None:
                counts[best] += 1
        window = timedelta(seconds=cfg.min_seat_s)
        for tid, n in counts.items():
            hist = self._chair_counts.setdefault(tid, deque())
            hist.append((ts, n))
            while len(hist) >= 2 and hist[1][0] <= ts - window:
                hist.popleft()
            if hist[0][0] <= ts - window:
                held = self._chair_held.setdefault(tid, deque())
                held.append((ts, min(c for _, c in hist)))
                horizon = ts - timedelta(seconds=cfg.peak_window_s)
                while held and held[0][0] < horizon:
                    held.popleft()
        for tid in set(self._chair_counts) - set(counts):  # tables gone
            del self._chair_counts[tid]

    def _held_chairs(self, group_id: str) -> int:
        """Most chairs seen next to the table at once, held for ``min_seat_s``."""
        if not group_id.startswith("A"):
            return 0
        return max((n for _, n in self._chair_held.get(int(group_id[1:]), ())), default=0)

    def observe_seated(self, ts: datetime, people: Sequence[SeatCandidate], dt: float) -> None:
        """Seated people in one frame; ``dt`` = seconds this frame stands for."""
        if dt <= 0:
            return
        cfg = self.config
        self._recent.append((ts, tuple(p.position for p in people)))
        while self._recent and (ts - self._recent[0][0]).total_seconds() > cfg.peak_window_s:
            self._recent.popleft()
        for p in people:
            if p.box_height <= 0:
                continue
            x, y = p.position
            best, best_d = None, math.inf
            for c in self._clusters:
                d = math.hypot((c.x - x) * self.aspect, c.y - y)
                if d <= cfg.sit_radius * max(c.h, p.box_height) and d < best_d:
                    best, best_d = c, d
            if best is None:
                self._clusters.append(_Cluster(self._new_id(), x, y, p.box_height, dt, ts))
                continue
            w = best.seconds / (best.seconds + dt)
            best.x, best.y = best.x * w + x * (1 - w), best.y * w + y * (1 - w)
            best.h = best.h * w + p.box_height * (1 - w)
            best.seconds += dt
            best.last_seen = ts
        if len(self._clusters) > cfg.max_clusters:
            self._clusters.sort(key=lambda c: c.seconds, reverse=True)
            del self._clusters[cfg.max_clusters :]

    # ------------------------------------------------------------- layout out

    def update(self, ts: datetime, in_use: set[str]) -> CameraLayout | None:
        """A new layout if the evidence changed it; ``None`` otherwise. Tables
        appearing or leaving and capacity changes are published at once; an outline
        that only moved, once it has held for ``publish_interval_s``. ``in_use``:
        tables not Empty."""
        layout = self.build(ts, in_use)
        if layout is None:
            return None
        if self.published is not None and not self._changed(self.published, layout):
            self._candidate = None
            return None
        # Tables appearing or leaving and capacity rising are published at once: they
        # are already consistent (confirmed tracks, capacity never drops). An outline
        # that only moved is published once it has held for a publish interval, so
        # evidence flipping between two states (a chair seen, then not) never churns.
        if self.published is not None and not self._structural(self.published, layout):
            if self._candidate is None or self._changed(self._candidate[0], layout):
                self._candidate = (layout, ts)
                return None
            if (ts - self._candidate[1]).total_seconds() < self.config.publish_interval_s:
                return None
        self._candidate = None
        self.published, self._published_at = layout, ts
        return layout

    @staticmethod
    def _structural(old: CameraLayout, new: CameraLayout) -> bool:
        def shape(layout: CameraLayout) -> list[tuple[str, int, int]]:
            return [(t.id, t.effective_capacity, len(t.seats)) for t in layout.tables]

        return shape(old) != shape(new)

    def _changed(self, old: CameraLayout, new: CameraLayout) -> bool:
        """A real change: a table or seat added or removed, a capacity changed, or an
        outline moved by more than ``min_shift`` (detection jitter is not a change)."""
        if [(t.id, t.effective_capacity, len(t.seats)) for t in old.tables] != [
            (t.id, t.effective_capacity, len(t.seats)) for t in new.tables
        ]:
            return True
        limit = self.config.min_shift
        for a, b in zip(old.tables, new.tables, strict=True):
            for sa, sb in zip(a.seats, b.seats, strict=True):
                (ax, ay), (bx, by) = sa.polygon.centroid, sb.polygon.centroid
                if abs(ax - bx) > limit or abs(ay - by) > limit:
                    return True
            for pa, pb in ((a.polygon, b.polygon), (a.tabletop, b.tabletop)):
                if (pa is None) != (pb is None):
                    return True
                if (
                    pa is not None
                    and pb is not None
                    and any(
                        abs(u - v) > limit
                        for qa, qb in zip(pa.points, pb.points, strict=False)
                        for u, v in zip(qa, qb, strict=True)
                    )
                ):
                    return True
        return False

    def build(self, ts: datetime, in_use: set[str]) -> CameraLayout | None:
        """The layout the current evidence supports (``None``: nothing found yet)."""
        cfg = self.config
        self._expire(ts, in_use)
        groups = [
            _Group(
                id=f"A{t.id}",
                core=t.box,
                area=self._expand(t.box, cfg.table_margin),
                own=t.box,
                places=0,
                estimate=self._estimate(t.box),
                seat_type=SeatType.CHAIR,
                tabletop=t.box,
            )
            for t in self._tables
            if t.confirmed and cfg.min_table_area <= _area(t.box) <= cfg.max_table_area
        ]
        groups = self._join_fragments(groups)
        places = self._places(ts)
        unassigned: list[tuple[Box, str, _Cluster | None]] = []
        chairs: dict[str, list[tuple[Box, str]]] = {}
        for box, kind, cluster in places:
            target = self._nearest(groups, box, furniture=cluster is None)
            if target is None:
                unassigned.append((box, kind, cluster))
                continue
            if cluster is None:  # furniture: limited below to the chairs seen at once
                chairs.setdefault(target.id, []).append((box, kind))
                continue
            target.area = _union(target.area, box)
            target.own = _union(target.own, box)
            target.places += 1
            target.kinds.append(kind)
            target.points.append((cluster.x, cluster.y, kind))
        for target in groups:
            for box, kind in chairs.get(target.id, [])[: self._held_chairs(target.id)]:
                target.area = _union(target.area, box)
                target.own = _union(target.own, box)
                target.places += 1
                target.kinds.append(kind)
                cx, cy = _centre(box)
                target.points.append((cx, cy, kind))
        groups += self._seating_areas([c for _, _, c in unassigned if c is not None])
        if not groups:
            return None
        for g in groups:
            g.area = _clip(g.area)
            if g.kinds:
                g.seat_type = SeatType(max(set(g.kinds), key=g.kinds.count))
        self._separate(groups)
        self._peaks(groups)
        return self._layout(groups, ts)

    def _peaks(self, groups: list[_Group]) -> None:
        """Most people seated in each area at the same time, held for two frames in a
        row (a one-frame glitch does not count). Raises capacity at once: three people
        at a table means three places, without waiting to learn each seat."""
        frames = list(self._recent)
        for g in groups:
            x1, y1, x2, y2 = g.area
            counts = [sum(x1 <= x <= x2 and y1 <= y <= y2 for x, y in pts) for _, pts in frames]
            g.peak = max((min(a, b) for a, b in itertools.pairwise(counts)), default=0)

    def learning(self, ts: datetime) -> bool:
        """Whether to check for furniture fast (every processed frame): just started or
        the view changed, nothing published yet, or a new table is being confirmed
        (seen at least twice, recently). Fast checks cut a new table's delay from
        about 10 s to about 2 s; afterwards the normal pace saves the GPU."""
        if self._learning_since is None:
            self._learning_since = ts
        burst = self.config.burst_s
        if self.published is None or (ts - self._learning_since).total_seconds() < burst:
            return True
        return any(
            not t.confirmed and sum(t.hits) >= 2 and (ts - t.last_seen).total_seconds() < burst / 2
            for t in self._tables
        )

    def follow(self, move: Callable[[float, float], tuple[float, float]], ts: datetime) -> None:
        """The camera moved a little (the view still matches): every table, chair and
        place moves with the picture and keeps its id, history and capacity. What left
        the picture (under half still visible) is dropped. The next update publishes
        the moved layout at once, and furniture is checked fast again for a while."""

        def moved(b: Box) -> Box | None:
            pts = [move(x, y) for x, y in ((b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3]))]
            raw = (min(p[0] for p in pts), min(p[1] for p in pts),
                   max(p[0] for p in pts), max(p[1] for p in pts))  # fmt: skip
            inside = _clip(raw)
            if _area(raw) <= 0 or _area(inside) < 0.5 * _area(raw):
                return None
            return inside

        def shift(tracks: list[_Track]) -> list[_Track]:
            kept = []
            for t in tracks:
                boxes = [moved(b) for b in t.boxes]
                if moved(t.box) is None:
                    continue
                t.boxes = deque((b for b in boxes if b is not None), maxlen=t.boxes.maxlen)
                if t.boxes:
                    kept.append(t)
            return kept

        self._tables, self._seats = shift(self._tables), shift(self._seats)
        clusters = []
        for c in self._clusters:
            x, y = move(c.x, c.y)
            if 0 <= x <= 1 and 0 <= y <= 1:
                top = move(c.x, c.y - c.h)
                c.x, c.y, c.h = x, y, max(1e-3, math.hypot(top[0] - x, top[1] - y))
                clusters.append(c)
        self._clusters = clusters
        self._departed = [
            (i, b2, at) for i, b, at in self._departed if (b2 := moved(b)) is not None
        ]
        self._recent = deque(
            ((at, tuple(move(x, y) for x, y in pts)) for at, pts in self._recent),
            maxlen=self._recent.maxlen,
        )
        self.published, self._published_at, self._candidate = None, None, None
        self._learning_since = ts

    def reset(self) -> None:
        """Forget all evidence (the camera now shows another view). Ids keep counting
        up, so the new view's tables never reuse the old ones' ids and history."""
        self._tables, self._seats, self._clusters = [], [], []
        self._capacity, self._candidate = {}, None
        self._recent.clear()
        self._chair_counts, self._chair_held = {}, {}
        self.published, self._published_at = None, None
        self._learning_since = None

    # ------------------------------------------------------------- persistence

    def snapshot(self) -> dict[str, Any]:
        return {
            "version": 1,
            "camera_id": self.camera_id,
            "image_size": [self.width, self.height],
            "next_id": self._next_id,
            "object_checks": self.object_checks,
            "tables": [t.as_dict() for t in self._tables],
            "seats": [t.as_dict() for t in self._seats],
            "clusters": [c.as_dict() for c in self._clusters],
            "capacity": dict(self._capacity),
            "published": None if self.published is None else self.published.model_dump(mode="json"),
        }

    @classmethod
    def restore(cls, data: dict[str, Any], config: AutoLayoutConfig) -> LayoutDiscovery:
        w, h = data["image_size"]
        d = cls(str(data["camera_id"]), config, (int(w), int(h)))
        d._next_id = int(data["next_id"])
        d.object_checks = int(data.get("object_checks", 0))
        d._tables = [_Track.from_dict(t, config.history) for t in data["tables"]]
        d._seats = [_Track.from_dict(t, config.history) for t in data["seats"]]
        d._clusters = [_Cluster.from_dict(c) for c in data["clusters"]]
        d._capacity = {str(k): int(v) for k, v in data.get("capacity", {}).items()}
        if data.get("published"):
            d.published = CameraLayout.model_validate(data["published"])
        return d

    # ------------------------------------------------------------- internals

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id - 1

    def _normalise(self, d: Detection) -> Box:
        b = d.box
        return _clip((b.x1 / self.width, b.y1 / self.height, b.x2 / self.width, b.y2 / self.height))

    def _merge(self, tracks: list[_Track]) -> list[_Track]:
        """One track per object: a track mostly inside a better-established one is
        folded into it. The **older id** survives: a table whose box drifted is still
        the same table, and its history stays connected."""
        limit = self.config.duplicate_containment
        ranked = sorted(tracks, key=lambda t: (t.confirmed, sum(t.hits), -t.id), reverse=True)
        kept: list[_Track] = []
        for t in ranked:
            host = next((k for k in kept if containment(t.box, k.box) >= limit), None)
            if host is None:
                kept.append(t)
                continue
            if t.last_seen > host.last_seen:
                host.last_seen = t.last_seen
            if t.confirmed and t.id < host.id:  # the older id survives
                host.id = t.id
        return sorted(kept, key=lambda t: t.id)

    def _recall_id(self, track: _Track) -> None:
        """A table confirmed where one recently left is that table again."""
        best = max(self._departed, key=lambda d: iou(d[1], track.box), default=None)
        if best is not None and iou(best[1], track.box) >= 0.5:
            track.id = best[0]
            self._departed.remove(best)

    def _match(
        self, tracks: list[_Track], observed: list[tuple[Box, str, float]], ts: datetime
    ) -> list[_Track]:
        cfg = self.config
        pairs = sorted(
            ((iou(t.box, box), ti, oi) for ti, t in enumerate(tracks)
             for oi, (box, _, _) in enumerate(observed)),
            reverse=True,
        )  # fmt: skip
        used_t: set[int] = set()
        used_o: set[int] = set()
        for score, ti, oi in pairs:
            if score < cfg.match_iou:
                break
            if ti in used_t or oi in used_o:
                continue
            used_t.add(ti)
            used_o.add(oi)
            t = tracks[ti]
            t.boxes.append(observed[oi][0])
            t.hits.append(True)
            t.last_seen = ts
        for ti, t in enumerate(tracks):
            if ti not in used_t:
                t.hits.append(False)
        for oi, (box, kind, _) in enumerate(observed):
            if oi not in used_o:
                tracks.append(
                    _Track(self._new_id(), kind, deque([box], maxlen=25),
                           deque([True], maxlen=cfg.history), ts, ts)
                )  # fmt: skip
        kept = []
        for t in tracks:
            hits = sum(t.hits)
            if (
                not t.confirmed
                and hits >= cfg.confirm_hits
                and hits / len(t.hits) >= cfg.confirm_ratio
            ):
                t.confirmed = True
                if t.kind == "table":
                    self._recall_id(t)
            if (
                not t.confirmed
                and len(t.hits) == cfg.history
                and hits / len(t.hits) < cfg.confirm_ratio
            ):
                continue  # never consistent: noise
            kept.append(t)
        return kept

    def _expire(self, ts: datetime, in_use: set[str]) -> None:
        """A table in use is always kept (guests hide the table they sit at, for a whole
        meal). One not in use leaves as soon as its recent checks show it absent
        (seen in under ``absent_ratio`` of the last ``history`` checks); its id is
        remembered, so if it comes back it is the same table."""
        cfg = self.config
        cutoff = ts - timedelta(seconds=cfg.remove_after_s)
        kept = []
        for t in self._tables:
            used = f"A{t.id}" in in_use
            absent = (
                t.confirmed
                and len(t.hits) >= cfg.history
                and sum(t.hits) / len(t.hits) < cfg.absent_ratio
            )
            if used or (t.last_seen >= cutoff and not absent):
                kept.append(t)
            elif t.confirmed:
                self._departed.append((t.id, t.box, ts))
        self._tables = kept
        recall = ts - timedelta(seconds=cfg.recall_s)
        self._departed = [d for d in self._departed if d[2] >= recall]
        self._seats = [
            t
            for t in self._seats
            if t.last_seen >= cutoff
            and not (len(t.hits) >= cfg.history and sum(t.hits) / len(t.hits) < cfg.absent_ratio)
        ]  # chairs no longer seen leave too
        forget = ts - timedelta(seconds=FORGET_SIT_AFTER_S)
        self._clusters = [c for c in self._clusters if c.last_seen >= forget]

    def _expand(self, b: Box, margin: float) -> Box:
        dx, dy = (b[2] - b[0]) * margin, (b[3] - b[1]) * margin
        return (b[0] - dx, b[1] - dy, b[2] + dx, b[3] + dy)

    def _estimate(self, b: Box) -> int:
        """Capacity before any evidence: 2. The camera's angle distorts a table's shape
        too much to read more from it (measured: 6 estimated for 2-seat tables); real
        places (furniture, people) raise it."""
        return self.config.default_capacity

    def _places(self, ts: datetime) -> list[tuple[Box, str, _Cluster | None]]:
        """Distinct seating places. People outrank furniture: a place people sat in is
        placed where their hips were (the seat type comes from the chair there, if
        any); furniture nobody has used yet adds the remaining places.

        A chair counts once its track is ``min_seat_s`` old. While learning, furniture
        is checked on every frame, so five sightings took about a second; a hand-held
        camera wobbling made the same chair a new track again and again, and capacity
        (which never drops) climbed 2 -> 10 in 17 s (2026-12-09). A real chair stays
        put far longer. (Also requiring the chair in 40 % of recent checks failed:
        guests hide chairs, places flickered, stock clip 99 % -> 90 %.)"""
        cfg = self.config
        out: list[tuple[Box, str, _Cluster | None]] = []
        furniture = [
            t for t in self._seats
            if t.confirmed
            and (ts - t.first_seen).total_seconds() >= cfg.min_seat_s
        ]  # fmt: skip
        used: set[int] = set()
        for c in self._clusters:
            if c.seconds < cfg.min_sit_s:
                continue
            kind = SeatType.CHAIR.value
            for t in furniture:
                b = t.box
                if b[0] <= c.x <= b[2] and b[1] <= c.y <= b[3]:
                    kind = t.kind
                    used.add(t.id)
            half_w = cfg.seat_size * c.h / 2 / self.aspect
            half_h = cfg.seat_size * c.h / 2
            box = _clip((c.x - half_w, c.y - half_h, c.x + half_w, c.y + half_h))
            if all(iou(box, b) < 0.5 for b, _, _ in out):
                out.append((box, kind, c))
        for t in furniture:
            if t.id not in used and all(iou(t.box, b) < 0.5 for b, _, _ in out):
                out.append((t.box, t.kind, None))
        return out

    def _nearest(self, groups: list[_Group], box: Box, *, furniture: bool) -> _Group | None:
        """The table whose edge is closest to the place (a chair or a seated person is
        next to the edge of their own table), within ``seat_adjacency``."""
        best, best_d = None, math.inf
        for g in groups:
            d = self._gap(g.core, box, furniture=furniture)
            if d < best_d:
                best, best_d = g, d
        return best

    def _gap(self, table: Box, box: Box, *, furniture: bool) -> float:
        """Edge gap from a table to a place, or infinity when out of reach."""
        b = table
        dx = max(b[0] - box[2], 0.0, box[0] - b[2]) * self.aspect
        dy = max(b[1] - box[3], 0.0, box[1] - b[3])
        d = math.hypot(dx, dy)
        size = min((b[2] - b[0]) * self.aspect, b[3] - b[1])  # the short side
        reach = self.config.seat_adjacency * size
        if furniture:  # a chair must touch the edge; a seated person's hips need not
            reach = min(reach, self.config.max_seat_gap)
        return d if d <= reach else math.inf

    def _seating_areas(self, clusters: list[_Cluster]) -> list[_Group]:
        """Places people sat with no table nearby, linked into seating areas."""
        cfg = self.config
        groups: list[list[_Cluster]] = []
        for c in sorted(clusters, key=lambda c: c.id):
            linked = [
                g for g in groups
                if any(math.hypot((o.x - c.x) * self.aspect, o.y - c.y)
                       <= cfg.area_link * max(o.h, c.h) for o in g)
            ]  # fmt: skip
            merged = [c] + [o for g in linked for o in g]
            groups = [g for g in groups if g not in linked] + [merged]
        out = []
        for g in groups:
            if sum(c.seconds for c in g) < cfg.area_min_sit_s:
                continue
            boxes = []
            for c in g:
                half_w, half_h = cfg.seat_size * c.h / 2 / self.aspect, cfg.seat_size * c.h / 2
                boxes.append((c.x - half_w, c.y - half_h, c.x + half_w, c.y + half_h))
            core = boxes[0]
            for b in boxes[1:]:
                core = _union(core, b)
            out.append(
                _Group(
                    id=f"S{min(c.id for c in g)}",
                    core=core,
                    area=self._expand(core, 0.25),
                    own=core,
                    places=len(g),
                    estimate=1,
                    seat_type=SeatType.CHAIR,
                    tabletop=None,
                    points=[(c.x, c.y, SeatType.CHAIR.value) for c in g],
                )
            )
        return out

    def _join_fragments(self, groups: list[_Group]) -> list[_Group]:
        """One table seen as pieces (the model reports a long table as two halves, or a
        table and its far edge): boxes that touch and line up along the same edges
        are joined. Tables with a visible gap between them stay separate."""
        gap = self.config.fragment_gap

        def joined(a: Box, b: Box) -> bool:
            x_gap = max(a[0] - b[2], b[0] - a[2])
            y_gap = max(a[1] - b[3], b[1] - a[3])
            x_overlap = min(a[2], b[2]) - max(a[0], b[0])
            y_overlap = min(a[3], b[3]) - max(a[1], b[1])
            min_w, min_h = min(a[2] - a[0], b[2] - b[0]), min(a[3] - a[1], b[3] - b[1])
            side_by_side = x_gap <= gap and y_overlap >= 0.7 * min_h
            stacked = y_gap <= gap and x_overlap >= 0.7 * min_w
            return side_by_side or stacked

        merged = True
        while merged:
            merged = False
            for i, a in enumerate(groups):
                for b in groups[i + 1 :]:
                    small = _area(_union(a.core, b.core)) <= self.config.max_table_area
                    if small and joined(a.core, b.core):
                        keep, drop = (a, b) if int(a.id[1:]) <= int(b.id[1:]) else (b, a)
                        keep.core = keep.own = _union(keep.core, drop.core)
                        keep.area = _union(keep.area, drop.area)
                        keep.tabletop = keep.core
                        groups.remove(drop)
                        merged = True
                        break
                if merged:
                    break
        return groups

    def _separate(self, groups: list[_Group]) -> None:
        """Cut overlapping areas so one seated person never falls into two tables'
        seats. The cut runs in the gap between what each table owns (its core and its
        places); if their places interleave, halfway between the two tables."""
        for i, a in enumerate(groups):
            for b in groups[i + 1 :]:
                if iou(a.area, b.area) == 0.0:
                    continue
                (ax, ay), (bx, by) = _centre(a.core), _centre(b.core)
                if abs(ax - bx) * self.aspect >= abs(ay - by):
                    left, right = (a, b) if ax <= bx else (b, a)
                    if left.own[2] <= right.own[0]:
                        cut = (left.own[2] + right.own[0]) / 2
                    else:
                        cut = (left.core[2] + right.core[0]) / 2
                        if left.core[2] > right.core[0]:
                            cut = (_centre(left.core)[0] + _centre(right.core)[0]) / 2
                    left.area = (left.area[0], left.area[1], min(left.area[2], cut), left.area[3])
                    right.area = (max(right.area[0], cut), *right.area[1:])
                else:
                    top, bottom = (a, b) if ay <= by else (b, a)
                    if top.own[3] <= bottom.own[1]:
                        cut = (top.own[3] + bottom.own[1]) / 2
                    else:
                        # seen from a raised camera, a seated person's hips appear
                        # below the table they sit at: up to the lower table's top
                        # edge, a place belongs to the upper table
                        cut = bottom.core[1]
                        if top.core[3] > bottom.core[1]:
                            cut = (_centre(top.core)[1] + _centre(bottom.core)[1]) / 2
                    top.area = (*top.area[:3], min(top.area[3], cut))
                    bottom.area = (bottom.area[0], max(bottom.area[1], cut), *bottom.area[2:])

    def _cells(self, area: Box, count: int) -> list[Box]:
        """``count`` non-overlapping cells covering ``area`` (two rows along the long
        side from three places up)."""
        x1, y1, x2, y2 = area
        wide = (x2 - x1) * self.aspect >= (y2 - y1)
        rows = 1 if count <= 2 else 2
        per_row = [count // rows + (1 if r < count % rows else 0) for r in range(rows)]
        cells: list[Box] = []
        for r, n in enumerate(per_row):
            for k in range(n):
                if wide:  # rows stacked vertically, cells side by side
                    cells.append(
                        (
                            x1 + (x2 - x1) * k / n,
                            y1 + (y2 - y1) * r / rows,
                            x1 + (x2 - x1) * (k + 1) / n,
                            y1 + (y2 - y1) * (r + 1) / rows,
                        )
                    )
                else:
                    cells.append(
                        (
                            x1 + (x2 - x1) * r / rows,
                            y1 + (y2 - y1) * k / n,
                            x1 + (x2 - x1) * (r + 1) / rows,
                            y1 + (y2 - y1) * (k + 1) / n,
                        )
                    )
        return cells  # fmt: skip

    def _seats_of(self, g: _Group, capacity: int) -> list[tuple[list[list[float]], str]]:
        """``capacity`` seats covering the table area without overlapping: each seat is
        the part of the area closest to one seating place (where people sat, or a
        chair), so guests on the same side get seats on that side. Places still
        missing are spread evenly (grid cells farthest from the known ones)."""
        x1, y1, x2, y2 = g.area
        if capacity <= 1:
            return [(_rect(g.area), g.seat_type.value)]
        a = self.aspect
        points: list[tuple[float, float, str]] = []
        for x, y, kind in g.points:
            x, y = min(max(x, x1), x2), min(max(y, y1), y2)  # a place cut off: its edge
            if all(math.hypot((x - px) * a, y - py) > 0.02 for px, py, _ in points):
                points.append((x, y, kind))
        points = points[:capacity]
        fill = [_centre(c) for c in self._cells(g.area, capacity)]
        while len(points) < capacity and fill:
            best = max(
                fill,
                key=lambda f: min((math.hypot((f[0] - px) * a, f[1] - py) for px, py, _ in points),
                                  default=math.inf),
            )  # fmt: skip
            fill.remove(best)
            points.append((best[0], best[1], g.seat_type.value))
        area = shapely_box(x1 * a, y1, x2 * a, y2)
        regions = voronoi_diagram(MultiPoint([(x * a, y) for x, y, _ in points]), envelope=area)
        seats: list[tuple[list[list[float]], str]] = []
        for x, y, kind in points:
            here = Point(x * a, y)
            cell = next((r for r in regions.geoms if r.covers(here)), None)
            if cell is None:
                break
            shape = cell.intersection(area)
            if not isinstance(shape, ShapelyPolygon) or shape.area <= 1e-6:
                break
            coords = [
                [round(min(1.0, max(0.0, cx / a)), 5), round(min(1.0, max(0.0, cy)), 5)]
                for cx, cy in shape.exterior.coords[:-1]
            ]
            seats.append((coords, kind))
        if len(seats) != capacity:  # degenerate geometry: even cells instead
            return [(_rect(c), g.seat_type.value) for c in self._cells(g.area, capacity)]
        return seats

    def _layout(self, groups: list[_Group], ts: datetime) -> CameraLayout | None:
        tables = []
        for g in sorted(groups, key=lambda g: (g.id[0], int(g.id[1:]))):
            g.area = _snap(g.area)
            x1, y1, x2, y2 = g.area
            if (x2 - x1) * (y2 - y1) < 1e-4:  # cut away by neighbours
                continue
            # capacity never drops while the table exists: seats are physical, and the
            # evidence for a place comes and goes (a flickering capacity rebuilt the seats
            # mid-meal: 99 % -> 82 % agreement). Garbage is stopped at the source instead:
            # absent tables leave, chairs must touch the edge, no giant tables.
            capacity = max(g.places, g.peak, g.estimate, self._capacity.get(g.id, 0), 1)
            self._capacity[g.id] = capacity
            seats = [
                {"id": f"{g.id}-{i + 1}", "type": kind, "polygon": polygon}
                for i, (polygon, kind) in enumerate(self._seats_of(g, capacity))
            ]
            table: dict[str, Any] = {
                "id": g.id,
                "label": g.id,
                "polygon": _rect(g.area),
                "seats": seats,
                "capacity": capacity,
            }
            if g.tabletop is not None:
                top = _snap((max(g.tabletop[0], x1), max(g.tabletop[1], y1),
                             min(g.tabletop[2], x2), min(g.tabletop[3], y2)))  # fmt: skip
                if _area(top) > 1e-4:
                    table["tabletop"] = _rect(top)
            tables.append(table)
        if not tables:
            return None
        return CameraLayout.model_validate(
            {
                "version": 1,
                "camera_id": self.camera_id,
                "reference": {"width": self.width, "height": self.height, "source": AUTO_SOURCE},
                "created_at": ts.isoformat(),
                "author": "auto-layout",
                "notes": "Discovered automatically from furniture and seated people "
                "(config/auto_layout.json); updated while the system runs.",
                "tables": tables,
            }
        )
