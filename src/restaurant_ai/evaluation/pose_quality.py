"""Keypoint usability metrics for posture classification (Module 1.2 step f).

Posture (Module 2.4) depends on hips and knees. For seated people these are
frequently hidden by tables, so we measure how often they are actually visible.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from restaurant_ai.detection.types import CocoKeypoint, Detection

HIPS = (CocoKeypoint.LEFT_HIP, CocoKeypoint.RIGHT_HIP)
KNEES = (CocoKeypoint.LEFT_KNEE, CocoKeypoint.RIGHT_KNEE)
SHOULDERS = (CocoKeypoint.LEFT_SHOULDER, CocoKeypoint.RIGHT_SHOULDER)


@dataclass(frozen=True, slots=True)
class KeypointVisibility:
    people: int
    shoulders_visible: int  # both shoulders
    hips_visible: int  # at least one hip
    hip_and_knee_visible: int  # at least one hip AND at least one knee
    mean_keypoints_visible: float

    def rate(self, count: int) -> float:
        return count / self.people if self.people else 0.0

    def as_dict(self) -> dict[str, float | int]:
        return {
            "people": self.people,
            "both_shoulders_rate": round(self.rate(self.shoulders_visible), 4),
            "hip_rate": round(self.rate(self.hips_visible), 4),
            "hip_and_knee_rate": round(self.rate(self.hip_and_knee_visible), 4),
            "mean_keypoints_visible": round(self.mean_keypoints_visible, 2),
        }


def keypoint_visibility(
    people: Iterable[Detection], min_confidence: float = 0.5
) -> KeypointVisibility:
    total = shoulders = hips = hip_knee = 0
    visible_sum = 0
    for person in people:
        kp = person.keypoints
        if kp is None:
            continue
        total += 1
        visible_sum += int((kp.confidence >= min_confidence).sum())
        has_shoulders = all(kp.is_visible(p, min_confidence) for p in SHOULDERS)
        has_hip = any(kp.is_visible(p, min_confidence) for p in HIPS)
        has_knee = any(kp.is_visible(p, min_confidence) for p in KNEES)
        shoulders += has_shoulders
        hips += has_hip
        hip_knee += has_hip and has_knee
    return KeypointVisibility(
        people=total,
        shoulders_visible=shoulders,
        hips_visible=hips,
        hip_and_knee_visible=hip_knee,
        mean_keypoints_visible=visible_sum / total if total else 0.0,
    )
