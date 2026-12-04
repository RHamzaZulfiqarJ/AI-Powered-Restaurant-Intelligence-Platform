"""Scale-free pose features for sitting / standing (Module 2.4).

All lengths are relative to the person's own **torso** (shoulder midpoint to hip
midpoint), so they hold at any camera distance. Angles are in degrees.

``bend``        angle between the torso direction (shoulders -> hips) and the thigh
                (hip -> knee). About 0 for a standing person (the thigh continues
                the torso), about 90 for a seated person seen from the side.
``thigh_ratio`` thigh length / torso length. About 0.8 to 1.1 standing. A seated
                thigh pointing towards the camera is foreshortened (short).
``knee_angle``  hip-knee-ankle angle: about 180 standing, about 90 seated.

A side counts only if its hip and knee are visible; with both sides visible the
features are averaged. Without a visible thigh the leg features are ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from restaurant_ai.detection.types import CocoKeypoint as K
from restaurant_ai.detection.types import Detection

SIDES = (  # (hip, knee, ankle)
    (K.LEFT_HIP, K.LEFT_KNEE, K.LEFT_ANKLE),
    (K.RIGHT_HIP, K.RIGHT_KNEE, K.RIGHT_ANKLE),
)


@dataclass(frozen=True, slots=True)
class PoseFeatures:
    torso_length: float | None  # pixels
    thigh_ratio: float | None
    bend: float | None  # degrees
    knee_angle: float | None  # degrees
    aspect: float  # box height / width
    legs_visible: bool  # a hip and the knee on the same side

    def as_dict(self) -> dict[str, float | bool | None]:
        def r(v: float | None) -> float | None:
            return None if v is None else round(v, 3)

        return {
            "torso_length": r(self.torso_length),
            "thigh_ratio": r(self.thigh_ratio),
            "bend": r(self.bend),
            "knee_angle": r(self.knee_angle),
            "aspect": r(self.aspect),
            "legs_visible": self.legs_visible,
        }


def _angle(u: npt.NDArray[np.float64], v: npt.NDArray[np.float64]) -> float | None:
    nu, nv = float(np.linalg.norm(u)), float(np.linalg.norm(v))
    if nu == 0 or nv == 0:
        return None
    cos = float(np.clip(np.dot(u, v) / (nu * nv), -1.0, 1.0))
    return float(np.degrees(np.arccos(cos)))


def pose_features(det: Detection, min_confidence: float = 0.5) -> PoseFeatures:
    b = det.box
    aspect = b.height / b.width if b.width > 0 else 0.0
    kp = det.keypoints
    if kp is None:
        return PoseFeatures(None, None, None, None, aspect, False)
    xy = kp.xy.astype(np.float64)
    ok = kp.confidence >= min_confidence

    def mid(a: int, c: int) -> npt.NDArray[np.float64] | None:
        pts = [xy[i] for i in (a, c) if ok[i]]
        return np.mean(pts, axis=0) if pts else None

    shoulders = mid(K.LEFT_SHOULDER, K.RIGHT_SHOULDER)
    hips = mid(K.LEFT_HIP, K.RIGHT_HIP)
    torso = None if shoulders is None or hips is None else hips - shoulders
    torso_length = None if torso is None else float(np.linalg.norm(torso))
    if torso_length == 0:
        torso, torso_length = None, None

    ratios, bends, knees = [], [], []
    legs_visible = False
    for hip, knee, ankle in SIDES:
        if not (ok[hip] and ok[knee]):
            continue
        legs_visible = True
        thigh = xy[knee] - xy[hip]
        if torso is not None and torso_length:
            ratios.append(float(np.linalg.norm(thigh)) / torso_length)
            bend = _angle(torso, thigh)
            if bend is not None:
                bends.append(bend)
        if ok[ankle]:
            angle = _angle(xy[hip] - xy[knee], xy[ankle] - xy[knee])
            if angle is not None:
                knees.append(angle)
    return PoseFeatures(
        torso_length, _mean(ratios), _mean(bends), _mean(knees), aspect, legs_visible
    )


def _mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None
