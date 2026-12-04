"""Rule-based sitting / standing classification (Module 2.4).

Evidence, strongest first:

1. **Legs** (a hip and the knee on the same side visible): the *bend* between torso
   and thigh. A standing person's thigh continues the torso (bend near 0); a seated
   person's thigh is bent away from it (about 90 from the side, less when the
   thigh points towards the camera, but still clearly bent). Between the two
   thresholds the pose is ambiguous. The knee angle (needs the ankle) is a
   cross-check: a person bending forward over a table has a large bend but
   straight knees, and is *not* classified as sitting.
2. **Motion**: a person walking (``walking_speed`` box heights per second or more)
   is standing. Valid only for a stable camera (fixed CCTV, or drift compensated):
   on a shaking or handheld camera even seated people appear to move, so
   ``use_motion`` can be switched off per camera.
3. Otherwise **Unknown**. Legs hidden by the table are the normal case for seated
   customers; the seat zone and dwell (Modules 2.3, 2.6) then carry the decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir
from restaurant_ai.detection.types import Detection
from restaurant_ai.posture.features import PoseFeatures, pose_features
from restaurant_ai.table_mapping.model import SeatType

PERCHED_SEATS = frozenset({SeatType.STOOL})
"""Seats where a sitting person's thigh can hang almost straight down (risk MR-19):
a straight thigh is no evidence of standing there."""


class Posture(StrEnum):
    SITTING = "sitting"
    STANDING = "standing"
    UNKNOWN = "unknown"


class Evidence(StrEnum):
    LEGS = "legs"
    MOTION = "motion"
    NONE = "none"


class PostureThresholds(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    keypoint_confidence: float = Field(default=0.5, gt=0, lt=1)
    standing_max_bend: float = Field(default=25.0, ge=0, le=180)
    sitting_min_bend: float = Field(default=45.0, ge=0, le=180)
    straight_knee: float = Field(default=160.0, ge=0, le=180, description="Knee at least this")
    bent_knee: float = Field(default=130.0, ge=0, le=180, description="Knee at most this")
    walking_speed: float = Field(default=0.5, gt=0, description="Box heights per second")
    use_motion: bool = Field(default=True, description="Off for cameras that are not stable")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.standing_max_bend >= self.sitting_min_bend:
            raise ValueError("standing_max_bend must be < sitting_min_bend")
        if self.bent_knee >= self.straight_knee:
            raise ValueError("bent_knee must be < straight_knee")
        return self


class PostureConfig(BaseModel):
    """Contents of ``config/posture.json``: defaults plus optional per-camera overrides."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    default: PostureThresholds = PostureThresholds()
    per_camera: dict[str, PostureThresholds] = Field(default_factory=dict)
    memory_seconds: float = Field(
        default=10.0, gt=0, description="How long a leg-based posture vote is kept"
    )
    min_votes: int = Field(
        default=1, ge=1, description="Decided frames needed before a track has a posture"
    )
    motion_memory_seconds: float = Field(
        default=2.0, gt=0, description="How long a 'walking' vote is kept (it describes the moment)"
    )
    notes: str = ""

    def for_camera(self, camera_id: str) -> PostureThresholds:
        return self.per_camera.get(camera_id, self.default)


def load_posture_config(path: Path | None = None) -> PostureConfig:
    path = path or config_dir() / "posture.json"
    return PostureConfig.model_validate_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True, slots=True)
class PostureEstimate:
    posture: Posture
    confidence: float  # 0.5 = barely decided, 1.0 = clear; 0 for UNKNOWN
    reason: str
    features: PoseFeatures = field(compare=False)
    evidence: Evidence = Evidence.NONE


def _scaled(margin: float, span: float) -> float:
    """0.6 at the threshold, rising to 1.0 one ``span`` beyond it."""
    return round(0.6 + 0.4 * min(1.0, max(0.0, margin / span)), 3)


def classify(
    det: Detection,
    thresholds: PostureThresholds,
    *,
    speed: float | None = None,
    seat_type: SeatType | None = None,
) -> PostureEstimate:
    """Posture of one person in one frame. ``speed`` (box heights/s) from tracking."""
    t = thresholds
    f = pose_features(det, t.keypoint_confidence)
    walking = t.use_motion and speed is not None and speed >= t.walking_speed

    legs: Posture | None = None
    reason, confidence = "", 0.0
    knee_straight = f.knee_angle is not None and f.knee_angle >= t.straight_knee
    knee_bent = f.knee_angle is not None and f.knee_angle <= t.bent_knee
    if f.bend is not None:
        if f.bend <= t.standing_max_bend:
            if knee_bent:
                return PostureEstimate(Posture.UNKNOWN, 0.0, "thigh straight but knee bent", f)
            if seat_type in PERCHED_SEATS:
                return PostureEstimate(Posture.UNKNOWN, 0.0, "thigh straight on a high seat", f)
            legs, reason = Posture.STANDING, "thigh in line with torso"
            confidence = _scaled(t.standing_max_bend - f.bend, t.standing_max_bend)
        elif f.bend >= t.sitting_min_bend:
            if knee_straight:
                return PostureEstimate(Posture.UNKNOWN, 0.0, "bent at the hip, knee straight", f)
            legs, reason = Posture.SITTING, "thigh bent from torso"
            confidence = _scaled(f.bend - t.sitting_min_bend, t.sitting_min_bend)
        elif not walking:
            return PostureEstimate(Posture.UNKNOWN, 0.0, "ambiguous bend", f)
    elif f.knee_angle is not None:  # thigh visible but no torso: knee alone
        if knee_straight:
            legs, reason, confidence = Posture.STANDING, "knee straight", 0.6
        elif knee_bent:
            legs, reason, confidence = Posture.SITTING, "knee bent", 0.6

    if walking:
        if legs is Posture.SITTING:
            return PostureEstimate(Posture.UNKNOWN, 0.0, "legs sitting but moving", f)
        return PostureEstimate(
            Posture.STANDING, max(confidence, 0.8), "walking", f, Evidence.MOTION
        )
    if legs is not None:
        return PostureEstimate(legs, confidence, reason, f, Evidence.LEGS)
    return PostureEstimate(
        Posture.UNKNOWN, 0.0, "legs not visible" if not f.legs_visible else "no torso", f
    )
