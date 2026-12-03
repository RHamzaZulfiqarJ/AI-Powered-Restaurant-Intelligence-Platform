from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.types import (
    NUM_KEYPOINTS,
    BoundingBox,
    CocoKeypoint,
    Detection,
    Keypoints,
)
from restaurant_ai.evaluation.benchmark import LatencyStats
from restaurant_ai.evaluation.counting import CountLabel, load_count_labels, score_counts
from restaurant_ai.evaluation.frames import evenly_spaced_indices
from restaurant_ai.evaluation.matching import (
    MatchResult,
    boxes_to_array,
    duplicate_pairs,
    iou_matrix,
    match_boxes,
)
from restaurant_ai.evaluation.pose_quality import keypoint_visibility

A = BoundingBox(0, 0, 10, 10)
B = BoundingBox(100, 100, 110, 110)


class TestMatching:
    def test_iou_matrix_matches_scalar(self) -> None:
        boxes = [A, BoundingBox(5, 0, 15, 10), B]
        matrix = iou_matrix(boxes_to_array(boxes), boxes_to_array(boxes))
        for i, bi in enumerate(boxes):
            for j, bj in enumerate(boxes):
                assert matrix[i, j] == pytest.approx(bi.iou(bj))

    def test_perfect_match(self) -> None:
        result = match_boxes([A, B], [B, A])
        assert (result.true_positives, result.false_positives, result.false_negatives) == (2, 0, 0)
        assert result.f1 == 1.0

    def test_one_to_one(self) -> None:
        # Two predictions on the same object: only one may be credited.
        result = match_boxes([A, BoundingBox(0, 0, 10, 11)], [A])
        assert (result.true_positives, result.false_positives) == (1, 1)

    def test_low_iou_not_matched(self) -> None:
        result = match_boxes([BoundingBox(8, 8, 18, 18)], [A], iou_threshold=0.5)
        assert (result.true_positives, result.false_positives, result.false_negatives) == (0, 1, 1)

    def test_empty_inputs(self) -> None:
        assert match_boxes([], [A]).recall == 0.0
        assert match_boxes([A], []).precision == 0.0
        empty = match_boxes([], [])
        assert (empty.precision, empty.recall) == (1.0, 1.0)

    def test_results_add(self) -> None:
        total = MatchResult(1, 2, 3, (0.9,)) + MatchResult(1, 0, 0, (0.8,))
        assert (total.true_positives, total.false_positives, total.false_negatives) == (2, 2, 3)

    def test_invalid_threshold(self) -> None:
        with pytest.raises(ValueError):
            match_boxes([A], [A], iou_threshold=0)

    def test_duplicates(self) -> None:
        assert duplicate_pairs([A, BoundingBox(0, 0, 10, 10.5), B]) == 1
        assert duplicate_pairs([A, B]) == 0
        assert duplicate_pairs([A]) == 0


class TestCounting:
    def test_band_error(self) -> None:
        label = CountLabel("c", 0, people_certain=3, people_uncertain=2, seated_certain=1)
        assert [label.error(n) for n in (1, 3, 4, 5, 7)] == [2, 0, 0, 0, 2]

    def test_invalid_label(self) -> None:
        with pytest.raises(ValueError):
            CountLabel("c", 0, people_certain=1, people_uncertain=0, seated_certain=2)

    def test_score(self) -> None:
        empty = CountLabel("e", 0, 0, 0, 0)
        busy = CountLabel("b", 0, 3, 1, 3)
        score = score_counts([(empty, 1), (busy, 4), (busy, 1)])
        assert score.frames == 3
        assert score.within_band == 1
        assert score.mean_abs_error == pytest.approx((1 + 0 + 2) / 3)
        assert (score.total_false_people_on_empty, score.empty_frames) == (1, 1)

    def test_load_rejects_duplicates(self, tmp_path: Path) -> None:
        path = tmp_path / "l.csv"
        header = "clip,frame_index,people_certain,people_uncertain,seated_certain,labeler,notes\n"
        path.write_text(header + "c,1,1,0,1,x,\nc,1,2,0,1,x,\n", encoding="utf-8")
        with pytest.raises(ValueError, match="duplicate"):
            load_count_labels(path)

    def test_repository_labels_are_valid(self) -> None:
        labels = load_count_labels(data_dir() / "ground_truth" / "public_mixkit_counts.csv")
        assert len(labels) == 20


class TestPoseQuality:
    @staticmethod
    def _person(visible: list[CocoKeypoint]) -> Detection:
        conf = np.zeros(NUM_KEYPOINTS, np.float32)
        for point in visible:
            conf[point] = 0.9
        kp = Keypoints(np.zeros((NUM_KEYPOINTS, 2), np.float32), conf)
        return Detection(0, "person", 0.9, A, kp)

    def test_rates(self) -> None:
        full = self._person(list(CocoKeypoint))
        upper_only = self._person(
            [CocoKeypoint.LEFT_SHOULDER, CocoKeypoint.RIGHT_SHOULDER, CocoKeypoint.LEFT_HIP]
        )
        vis = keypoint_visibility([full, upper_only])
        assert vis.people == 2
        assert vis.rate(vis.hips_visible) == 1.0
        assert vis.rate(vis.hip_and_knee_visible) == 0.5
        assert vis.mean_keypoints_visible == pytest.approx((17 + 3) / 2)

    def test_people_without_keypoints_ignored(self) -> None:
        assert keypoint_visibility([Detection(0, "person", 0.9, A)]).people == 0


class TestBenchmarkStats:
    def test_stats(self) -> None:
        stats = LatencyStats.from_samples([10.0] * 19 + [30.0])
        assert stats.mean_ms == 11.0
        assert stats.p50_ms == 10.0
        assert stats.max_ms == 30.0
        assert stats.fps == pytest.approx(90.9)

    def test_empty_rejected(self) -> None:
        with pytest.raises(ValueError):
            LatencyStats.from_samples([])


@pytest.mark.parametrize(
    ("total", "count", "expected"),
    [(100, 4, [12, 37, 62, 87]), (3, 10, [0, 1, 2]), (0, 5, []), (10, 0, [])],
)
def test_evenly_spaced_indices(total: int, count: int, expected: list[int]) -> None:
    assert evenly_spaced_indices(total, count) == expected
