"""Face anonymisation for any image that leaves the inference process (I-16).

Two independent sources of face regions are combined (defence in depth):

1. **Pose-derived head regions** for every detected person: the union of the box
   around visible face keypoints (nose, eyes, ears) and the estimated head area
   at the top of the person box. The union matters for profiles and partial
   views, where only one or two face keypoints are visible.
2. **YuNet face detections** (optional, recommended for all published output):
   catches faces of people the pose model did not detect at all.

The policy errs on the side of blurring: an extra blurred region is harmless,
a missed face is a privacy failure.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import Protocol

import cv2
import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import BoundingBox, CocoKeypoint, Detection

FACE_KEYPOINTS = (
    CocoKeypoint.NOSE,
    CocoKeypoint.LEFT_EYE,
    CocoKeypoint.RIGHT_EYE,
    CocoKeypoint.LEFT_EAR,
    CocoKeypoint.RIGHT_EAR,
)
# Low on purpose: a missed face is a privacy failure, an extra blur is harmless.
FACE_KEYPOINT_MIN_CONF = 0.3
DETECTED_FACE_PADDING = 0.35  # grow detector boxes by 35 % per side (hair, chin, ears)


class BlurMethod(StrEnum):
    PIXELATE = "pixelate"
    GAUSSIAN = "gaussian"


class FaceDetector(Protocol):
    def detect(self, image: Image) -> list[BoundingBox]: ...


def _clip(box: tuple[float, float, float, float], width: int, height: int) -> BoundingBox | None:
    x1, y1, x2, y2 = box
    x1, x2 = max(0.0, x1), min(float(width), x2)
    y1, y2 = max(0.0, y1), min(float(height), y2)
    if x2 - x1 < 1 or y2 - y1 < 1:
        return None
    return BoundingBox(x1, y1, x2, y2)


def _keypoint_face_box(person: Detection) -> tuple[float, float, float, float] | None:
    kp = person.keypoints
    if kp is None:
        return None
    points = np.array(
        [kp.point(p) for p in FACE_KEYPOINTS if kp.is_visible(p, FACE_KEYPOINT_MIN_CONF)],
        dtype=np.float64,
    )
    if not len(points):
        return None
    cx, cy = points.mean(axis=0)
    spread = float(np.ptp(points, axis=0).max()) if len(points) > 1 else 0.0
    box = person.box
    # Head ≈ 2.2x the spread of facial landmarks; never smaller than ~1/3 of the body width
    # (one visible landmark) or larger than the body box.
    size = min(max(2.2 * spread, 0.34 * box.width, 12.0), box.width)
    half = size / 2
    return (cx - half, cy - half * 1.2, cx + half, cy + half * 0.9)


def _head_estimate_box(person: Detection) -> tuple[float, float, float, float]:
    box = person.box
    head_h = min(0.35 * box.height, 0.6 * box.width)
    cx = (box.x1 + box.x2) / 2
    half_w = 0.32 * box.width
    return (cx - half_w, box.y1, cx + half_w, box.y1 + head_h)


def face_region(person: Detection, image_width: int, image_height: int) -> BoundingBox | None:
    """Head region to anonymise for one detected person (union of both estimates), clipped."""
    head = _head_estimate_box(person)
    face = _keypoint_face_box(person)
    if face is not None:
        head = (
            min(head[0], face[0]),
            min(head[1], face[1]),
            max(head[2], face[2]),
            max(head[3], face[3]),
        )
    return _clip(head, image_width, image_height)


def _pad(box: BoundingBox, ratio: float, width: int, height: int) -> BoundingBox | None:
    dx, dy = box.width * ratio, box.height * ratio
    return _clip((box.x1 - dx, box.y1 - dy, box.x2 + dx, box.y2 + dy), width, height)


def _anonymise(roi: Image, method: BlurMethod) -> Image:
    h, w = roi.shape[:2]
    if method is BlurMethod.PIXELATE:
        blocks = max(1, min(w, h) // 8)  # ~8 coarse blocks across the face → unrecognisable
        small = cv2.resize(
            roi, (max(1, w // blocks), max(1, h // blocks)), interpolation=cv2.INTER_AREA
        )
        restored = cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)
        return np.asarray(restored, dtype=np.uint8)
    kernel = max(3, (min(w, h) // 2) | 1)  # odd, ~half the region size
    return np.asarray(cv2.GaussianBlur(roi, (kernel, kernel), 0), dtype=np.uint8)


def _apply(image: Image, regions: Sequence[BoundingBox], method: BlurMethod) -> None:
    for region in regions:
        x1, y1 = int(region.x1), int(region.y1)
        x2, y2 = int(np.ceil(region.x2)), int(np.ceil(region.y2))
        image[y1:y2, x1:x2] = _anonymise(image[y1:y2, x1:x2], method)


def blur_faces(
    image: Image, people: Iterable[Detection], method: BlurMethod = BlurMethod.PIXELATE
) -> list[BoundingBox]:
    """Anonymise pose-derived head regions **in place**. Returns the regions blurred."""
    height, width = image.shape[:2]
    regions = [r for p in people if (r := face_region(p, width, height)) is not None]
    _apply(image, regions, method)
    return regions


class PrivacyFilter:
    """Anonymises faces using pose head regions plus an optional face detector."""

    def __init__(
        self,
        method: BlurMethod = BlurMethod.PIXELATE,
        face_detector: FaceDetector | None = None,
    ) -> None:
        self.method = method
        self.face_detector = face_detector
        self.last_ms = 0.0  # time of the last apply() (4.1 profiling)

    def apply(self, image: Image, people: Sequence[Detection]) -> list[BoundingBox]:
        """Anonymise **in place**; returns every region blurred."""
        started = time.perf_counter()
        height, width = image.shape[:2]
        regions = [r for p in people if (r := face_region(p, width, height)) is not None]
        if self.face_detector is not None:
            # Detect on the original pixels (before any blur is applied).
            for face in self.face_detector.detect(image):
                padded = _pad(face, DETECTED_FACE_PADDING, width, height)
                if padded is not None:
                    regions.append(padded)
        _apply(image, regions, self.method)
        self.last_ms = (time.perf_counter() - started) * 1000
        return regions
