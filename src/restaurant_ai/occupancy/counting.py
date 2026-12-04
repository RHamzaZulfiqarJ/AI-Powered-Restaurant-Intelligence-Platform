"""People counting: per-frame count rule and temporal smoothing (Module 1.5).

Per frame
    A person counts if its confidence is at least ``min_confidence``. Boxes overlapping
    a higher-confidence box above ``duplicate_iou`` are counted once — a safety net for
    duplicate detections (Module 1.2: the NMS head produced none on the test footage,
    the NMS-free head produced 113 pairs). Since Module 2.2 the repository config sets
    ``duplicate_iou`` to 1.0 (rule off): box overlap alone can merge two real people,
    and duplicates are removed beforehand by the pose-aware filter
    (:mod:`restaurant_ai.detection.dedup`).

Over time
    :class:`CountSmoother` reports the rolling **median** of the raw counts in a causal
    time window (seconds, not frames, so behaviour does not depend on the processing
    rate). A median ignores single-frame misses and false detections entirely, and
    follows a real change after about half the window.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir

logger = logging.getLogger(__name__)

Box = tuple[float, float, float, float]


class CountingConfig(BaseModel):
    """Contents of ``config/counting.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    min_confidence: float = Field(default=0.25, ge=0, le=1)
    duplicate_iou: float = Field(default=0.7, gt=0, le=1)
    window_seconds: float = Field(default=2.0, ge=0)
    max_gap_seconds: float = Field(default=5.0, gt=0)
    notes: str = ""

    def smoother(self) -> CountSmoother:
        return CountSmoother(self.window_seconds, max_gap_seconds=self.max_gap_seconds)


def load_counting_config(path: Path | None = None) -> CountingConfig:
    path = path or config_dir() / "counting.json"
    return CountingConfig.model_validate_json(path.read_text(encoding="utf-8"))


def count_people(
    boxes: Sequence[Box],
    confidences: Sequence[float],
    *,
    min_confidence: float,
    duplicate_iou: float = 0.7,
) -> int:
    """Number of distinct people in one frame (greedy, highest confidence first)."""
    if len(boxes) != len(confidences):
        raise ValueError(f"{len(boxes)} boxes but {len(confidences)} confidences")
    order = sorted(
        (i for i, c in enumerate(confidences) if c >= min_confidence),
        key=lambda i: confidences[i],
        reverse=True,
    )
    kept: list[Box] = []
    for i in order:
        if all(_iou(boxes[i], k) <= duplicate_iou for k in kept):
            kept.append(boxes[i])
    return len(kept)


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


@dataclass(frozen=True, slots=True)
class CountEstimate:
    timestamp: datetime
    raw: int
    smoothed: int
    samples: int  # raw counts in the window (1 right after start or a reset)


class CountSmoother:
    """Causal rolling median of raw counts over the last ``window_seconds``.

    * ``window_seconds = 0`` passes raw counts through.
    * Half-integer medians (even number of samples) keep the previous output if it is
      one of the two middle values, otherwise round up — no flip-flopping on ties.
    * A gap longer than ``max_gap_seconds`` (camera outage, skipped footage) or a
      timestamp going backwards restarts the window: stale counts never leak forward.
    """

    def __init__(self, window_seconds: float, *, max_gap_seconds: float | None = 5.0) -> None:
        if window_seconds < 0:
            raise ValueError(f"window_seconds must be >= 0, got {window_seconds}")
        if max_gap_seconds is not None and max_gap_seconds <= 0:
            raise ValueError(f"max_gap_seconds must be > 0, got {max_gap_seconds}")
        self.window_seconds = window_seconds
        self.max_gap_seconds = max_gap_seconds
        self._samples: deque[tuple[datetime, int]] = deque()
        self._last: int | None = None

    def reset(self) -> None:
        self._samples.clear()
        self._last = None

    def update(self, timestamp: datetime, raw: int) -> CountEstimate:
        if raw < 0:
            raise ValueError(f"raw count must be >= 0, got {raw}")
        if self._samples:
            gap = (timestamp - self._samples[-1][0]).total_seconds()
            if gap < 0:
                logger.warning("Timestamp went back %.3f s; restarting count window", -gap)
                self.reset()
            elif self.max_gap_seconds is not None and gap > self.max_gap_seconds:
                logger.info("%.1f s gap in counts; restarting count window", gap)
                self.reset()
        self._samples.append((timestamp, raw))
        while (timestamp - self._samples[0][0]).total_seconds() > self.window_seconds:
            self._samples.popleft()

        median = float(np.median([c for _, c in self._samples]))
        low, high = math.floor(median), math.ceil(median)
        last = self._last
        smoothed = last if low != high and last is not None and last in (low, high) else high
        self._last = smoothed
        return CountEstimate(timestamp, raw, smoothed, len(self._samples))
