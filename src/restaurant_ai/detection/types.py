"""Framework-independent detection types.

Everything downstream (tracking, posture, occupancy) depends on these types,
never on Ultralytics objects, so the model backend can change without touching
business logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum

import numpy as np
import numpy.typing as npt


class CocoClass(IntEnum):
    """COCO class ids used by the platform."""

    PERSON = 0
    BOTTLE = 39
    WINE_GLASS = 40
    CUP = 41
    FORK = 42
    KNIFE = 43
    SPOON = 44
    BOWL = 45
    CHAIR = 56
    DINING_TABLE = 60


class CocoKeypoint(IntEnum):
    """Index of each of the 17 COCO body keypoints produced by YOLO pose models."""

    NOSE = 0
    LEFT_EYE = 1
    RIGHT_EYE = 2
    LEFT_EAR = 3
    RIGHT_EAR = 4
    LEFT_SHOULDER = 5
    RIGHT_SHOULDER = 6
    LEFT_ELBOW = 7
    RIGHT_ELBOW = 8
    LEFT_WRIST = 9
    RIGHT_WRIST = 10
    LEFT_HIP = 11
    RIGHT_HIP = 12
    LEFT_KNEE = 13
    RIGHT_KNEE = 14
    LEFT_ANKLE = 15
    RIGHT_ANKLE = 16


NUM_KEYPOINTS = len(CocoKeypoint)


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Axis-aligned box in absolute pixel coordinates (x1, y1) top-left, (x2, y2) bottom-right."""

    x1: float
    y1: float
    x2: float
    y2: float

    def __post_init__(self) -> None:
        if self.x2 < self.x1 or self.y2 < self.y1:
            raise ValueError(f"Invalid box coordinates: {self}")

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2)

    @property
    def bottom_center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2, self.y2)

    def intersection(self, other: BoundingBox) -> float:
        w = min(self.x2, other.x2) - max(self.x1, other.x1)
        h = min(self.y2, other.y2) - max(self.y1, other.y1)
        return max(0.0, w) * max(0.0, h)

    def iou(self, other: BoundingBox) -> float:
        inter = self.intersection(other)
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x1, self.y1, self.x2, self.y2)


@dataclass(frozen=True, slots=True)
class Keypoints:
    """17 COCO keypoints: ``xy`` is (17, 2) pixels, ``confidence`` is (17,) in [0, 1]."""

    xy: npt.NDArray[np.float32]
    confidence: npt.NDArray[np.float32]

    def __post_init__(self) -> None:
        if self.xy.shape != (NUM_KEYPOINTS, 2) or self.confidence.shape != (NUM_KEYPOINTS,):
            raise ValueError(
                f"Expected xy {(NUM_KEYPOINTS, 2)} and confidence {(NUM_KEYPOINTS,)}, "
                f"got {self.xy.shape} and {self.confidence.shape}"
            )

    def is_visible(self, point: CocoKeypoint, min_confidence: float) -> bool:
        return bool(self.confidence[point] >= min_confidence)

    def point(self, point: CocoKeypoint) -> tuple[float, float]:
        x, y = self.xy[point]
        return (float(x), float(y))


@dataclass(frozen=True, slots=True)
class Detection:
    class_id: int
    class_name: str
    confidence: float
    box: BoundingBox
    keypoints: Keypoints | None = None

    @property
    def is_person(self) -> bool:
        return self.class_id == CocoClass.PERSON


@dataclass(frozen=True, slots=True)
class InferenceTiming:
    """Per-stage latency in milliseconds as measured for a single frame."""

    preprocess_ms: float
    inference_ms: float
    postprocess_ms: float

    @property
    def total_ms(self) -> float:
        return self.preprocess_ms + self.inference_ms + self.postprocess_ms


@dataclass(frozen=True, slots=True)
class DetectionResult:
    """All detections for one frame."""

    detections: tuple[Detection, ...]
    image_width: int
    image_height: int
    timing: InferenceTiming
    model_name: str
    extras: dict[str, object] = field(default_factory=dict)
    candidates: tuple[Detection, ...] = ()
    """Detections scored below the model's operating ``conf`` (but above the candidate
    threshold). They are never counted or drawn; they exist so privacy filtering can
    also anonymise people the model is unsure about."""

    def of_class(self, class_id: int) -> tuple[Detection, ...]:
        return tuple(d for d in self.detections if d.class_id == class_id)

    @property
    def people(self) -> tuple[Detection, ...]:
        return self.of_class(CocoClass.PERSON)

    @property
    def people_to_anonymise(self) -> tuple[Detection, ...]:
        """Counted people plus low-confidence person candidates (privacy errs on the safe side)."""
        return self.people + tuple(d for d in self.candidates if d.class_id == CocoClass.PERSON)
