"""Sitting / standing classification (Module 2.4)."""

from restaurant_ai.posture.features import PoseFeatures, pose_features
from restaurant_ai.posture.rules import (
    Evidence,
    Posture,
    PostureConfig,
    PostureEstimate,
    PostureThresholds,
    classify,
    load_posture_config,
)
from restaurant_ai.posture.smoothing import PostureSmoother, TrackPosture

__all__ = [
    "Evidence",
    "PoseFeatures",
    "Posture",
    "PostureConfig",
    "PostureEstimate",
    "PostureSmoother",
    "PostureThresholds",
    "TrackPosture",
    "classify",
    "load_posture_config",
    "pose_features",
]
