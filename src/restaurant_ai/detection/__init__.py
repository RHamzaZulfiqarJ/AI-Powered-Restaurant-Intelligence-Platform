"""Object and pose detection (Module 1.2 / 1.4)."""

from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.types import (
    BoundingBox,
    CocoClass,
    CocoKeypoint,
    Detection,
    DetectionResult,
    InferenceTiming,
    Keypoints,
)

__all__ = [
    "BoundingBox",
    "CocoClass",
    "CocoKeypoint",
    "Detection",
    "DetectionResult",
    "InferenceTiming",
    "Keypoints",
    "ModelSpec",
    "ModelTask",
]
