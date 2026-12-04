"""Velocity, stationarity and dwell per track (Module 2.3, improvement I-01).

Movement between two observations
    Measured on the **torso** (shoulders and hips) when at least two torso keypoints
    are visible in both observations: the median shift of those points. A person who
    talks, turns their head or reaches for a glass does not move their torso much.
    Otherwise the median shift of all shared keypoints (at least
    ``min_shared_keypoints``), and as a last resort the shift of the box centre.
    Movement is expressed in **box heights**, so thresholds hold at any camera
    distance, and relative to the scene: a known camera offset
    (:class:`~restaurant_ai.tracking.camera_motion.CameraMotion`) is subtracted.

Stationary and dwell
    A *still period* starts at some observation (its **place**). It continues while
    the person stays within ``stationary_radius`` box heights of that place; moving
    further starts a new period at the new position. The person is **stationary**
    once the period has lasted ``stationary_window_seconds``, and ``stationary_since``
    is the start of the period, so dwell includes the settling time. Gestures and
    leaning stay inside the radius; walking (about 0.5 to 1 box height per second)
    leaves it within a second. Periods survive short gaps: the tracker re-finds the
    person with the same id.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

from restaurant_ai.detection.types import BoundingBox, CocoKeypoint, Detection, Keypoints
from restaurant_ai.tracking.config import TrackingConfig
from restaurant_ai.tracking.tracker import TrackedDetection

_EPS = 1e-6
Offset = tuple[float, float]
NO_OFFSET: Offset = (0.0, 0.0)

TORSO = np.zeros(17, dtype=bool)
TORSO[
    [
        CocoKeypoint.LEFT_SHOULDER,
        CocoKeypoint.RIGHT_SHOULDER,
        CocoKeypoint.LEFT_HIP,
        CocoKeypoint.RIGHT_HIP,
    ]
] = True
MIN_TORSO_POINTS = 2


def shift(
    a: Detection, b: Detection, *, keypoint_confidence: float = 0.5, min_shared: int = 3
) -> tuple[float, float]:
    """Movement (dx, dy) in image pixels from observation ``a`` to observation ``b``."""
    ka, kb = a.keypoints, b.keypoints
    if ka is not None and kb is not None:
        both = (ka.confidence >= keypoint_confidence) & (kb.confidence >= keypoint_confidence)
        for mask, needed in ((both & TORSO, MIN_TORSO_POINTS), (both, min_shared)):
            if int(mask.sum()) >= needed:
                d = kb.xy[mask] - ka.xy[mask]
                return float(np.median(d[:, 0])), float(np.median(d[:, 1]))
    (ax, ay), (bx, by) = a.box.center, b.box.center
    return bx - ax, by - ay


@dataclass(frozen=True, slots=True)
class _Sample:
    timestamp: datetime
    detection: Detection
    offset: Offset  # camera offset when observed


def _scene_distance(a: _Sample, b: _Sample, config: TrackingConfig) -> tuple[float, float]:
    """(pixels, box heights) the person moved in the scene from ``a`` to ``b``."""
    dx, dy = shift(
        a.detection,
        b.detection,
        keypoint_confidence=config.keypoint_confidence,
        min_shared=config.min_shared_keypoints,
    )
    dx -= b.offset[0] - a.offset[0]
    dy -= b.offset[1] - a.offset[1]
    pixels = float(np.hypot(dx, dy))
    height = (a.detection.box.height + b.detection.box.height) / 2
    return pixels, pixels / height if height > 0 else 0.0


def relative_shift(
    a: Detection,
    b: Detection,
    config: TrackingConfig,
    *,
    offsets: tuple[Offset, Offset] = (NO_OFFSET, NO_OFFSET),
) -> float:
    """Scene movement from ``a`` to ``b`` in box heights (mean height of the two)."""
    sa = _Sample(datetime.min, a, offsets[0])
    sb = _Sample(datetime.min, b, offsets[1])
    return _scene_distance(sa, sb, config)[1]


@dataclass(frozen=True, slots=True)
class Track:
    """One tracked person at one moment."""

    track_id: int
    detection: Detection
    timestamp: datetime
    first_seen: datetime
    velocity: tuple[float, float] | None  # scene pixels per second; None until there is history
    speed: float | None  # box heights per second
    stationary_since: datetime | None
    place_since: datetime | None = None  # start of the current still period, settled or not

    @property
    def box(self) -> BoundingBox:
        return self.detection.box

    @property
    def keypoints(self) -> Keypoints | None:
        return self.detection.keypoints

    @property
    def is_stationary(self) -> bool:
        return self.stationary_since is not None

    @property
    def age_seconds(self) -> float:
        return (self.timestamp - self.first_seen).total_seconds()

    @property
    def stationary_seconds(self) -> float:
        """Dwell: how long the person has been at their current place (0 while moving)."""
        if self.stationary_since is None:
            return 0.0
        return (self.timestamp - self.stationary_since).total_seconds()


@dataclass(slots=True)
class _History:
    first_seen: datetime
    place: _Sample  # start of the current still period
    recent: deque[_Sample] = field(default_factory=deque)  # for velocity


class MotionEstimator:
    """Turns tracked detections into :class:`Track` objects with motion and dwell."""

    def __init__(self, config: TrackingConfig) -> None:
        self.config = config
        self._history: dict[int, _History] = {}
        self._last: datetime | None = None

    def update(
        self,
        timestamp: datetime,
        tracked: Sequence[TrackedDetection],
        camera_offset: Offset = NO_OFFSET,
    ) -> tuple[Track, ...]:
        if self._last is not None and timestamp < self._last:
            self._history.clear()  # time went backwards (replay restarted): start over
        self._last = timestamp
        out = tuple(
            self._update_one(_Sample(timestamp, t.detection, camera_offset), t.track_id)
            for t in tracked
        )
        expiry = self.config.lost_seconds + self.config.speed_window_seconds
        stale = [
            k
            for k, h in self._history.items()
            if (timestamp - h.recent[-1].timestamp).total_seconds() > expiry
        ]
        for track_id in stale:
            del self._history[track_id]
        return out

    def _update_one(self, now: _Sample, track_id: int) -> Track:
        cfg = self.config
        ts = now.timestamp
        h = self._history.get(track_id)
        if h is None:
            h = self._history[track_id] = _History(first_seen=ts, place=now)

        # velocity: against the oldest observation inside the speed window
        velocity, speed = None, None
        ref = next(
            (
                s
                for s in h.recent
                if (ts - s.timestamp).total_seconds() <= cfg.speed_window_seconds + _EPS
            ),
            None,
        )
        if ref is not None and ts > ref.timestamp:
            dt = (ts - ref.timestamp).total_seconds()
            dx, dy = shift(
                ref.detection,
                now.detection,
                keypoint_confidence=cfg.keypoint_confidence,
                min_shared=cfg.min_shared_keypoints,
            )
            dx -= now.offset[0] - ref.offset[0]
            dy -= now.offset[1] - ref.offset[1]
            velocity = (dx / dt, dy / dt)
            speed = _scene_distance(ref, now, cfg)[1] / dt
        h.recent.append(now)
        while len(h.recent) > 1 and (
            (ts - h.recent[0].timestamp).total_seconds() > cfg.speed_window_seconds + _EPS
        ):
            h.recent.popleft()

        # dwell: still period anchored at a place
        if _scene_distance(h.place, now, cfg)[1] > cfg.stationary_radius:
            h.place = now  # moved away: a new still period starts here
        settled = (ts - h.place.timestamp).total_seconds() >= cfg.stationary_window_seconds - _EPS
        stationary_since = h.place.timestamp if settled else None
        return Track(
            track_id,
            now.detection,
            ts,
            h.first_seen,
            velocity,
            speed,
            stationary_since,
            place_since=h.place.timestamp,
        )

    def reset(self) -> None:
        self._history.clear()
        self._last = None
