from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.types import (
    NUM_KEYPOINTS,
    BoundingBox,
    CocoClass,
    CocoKeypoint,
    Detection,
    DetectionResult,
    InferenceTiming,
    Keypoints,
)


class TestBoundingBox:
    def test_geometry(self) -> None:
        box = BoundingBox(10, 20, 30, 60)
        assert (box.width, box.height, box.area) == (20, 40, 800)
        assert box.center == (20, 40)
        assert box.bottom_center == (20, 60)

    def test_invalid_rejected(self) -> None:
        with pytest.raises(ValueError, match="Invalid box"):
            BoundingBox(30, 0, 10, 10)

    def test_iou_identical_disjoint_partial(self) -> None:
        a = BoundingBox(0, 0, 10, 10)
        assert a.iou(a) == pytest.approx(1.0)
        assert a.iou(BoundingBox(20, 20, 30, 30)) == 0.0
        assert a.iou(BoundingBox(5, 0, 15, 10)) == pytest.approx(50 / 150)

    def test_degenerate_box_iou_is_zero(self) -> None:
        point = BoundingBox(1, 1, 1, 1)
        assert point.iou(point) == 0.0


class TestKeypoints:
    def test_shape_validated(self) -> None:
        with pytest.raises(ValueError, match="Expected"):
            Keypoints(np.zeros((5, 2), np.float32), np.zeros(5, np.float32))

    def test_visibility(self) -> None:
        conf = np.zeros(NUM_KEYPOINTS, np.float32)
        conf[CocoKeypoint.LEFT_HIP] = 0.9
        kp = Keypoints(np.zeros((NUM_KEYPOINTS, 2), np.float32), conf)
        assert kp.is_visible(CocoKeypoint.LEFT_HIP, 0.5)
        assert not kp.is_visible(CocoKeypoint.RIGHT_HIP, 0.5)


def test_result_filters_people() -> None:
    person = Detection(0, "person", 0.9, BoundingBox(0, 0, 1, 1))
    chair = Detection(int(CocoClass.CHAIR), "chair", 0.8, BoundingBox(0, 0, 1, 1))
    result = DetectionResult((person, chair), 100, 100, InferenceTiming(1, 2, 3), "m")
    assert result.people == (person,)
    assert result.of_class(CocoClass.CHAIR) == (chair,)
    assert result.timing.total_ms == 6


def test_people_to_anonymise_includes_person_candidates_only() -> None:
    sure = Detection(0, "person", 0.9, BoundingBox(0, 0, 1, 1))
    unsure = Detection(0, "person", 0.1, BoundingBox(2, 2, 3, 3))
    chair = Detection(int(CocoClass.CHAIR), "chair", 0.1, BoundingBox(0, 0, 1, 1))
    result = DetectionResult(
        (sure,), 100, 100, InferenceTiming(1, 2, 3), "m", candidates=(unsure, chair)
    )
    assert result.people == (sure,)  # counting ignores candidates
    assert result.people_to_anonymise == (sure, unsure)


def test_split_by_confidence_boundary_and_order() -> None:
    from restaurant_ai.detection.yolo import split_by_confidence

    dets = [Detection(0, "person", c, BoundingBox(0, 0, 1, 1)) for c in (0.1, 0.25, 0.6, 0.2)]
    confident, candidates = split_by_confidence(dets, 0.25)
    assert [d.confidence for d in confident] == [0.25, 0.6]  # threshold is inclusive
    assert [d.confidence for d in candidates] == [0.1, 0.2]


class TestModelSpec:
    def test_name(self) -> None:
        spec = ModelSpec(weights="yolo26s.pt", task=ModelTask.DETECT, imgsz=960, nms_free=True)
        assert spec.name == "yolo26s@960/e2e"

    def test_pose_weights_require_pose_task(self) -> None:
        with pytest.raises(ValidationError, match="do not match task"):
            ModelSpec(weights="yolo26s-pose.pt", task=ModelTask.DETECT)
        with pytest.raises(ValidationError, match="do not match task"):
            ModelSpec(weights="yolo26s.pt", task=ModelTask.POSE)

    @pytest.mark.parametrize("imgsz", [100, 0, 5000])
    def test_imgsz_validated(self, imgsz: int) -> None:
        with pytest.raises(ValidationError):
            ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, imgsz=imgsz)

    def test_unknown_field_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, confidence=0.3)  # type: ignore[call-arg]

    def test_immutable(self) -> None:
        spec = ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT)
        with pytest.raises(ValidationError):
            spec.imgsz = 960  # type: ignore[misc]
