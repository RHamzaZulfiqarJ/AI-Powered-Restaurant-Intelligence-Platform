"""Tracking pipeline: detections in, :class:`Track` objects (id, motion, dwell) out."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from restaurant_ai.detection.types import Detection
from restaurant_ai.tracking.camera_motion import CameraMotion, Image
from restaurant_ai.tracking.config import TrackingConfig
from restaurant_ai.tracking.motion import NO_OFFSET, MotionEstimator, Offset, Track
from restaurant_ai.tracking.tracker import PersonTracker


class PeopleTracking:
    """Call :meth:`update` once per processed frame, at the processing rate ``fps``."""

    def __init__(self, config: TrackingConfig, fps: float) -> None:
        self.config = config
        self.tracker = PersonTracker(config, fps)
        self.motion = MotionEstimator(config)
        self.camera = CameraMotion() if config.compensate_camera_motion else None

    def update(
        self,
        timestamp: datetime,
        people: Sequence[Detection],
        *,
        image: Image | None = None,
        camera_offset: Offset | None = None,
    ) -> tuple[Track, ...]:
        """``camera_offset`` (if given) wins; otherwise it is estimated from ``image``
        when compensation is enabled, and zero for a fixed camera."""
        if camera_offset is None:
            camera_offset = NO_OFFSET
            if self.camera is not None and image is not None:
                camera_offset = self.camera.update(image)
        return self.motion.update(timestamp, self.tracker.update(people), camera_offset)

    def reset(self) -> None:
        self.tracker.reset()
        self.motion.reset()
        if self.camera is not None:
            self.camera.reset()
