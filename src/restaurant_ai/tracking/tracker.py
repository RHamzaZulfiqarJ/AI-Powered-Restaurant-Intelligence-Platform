"""Identity across frames: a thin wrapper around the Ultralytics trackers.

The tracker sees only boxes and scores (no image): CCTV cameras are fixed, so
camera-motion compensation is not needed, and no appearance (ReID) model runs.
That keeps tracking cheap and lets it be replayed on CPU from the detection log.

Each output keeps the **original detection** (box and keypoints as measured), not
the Kalman-smoothed box, so posture and seat logic work on real measurements.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import numpy as np
import numpy.typing as npt
from ultralytics.trackers.bot_sort import BOTSORT
from ultralytics.trackers.byte_tracker import BYTETracker

from restaurant_ai.detection.types import Detection
from restaurant_ai.tracking.config import TrackerType, TrackingConfig


@dataclass(frozen=True, slots=True)
class TrackedDetection:
    track_id: int
    detection: Detection


class _Boxes:
    """The minimal results interface the Ultralytics trackers read."""

    def __init__(self, xyxy: npt.NDArray[np.float32], conf: npt.NDArray[np.float32]) -> None:
        self.xyxy = xyxy
        self.conf = conf
        self.cls = np.zeros(len(conf), np.float32)

    @property
    def xywh(self) -> npt.NDArray[np.float32]:
        out = self.xyxy.copy()
        out[:, 2] = self.xyxy[:, 2] - self.xyxy[:, 0]
        out[:, 3] = self.xyxy[:, 3] - self.xyxy[:, 1]
        out[:, 0] = self.xyxy[:, 0] + out[:, 2] / 2
        out[:, 1] = self.xyxy[:, 1] + out[:, 3] / 2
        return out

    def __len__(self) -> int:
        return len(self.conf)

    def __getitem__(self, mask: npt.NDArray[np.bool_]) -> _Boxes:
        return _Boxes(self.xyxy[mask], self.conf[mask])


class PersonTracker:
    """Assigns a stable ``track_id`` to people, frame by frame.

    ``fps`` is the rate at which :meth:`update` is called; it converts the
    configured ``lost_seconds`` into the tracker's frame buffer.
    """

    def __init__(self, config: TrackingConfig, fps: float) -> None:
        self.config = config
        self.fps = fps
        args: dict[str, Any] = {
            "tracker_type": config.tracker.value,
            "track_high_thresh": config.track_high_thresh,
            "track_low_thresh": config.track_low_thresh,
            "new_track_thresh": config.new_track_thresh,
            "track_buffer": config.lost_frames(fps),
            "match_thresh": config.match_thresh,
            "fuse_score": config.fuse_score,
        }
        self._tracker: Any  # Ultralytics tracker (untyped library)
        if config.tracker is TrackerType.BOTSORT:
            args |= {
                "gmc_method": "none",
                "proximity_thresh": 0.5,
                "appearance_thresh": 0.8,
                "with_reid": False,
                "model": "auto",
            }
            self._tracker = BOTSORT(args=SimpleNamespace(**args))
        else:
            self._tracker = BYTETracker(args=SimpleNamespace(**args))  # type: ignore[no-untyped-call]

    def update(self, people: Sequence[Detection]) -> list[TrackedDetection]:
        """Track one frame. Returns the people that belong to a confirmed track, in input order.

        A person seen for the first time gets a track on its first frame only at the
        very start of a stream; later, a new track is confirmed on its second frame.
        """
        xyxy = np.array([p.box.as_tuple() for p in people], np.float32).reshape(-1, 4)
        conf = np.array([p.confidence for p in people], np.float32)
        rows = self._tracker.update(_Boxes(xyxy, conf))
        matched = sorted((int(r[7]), int(r[4])) for r in rows)  # (detection index, track id)
        return [TrackedDetection(track_id, people[i]) for i, track_id in matched]

    def reset(self) -> None:
        """Forget all tracks (e.g. after a long camera outage); ids restart at 1."""
        self._tracker.reset()
        self._tracker.reset_id()
