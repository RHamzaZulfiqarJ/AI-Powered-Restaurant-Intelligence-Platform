"""Tracking configuration (``config/tracking.json``).

All durations are in **seconds**, never frames, so behaviour is the same at any
processing rate (1, 3 or 5 FPS, or a full-rate recording). Motion thresholds are
fractions of the person's **box height**, so they hold for any camera distance.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir


class TrackerType(StrEnum):
    BYTETRACK = "bytetrack"
    BOTSORT = "botsort"  # used without ReID and without camera-motion compensation (fixed CCTV)


class TrackingConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    tracker: TrackerType = TrackerType.BYTETRACK

    # association (Ultralytics tracker parameters)
    track_high_thresh: float = Field(default=0.25, gt=0, le=1)
    track_low_thresh: float = Field(default=0.1, ge=0, le=1)
    new_track_thresh: float = Field(default=0.25, gt=0, le=1)
    match_thresh: float = Field(default=0.9, gt=0, le=1)
    fuse_score: bool = False
    lost_seconds: float = Field(
        default=4.0, gt=0, description="How long a lost track can be re-found with the same id"
    )

    # motion
    keypoint_confidence: float = Field(default=0.5, gt=0, lt=1)
    min_shared_keypoints: int = Field(default=3, ge=1, le=17)
    speed_window_seconds: float = Field(default=1.0, gt=0)
    stationary_window_seconds: float = Field(
        default=2.0, gt=0, description="Time at a place before the person counts as stationary"
    )
    stationary_radius: float = Field(
        default=0.3, gt=0, description="Max distance from the place, in box heights"
    )
    compensate_camera_motion: bool = Field(
        default=False, description="Estimate camera drift/shake; not needed for fixed CCTV"
    )
    notes: str = ""

    def lost_frames(self, fps: float) -> int:
        """``lost_seconds`` at a processing rate of ``fps``."""
        if fps <= 0:
            raise ValueError(f"fps must be > 0, got {fps}")
        return max(1, round(self.lost_seconds * fps))


def load_tracking_config(path: Path | None = None) -> TrackingConfig:
    path = path or config_dir() / "tracking.json"
    return TrackingConfig.model_validate_json(path.read_text(encoding="utf-8"))
