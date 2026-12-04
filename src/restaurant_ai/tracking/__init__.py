"""Person tracking, motion and dwell time (Module 2.3)."""

from restaurant_ai.tracking.camera_motion import CameraMotion
from restaurant_ai.tracking.config import TrackerType, TrackingConfig, load_tracking_config
from restaurant_ai.tracking.motion import MotionEstimator, Track, relative_shift, shift
from restaurant_ai.tracking.pipeline import PeopleTracking
from restaurant_ai.tracking.tracker import PersonTracker, TrackedDetection

__all__ = [
    "CameraMotion",
    "MotionEstimator",
    "PeopleTracking",
    "PersonTracker",
    "Track",
    "TrackedDetection",
    "TrackerType",
    "TrackingConfig",
    "load_tracking_config",
    "relative_shift",
    "shift",
]
