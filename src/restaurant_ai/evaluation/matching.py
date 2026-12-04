"""Box matching and detection-quality metrics.

Matching is one-to-one (Hungarian assignment maximising IoU) so a prediction can
never be credited against two reference boxes, and vice versa.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
from scipy.optimize import linear_sum_assignment

from restaurant_ai.detection.types import BoundingBox

FloatArray = npt.NDArray[np.float64]


def boxes_to_array(boxes: Sequence[BoundingBox]) -> FloatArray:
    if not boxes:
        return np.zeros((0, 4), dtype=np.float64)
    return np.asarray([b.as_tuple() for b in boxes], dtype=np.float64)


def iou_matrix(a: FloatArray, b: FloatArray) -> FloatArray:
    """Pairwise IoU between (N, 4) and (M, 4) xyxy arrays → (N, M)."""
    if a.size == 0 or b.size == 0:
        return np.zeros((len(a), len(b)), dtype=np.float64)
    x1 = np.maximum(a[:, None, 0], b[None, :, 0])
    y1 = np.maximum(a[:, None, 1], b[None, :, 1])
    x2 = np.minimum(a[:, None, 2], b[None, :, 2])
    y2 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        result = np.where(union > 0, inter / union, 0.0)
    return result.astype(np.float64)


@dataclass(frozen=True, slots=True)
class MatchResult:
    true_positives: int
    false_positives: int
    false_negatives: int
    matched_ious: tuple[float, ...]

    @property
    def precision(self) -> float:
        denom = self.true_positives + self.false_positives
        return self.true_positives / denom if denom else 1.0

    @property
    def recall(self) -> float:
        denom = self.true_positives + self.false_negatives
        return self.true_positives / denom if denom else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    def __add__(self, other: MatchResult) -> MatchResult:
        return MatchResult(
            self.true_positives + other.true_positives,
            self.false_positives + other.false_positives,
            self.false_negatives + other.false_negatives,
            self.matched_ious + other.matched_ious,
        )

    @staticmethod
    def empty() -> MatchResult:
        return MatchResult(0, 0, 0, ())


def match_boxes(
    predictions: Sequence[BoundingBox],
    references: Sequence[BoundingBox],
    iou_threshold: float = 0.5,
) -> MatchResult:
    """One-to-one match predictions to references; pairs below the threshold don't count."""
    if not 0.0 < iou_threshold <= 1.0:
        raise ValueError("iou_threshold must be in (0, 1]")
    ious = iou_matrix(boxes_to_array(predictions), boxes_to_array(references))
    if ious.size == 0:
        return MatchResult(0, len(predictions), len(references), ())

    rows, cols = linear_sum_assignment(ious, maximize=True)
    matched = [float(ious[r, c]) for r, c in zip(rows, cols, strict=True)]
    good = tuple(v for v in matched if v >= iou_threshold)
    tp = len(good)
    return MatchResult(tp, len(predictions) - tp, len(references) - tp, good)


def duplicate_pairs(boxes: Sequence[BoundingBox], iou_threshold: float = 0.7) -> int:
    """Number of box pairs (same class assumed) overlapping above ``iou_threshold``.

    A high count indicates duplicate detections of the same object.
    """
    arr = boxes_to_array(boxes)
    if len(arr) < 2:
        return 0
    ious = iou_matrix(arr, arr)
    upper = np.triu(ious, k=1)
    return int((upper > iou_threshold).sum())


def match_boxes_with_ignore(
    predictions: Sequence[BoundingBox],
    references: Sequence[BoundingBox],
    ignore: Sequence[BoundingBox] = (),
    *,
    iou_threshold: float = 0.5,
    ignore_coverage: float = 0.5,
) -> MatchResult:
    """:func:`match_boxes`, then unmatched predictions lying mostly (``ignore_coverage``
    of their area) inside an ignore region are dropped instead of counted as false
    positives. Ignore regions never produce false negatives."""
    if not 0.0 < ignore_coverage <= 1.0:
        raise ValueError("ignore_coverage must be in (0, 1]")
    if not ignore:
        return match_boxes(predictions, references, iou_threshold)
    ious = iou_matrix(boxes_to_array(predictions), boxes_to_array(references))
    matched_preds: set[int] = set()
    good: list[float] = []
    if ious.size:
        rows, cols = linear_sum_assignment(ious, maximize=True)
        for r, c in zip(rows, cols, strict=True):
            if ious[r, c] >= iou_threshold:
                matched_preds.add(int(r))
                good.append(float(ious[r, c]))
    false_pos = 0
    for i, pred in enumerate(predictions):
        if i in matched_preds:
            continue
        covered = max((pred.intersection(g) for g in ignore), default=0.0)
        if pred.area <= 0 or covered / pred.area < ignore_coverage:
            false_pos += 1
    tp = len(good)
    return MatchResult(tp, false_pos, len(references) - tp, tuple(good))
