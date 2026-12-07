"""Tabletop analysis: items left on a table (Module 2.9, improvement I-04).

Evidence for *Away* and *Needs Cleaning* (Module 2.7). Per table, every check:

* **Items**: detections of the configured item classes (tableware, food, belongings;
  COCO) above ``min_confidence`` whose **base point** (bottom centre of the box: where
  the object stands) lies inside the table's tabletop polygon (or its outline if no
  tabletop was mapped). The base point, not the box centre: a bottle's centre is
  above the table surface and often outside the polygon.
* **Not observable** when people cover more than ``max_people_coverage`` of the
  tabletop: the answer is then ``None``, not "clear".
* **Baseline (table setting)**: many restaurants set empty tables with glasses or
  cutlery. Each table learns its own baseline: the per-class median of the items it
  carried while confirmed Empty for ``baseline_seconds``. *Items on the table* means
  more items than the baseline, so a set table counts as clear. No venue-specific
  list of "setting" items is assumed.
* **Decision**: ``has_items`` if items exceed the baseline in at least ``item_ratio``
  of the observable checks of the last ``window_seconds`` (detections of small items
  flicker between checks).

**Reference difference** (optional, off by default): the normalised grey-level
difference of the tabletop against an image captured while the table was Empty and
clear. Measured on the stock footage it also reacts to a new table setting (a runner
laid on the table) and to people passing, so it is not used for the decision unless
enabled (Module 2.9 report).
"""

from __future__ import annotations

import statistics
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import numpy.typing as npt
from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import box as shapely_box
from shapely.ops import unary_union

from restaurant_ai.core.paths import config_dir
from restaurant_ai.detection.types import Detection
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.machine import TabletopObservation
from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.model import CameraLayout

Image = npt.NDArray[np.uint8]

DEFAULT_ITEMS = (
    "cup", "wine glass", "bottle", "bowl", "fork", "knife", "spoon",
    "banana", "apple", "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza",
    "donut", "cake", "handbag", "backpack", "cell phone", "book", "laptop",
)  # fmt: skip


class TabletopConfig(BaseModel):
    """Contents of ``config/tabletop.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    item_classes: tuple[str, ...] = DEFAULT_ITEMS
    min_confidence: float = Field(default=0.2, gt=0, lt=1)
    interval_seconds: float = Field(default=5.0, gt=0, description="Time between checks")
    window_seconds: float = Field(default=15.0, gt=0)
    item_ratio: float = Field(default=0.5, gt=0, le=1)
    max_people_coverage: float = Field(default=0.5, gt=0, le=1)
    baseline_seconds: float = Field(
        default=60.0, ge=0, description="Empty time needed to (re)learn a table's setting"
    )
    reference_diff: bool = Field(default=False, description="Use the reference difference")
    diff_threshold: float = Field(default=0.4, gt=0)
    notes: str = ""


def load_tabletop_config(path: Path | None = None) -> TabletopConfig:
    path = path or config_dir() / "tabletop.json"
    return TabletopConfig.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True, slots=True)
class TabletopCheck:
    """One table at one check, with the evidence behind the decision."""

    table_id: str
    timestamp: datetime
    items: dict[str, int]  # per class, on the tabletop
    excess: int  # items beyond the learned baseline
    coverage: float  # share of the tabletop covered by people
    observable: bool
    difference: float | None  # reference difference, if a reference exists
    observation: TabletopObservation  # the decision fed to the state machine


@dataclass(slots=True)
class _TableMemory:
    window: deque[tuple[datetime, int, float | None]] = field(default_factory=deque)
    baseline: dict[str, int] = field(default_factory=dict)
    empty_since: datetime | None = None
    empty_counts: list[Counter[str]] = field(default_factory=list)
    reference: npt.NDArray[np.float32] | None = None


class TabletopAnalyzer:
    def __init__(
        self, layout: CameraLayout, config: TabletopConfig, image_size: tuple[int, int]
    ) -> None:
        self.config = config
        self.width, self.height = image_size
        self.surfaces: dict[str, Polygon] = {
            t.id: t.tabletop if t.tabletop is not None else t.polygon for t in layout.tables
        }
        self._memory = {tid: _TableMemory() for tid in self.surfaces}
        self._items = set(config.item_classes)
        self._masks: dict[str, npt.NDArray[np.bool_]] = {}

    def baseline(self, table_id: str) -> dict[str, int]:
        return dict(self._memory[table_id].baseline)

    def baselines(self) -> dict[str, dict[str, int]]:
        """Learned table settings, for snapshots (Module 2.10)."""
        return {tid: dict(m.baseline) for tid, m in self._memory.items()}

    def restore_baselines(self, baselines: dict[str, dict[str, int]]) -> None:
        for tid, baseline in baselines.items():
            if tid in self._memory:
                self._memory[tid].baseline = {c: int(n) for c, n in baseline.items()}

    def check(
        self,
        timestamp: datetime,
        objects: Sequence[Detection],
        people: Sequence[Detection],
        base_states: dict[str, TableState],
        image: Image | None = None,
    ) -> dict[str, TabletopCheck]:
        """One check of every tabletop. ``base_states`` are the tables' base states
        (Module 2.7): an Empty table teaches its setting (baseline)."""
        out = {}
        for tid, surface in self.surfaces.items():
            out[tid] = self._check_one(
                tid, surface, timestamp, objects, people, base_states.get(tid), image
            )
        return out

    def _check_one(
        self,
        tid: str,
        surface: Polygon,
        ts: datetime,
        objects: Sequence[Detection],
        people: Sequence[Detection],
        state: TableState | None,
        image: Image | None,
    ) -> TabletopCheck:
        cfg = self.config
        mem = self._memory[tid]
        items: Counter[str] = Counter(
            o.class_name
            for o in objects
            if o.class_name in self._items
            and o.confidence >= cfg.min_confidence
            and surface.contains((o.box.x1 + o.box.x2) / 2 / self.width, o.box.y2 / self.height)
        )
        coverage = self._coverage(surface, people)
        observable = coverage <= cfg.max_people_coverage
        difference = self._difference(tid, surface, image) if image is not None else None

        if observable and state is TableState.EMPTY:
            mem.empty_since = mem.empty_since or ts
            mem.empty_counts.append(items)
            if (ts - mem.empty_since).total_seconds() >= cfg.baseline_seconds:
                classes = {c for counts in mem.empty_counts for c in counts}
                mem.baseline = {
                    c: int(statistics.median_low(cnt[c] for cnt in mem.empty_counts))
                    for c in classes
                }
                mem.baseline = {c: n for c, n in mem.baseline.items() if n > 0}
                if image is not None and mem.reference is None:
                    mem.reference = self._patch(tid, surface, image)
        elif state is not TableState.EMPTY:
            mem.empty_since = None
            mem.empty_counts = []

        excess = sum(max(0, n - mem.baseline.get(c, 0)) for c, n in items.items())
        if observable:
            mem.window.append((ts, excess, difference))
        while mem.window and (ts - mem.window[0][0]).total_seconds() > cfg.window_seconds:
            mem.window.popleft()
        has_items: bool | None = None
        if mem.window:
            share = sum(e > 0 for _, e, _ in mem.window) / len(mem.window)
            if cfg.reference_diff:
                diffs = [d for _, _, d in mem.window if d is not None]
                if diffs and statistics.median(diffs) >= cfg.diff_threshold:
                    share = max(share, 1.0)
            has_items = share >= cfg.item_ratio
        return TabletopCheck(
            tid, ts, dict(items), excess, round(coverage, 3), observable, difference,
            TabletopObservation(ts, has_items),
        )  # fmt: skip

    def _coverage(self, surface: Polygon, people: Sequence[Detection]) -> float:
        boxes = [
            shapely_box(
                p.box.x1 / self.width,
                p.box.y1 / self.height,
                p.box.x2 / self.width,
                p.box.y2 / self.height,
            )
            for p in people
        ]
        if not boxes or surface.area <= 0:
            return 0.0
        return float(surface.shape.intersection(unary_union(boxes)).area / surface.area)

    def _mask(self, tid: str, surface: Polygon) -> npt.NDArray[np.bool_]:
        if tid not in self._masks:
            mask = np.zeros((self.height, self.width), np.uint8)
            cv2.fillPoly(mask, [surface.to_pixels(self.width, self.height)], 1)
            self._masks[tid] = mask.astype(bool)
        return self._masks[tid]

    def _patch(self, tid: str, surface: Polygon, image: Image) -> npt.NDArray[np.float32]:
        """Tabletop grey levels, normalised (zero mean, unit variance: lighting)."""
        grey = cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (5, 5), 0)
        values = grey[self._mask(tid, surface)].astype(np.float32)
        return (values - values.mean()) / (values.std() + 1e-6)

    def _difference(self, tid: str, surface: Polygon, image: Image) -> float | None:
        reference = self._memory[tid].reference
        if reference is None:
            return None
        return float(np.abs(self._patch(tid, surface, image) - reference).mean())
