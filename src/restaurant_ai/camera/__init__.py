"""Camera ingestion: sources, latest-frame reader, replay, throttling (Module 1.3)."""

from restaurant_ai.camera.config import CameraConfig, CamerasConfig, load_cameras_config
from restaurant_ai.camera.reader import CameraReader
from restaurant_ai.camera.sources import OpenCvSource, SourceOpenError, VideoSource, build_source
from restaurant_ai.camera.throttle import FrameThrottle
from restaurant_ai.camera.types import CameraHealth, CameraStatus, Frame

__all__ = [
    "CameraConfig",
    "CameraHealth",
    "CameraReader",
    "CameraStatus",
    "CamerasConfig",
    "Frame",
    "FrameThrottle",
    "OpenCvSource",
    "SourceOpenError",
    "VideoSource",
    "build_source",
    "load_cameras_config",
]
