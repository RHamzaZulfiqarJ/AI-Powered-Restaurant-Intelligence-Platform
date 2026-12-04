"""Pose-aware duplicate removal (Module 2.2) and detection log schema v2."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.dedup import (
    DedupConfig,
    Verdict,
    decide,
    load_dedup_config,
    overlap,
    remove_duplicates,
)
from restaurant_ai.detection.records import (
    DetectionLogWriter,
    DetectionRecord,
    PersonRecord,
    read_detection_log,
)
from restaurant_ai.detection.types import (
    NUM_KEYPOINTS,
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
    Keypoints,
)
from restaurant_ai.evaluation.counting import replay_counts
from restaurant_ai.occupancy.counting import count_people, load_counting_config

CONFIG = DedupConfig(enabled=True)
T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def skeleton(cx: float, top: float, height: float, visible: int = NUM_KEYPOINTS) -> Keypoints:
    """Simple upright skeleton: 17 points spread down from ``top``."""
    rng = np.random.default_rng(int(cx * 7 + top))
    xy = np.stack(
        [cx + rng.uniform(-0.15, 0.15, NUM_KEYPOINTS) * height,
         top + np.linspace(0.05, 0.95, NUM_KEYPOINTS) * height],
        axis=1,
    ).astype(np.float32)  # fmt: skip
    conf = np.zeros(NUM_KEYPOINTS, np.float32)
    conf[:visible] = 0.9
    return Keypoints(xy=xy, confidence=conf)


def person(box: tuple[float, float, float, float], conf: float, kp: Keypoints | None) -> Detection:
    return Detection(0, "person", conf, BoundingBox(*box), kp)


SEATED = skeleton(150, 100, 300)
FULL_BODY = person((50, 80, 260, 420), 0.85, SEATED)
UPPER_BODY = person((70, 90, 240, 300), 0.40, SEATED)  # same person, same keypoints
WAITER = person((60, 20, 300, 440), 0.80, skeleton(200, 30, 400))  # passes in front (IoU 0.65)


class TestDecide:
    def test_same_pose_is_duplicate(self) -> None:
        d = decide(FULL_BODY, UPPER_BODY, CONFIG)
        assert d is not None and d.verdict is Verdict.DUPLICATE and d.reason == "same pose"
        assert d.shared_keypoints == NUM_KEYPOINTS and d.keypoint_distance == pytest.approx(0)

    def test_overlapping_different_people_are_distinct(self) -> None:
        d = decide(WAITER, UPPER_BODY, CONFIG)
        assert d is not None and d.verdict is Verdict.DISTINCT
        assert d.keypoint_distance is not None and d.keypoint_distance > 0.15

    def test_containment_without_pose_is_never_merged(self) -> None:
        a = person((50, 80, 260, 420), 0.85, None)
        b = person((70, 90, 240, 300), 0.40, None)
        d = decide(a, b, CONFIG)
        assert d is not None and d.verdict is Verdict.UNDECIDED
        assert remove_duplicates([a, b], CONFIG).kept == (a, b)

    def test_too_few_shared_keypoints_falls_back_to_boxes(self) -> None:
        few = skeleton(150, 100, 300, visible=2)
        a = person((50, 80, 260, 420), 0.85, few)
        nearly_same = person((52, 82, 258, 418), 0.5, few)
        contained = person((70, 90, 240, 300), 0.4, few)
        assert decide(a, nearly_same, CONFIG).verdict is Verdict.DUPLICATE  # type: ignore[union-attr]
        assert decide(a, contained, CONFIG).verdict is Verdict.UNDECIDED  # type: ignore[union-attr]

    def test_separate_people_not_examined(self) -> None:
        other = person((600, 80, 800, 420), 0.9, skeleton(700, 100, 300))
        assert decide(FULL_BODY, other, CONFIG) is None


class TestRemoveDuplicates:
    def test_keeps_higher_confidence_and_input_order(self) -> None:
        other = person((600, 80, 800, 420), 0.9, skeleton(700, 100, 300))
        result = remove_duplicates([UPPER_BODY, other, FULL_BODY], CONFIG)
        assert result.kept == (other, FULL_BODY)
        assert [(r[0], r[1]) for r in result.removed] == [(UPPER_BODY, FULL_BODY)]

    def test_waiter_and_guest_both_kept(self) -> None:
        result = remove_duplicates([WAITER, UPPER_BODY], CONFIG)
        assert len(result.kept) == 2 and result.removed == ()
        assert [d.verdict for d in result.decisions] == [Verdict.DISTINCT]

    def test_disabled_is_pass_through(self) -> None:
        off = DedupConfig(enabled=False)
        assert remove_duplicates([FULL_BODY, UPPER_BODY], off).kept == (FULL_BODY, UPPER_BODY)

    def test_repository_config_and_validation(self) -> None:
        assert load_dedup_config().enabled  # enabled after the Module 2.2 evaluation
        # the box-only count rule is retired: a waiter standing right behind a guest
        # (IoU 0.81, which the old 0.7 rule merged) counts as two people
        counting = load_counting_config()
        guest, waiter = BoundingBox(50, 80, 260, 420), BoundingBox(55, 40, 270, 430)
        assert overlap(guest, waiter)[0] > 0.7
        boxes = [guest.as_tuple(), waiter.as_tuple()]
        assert count_people(boxes, [0.85, 0.8], min_confidence=0.25, duplicate_iou=0.7) == 1
        assert count_people(boxes, [0.85, 0.8], min_confidence=0.25,
                            duplicate_iou=counting.duplicate_iou) == 2  # fmt: skip
        with pytest.raises(ValidationError):
            DedupConfig.model_validate({"containment": 0})
        with pytest.raises(ValidationError):
            DedupConfig.model_validate({"unknown": 1})


# ------------------------------------------------------------------ schema v2


def _result(people: list[Detection]) -> DetectionResult:
    return DetectionResult(tuple(people), 1920, 1080, InferenceTiming(1, 2, 3), "m")


class TestRecordsV2:
    def test_keypoints_roundtrip(self, tmp_path: Path) -> None:
        record = DetectionRecord.from_result("cam", 3, T0, _result([FULL_BODY]))
        path = tmp_path / "log.jsonl"
        with DetectionLogWriter(path) as writer:
            writer.write(record)
        (loaded,) = read_detection_log(path)
        assert json.loads(path.read_text("utf-8"))["v"] == 2
        kp = loaded.people[0].to_keypoints()
        assert kp is not None
        np.testing.assert_allclose(kp.xy, SEATED.xy, atol=0.06)  # stored to 0.1 px
        det = loaded.people[0].to_detection()
        assert det.box == FULL_BODY.box and det.confidence == pytest.approx(0.85)

    def test_version_1_still_readable(self, tmp_path: Path) -> None:
        line = {"v": 1, "camera_id": "c", "frame": 0, "ts": T0.isoformat(), "model": "m",
                "count": 1, "people": [{"box": [1, 2, 3, 4], "conf": 0.5, "kp_visible": 0}],
                "inference_ms": 1, "total_ms": 2}  # fmt: skip
        path = tmp_path / "v1.jsonl"
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        (record,) = read_detection_log(path)
        assert record.people[0].keypoints is None
        assert record.people[0].to_detection().keypoints is None

    def test_unknown_version_and_bad_keypoints_rejected(self) -> None:
        with pytest.raises(ValueError, match="version"):
            DetectionRecord.from_dict({"v": 3})
        with pytest.raises(ValueError, match="17 keypoints"):
            PersonRecord((0, 0, 1, 1), 0.5, 0, keypoints=((0.0, 0.0, 0.0),))


def test_replay_counts_with_dedup() -> None:
    record = DetectionRecord.from_result("cam", 0, T0, _result([FULL_BODY, UPPER_BODY, WAITER]))
    kwargs = {"min_confidence": 0.25, "duplicate_iou": 0.7, "window_s": 0.0}
    assert replay_counts([record], **kwargs).raw == (3,)  # type: ignore[arg-type]
    assert replay_counts([record], dedup=CONFIG, **kwargs).raw == (2,)  # type: ignore[arg-type]
