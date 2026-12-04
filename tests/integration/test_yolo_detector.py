"""Integration tests for the real YOLO wrapper (needs weights; downloads yolo26n if missing)."""

from __future__ import annotations

import numpy as np
import pytest

from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.types import NUM_KEYPOINTS
from restaurant_ai.detection.yolo import YoloDetector

pytestmark = [pytest.mark.integration, pytest.mark.slow]

CLIP = data_dir() / "raw" / "public_mixkit" / "mixkit_4385-1080.mp4"


@pytest.fixture(scope="module")
def frame() -> np.ndarray:
    if not CLIP.is_file():
        pytest.skip(f"{CLIP} not available (public evaluation footage is not committed)")
    import cv2

    capture = cv2.VideoCapture(str(CLIP))
    capture.set(cv2.CAP_PROP_POS_FRAMES, 112)
    ok, image = capture.read()
    capture.release()
    assert ok
    return np.ascontiguousarray(image)


@pytest.mark.parametrize("nms_free", [False, True])
def test_detect_finds_people(frame: np.ndarray, nms_free: bool) -> None:
    detector = YoloDetector(
        ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, nms_free=nms_free)
    )
    result = detector.predict(frame)
    assert (result.image_width, result.image_height) == (1920, 1080)
    assert len(result.people) >= 3  # frame 112 has 4 clearly seated people
    for det in result.detections:
        assert 0 <= det.box.x1 <= det.box.x2 <= 1920
        assert 0.25 <= det.confidence <= 1.0
    assert result.timing.inference_ms > 0


def test_pose_returns_keypoints(frame: np.ndarray) -> None:
    detector = YoloDetector(ModelSpec(weights="yolo26n-pose.pt", task=ModelTask.POSE))
    people = detector.predict(frame).people
    assert people
    assert all(
        p.keypoints is not None and p.keypoints.xy.shape == (NUM_KEYPOINTS, 2) for p in people
    )


def test_candidates_do_not_change_counted_detections(frame: np.ndarray) -> None:
    spec = ModelSpec(weights="yolo26n-pose.pt", task=ModelTask.POSE)
    plain = YoloDetector(spec).predict(frame)
    with_candidates = YoloDetector(spec, candidate_conf=0.05).predict(frame)
    assert plain.candidates == ()
    assert len(with_candidates.detections) == len(plain.detections)
    np.testing.assert_allclose(  # same boxes; tolerance only for GPU float non-determinism
        [d.box.as_tuple() for d in with_candidates.detections],
        [d.box.as_tuple() for d in plain.detections],
        atol=0.5,
    )
    assert all(0.05 <= d.confidence < spec.conf for d in with_candidates.candidates)


def test_rejects_bad_frame() -> None:
    detector = YoloDetector(ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, device="cpu"))
    with pytest.raises(ValueError, match="BGR uint8"):
        detector.predict(np.zeros((10, 10), dtype=np.uint8))


def test_empty_frame_has_no_people() -> None:
    detector = YoloDetector(ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, device="cpu"))
    assert detector.predict(np.zeros((480, 640, 3), dtype=np.uint8)).people == ()


def test_close_releases_and_blocks_further_use() -> None:
    detector = YoloDetector(ModelSpec(weights="yolo26n.pt", task=ModelTask.DETECT, device="cpu"))
    detector.close()
    detector.close()  # idempotent
    with pytest.raises(RuntimeError, match="closed"):
        detector.predict(np.zeros((480, 640, 3), dtype=np.uint8))
