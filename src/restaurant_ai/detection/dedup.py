"""Pose-aware duplicate person removal (Module 2.2, improvement I-08).

Measured first (Module 2.2 report): with the NMS head, overlapping person boxes are
rare, and most strongly overlapping pairs are **two real people** (a waiter passing a
seated guest, people sitting one behind another). Box geometry alone cannot tell
them apart; a containment rule would remove about four real people per duplicate.

What separates them is the pose: a duplicate is the *same skeleton twice*, while two
overlapping people have their heads and shoulders in different places. Decision per
overlapping pair:

==============================================  =========================================
Evidence                                        Verdict
==============================================  =========================================
≥ ``min_shared_keypoints`` keypoints visible    DUPLICATE if their median distance (scaled
in both                                         by the smaller box) ≤ ``max_keypoint_distance``,
                                                otherwise DISTINCT
too few shared keypoints, IoU ≥ ``iou``         DUPLICATE (near-identical boxes)
too few shared keypoints, only containment      UNDECIDED: both kept (never merged on
                                                containment alone)
==============================================  =========================================

The higher-confidence detection of a duplicate pair is kept. Known limitation: two
people in nearly identical poses at the same image position (one hidden directly
behind the other) look like a duplicate; the hidden person is then not counted.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir
from restaurant_ai.detection.types import BoundingBox, Detection


class DedupConfig(BaseModel):
    """Contents of ``config/dedup.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    enabled: bool = True
    containment: float = Field(default=0.8, gt=0, le=1, description="Candidate pair threshold")
    iou: float = Field(default=0.7, gt=0, le=1, description="Near-identical boxes")
    keypoint_confidence: float = Field(default=0.5, gt=0, lt=1)
    min_shared_keypoints: int = Field(default=3, ge=1, le=17)
    max_keypoint_distance: float = Field(
        default=0.15, gt=0, description="Median keypoint distance / sqrt(smaller box area)"
    )
    notes: str = ""


def load_dedup_config(path: Path | None = None) -> DedupConfig:
    path = path or config_dir() / "dedup.json"
    return DedupConfig.model_validate_json(path.read_text(encoding="utf-8"))


class Verdict(StrEnum):
    DUPLICATE = "duplicate"
    DISTINCT = "distinct"
    UNDECIDED = "undecided"  # overlapping, not enough evidence: both kept


@dataclass(frozen=True, slots=True)
class PairDecision:
    verdict: Verdict
    reason: str
    iou: float
    containment: float
    shared_keypoints: int
    keypoint_distance: float | None  # scaled median distance, if computed


def overlap(a: BoundingBox, b: BoundingBox) -> tuple[float, float]:
    """(IoU, intersection / smaller area)."""
    inter = a.intersection(b)
    if inter <= 0:
        return 0.0, 0.0
    smaller = min(a.area, b.area)
    return inter / (a.area + b.area - inter), inter / smaller if smaller > 0 else 0.0


def decide(a: Detection, b: Detection, config: DedupConfig) -> PairDecision | None:
    """Decision for one pair, or ``None`` if the boxes do not overlap enough to matter."""
    iou, containment = overlap(a.box, b.box)
    if containment < config.containment and iou < config.iou:
        return None
    shared, distance = 0, None
    if a.keypoints is not None and b.keypoints is not None:
        both = (a.keypoints.confidence >= config.keypoint_confidence) & (
            b.keypoints.confidence >= config.keypoint_confidence
        )
        shared = int(both.sum())
        if shared >= config.min_shared_keypoints:
            gaps = np.linalg.norm(a.keypoints.xy[both] - b.keypoints.xy[both], axis=1)
            scale = float(np.sqrt(min(a.box.area, b.box.area))) or 1.0
            distance = float(np.median(gaps)) / scale
            if distance <= config.max_keypoint_distance:
                return PairDecision(
                    Verdict.DUPLICATE, "same pose", iou, containment, shared, distance
                )
            return PairDecision(
                Verdict.DISTINCT, "different pose", iou, containment, shared, distance
            )
    if iou >= config.iou:
        return PairDecision(
            Verdict.DUPLICATE, "near-identical boxes", iou, containment, shared, None
        )
    return PairDecision(
        Verdict.UNDECIDED, "overlap without pose evidence", iou, containment, shared, None
    )


@dataclass(frozen=True, slots=True)
class DedupResult:
    kept: tuple[Detection, ...]
    removed: tuple[tuple[Detection, Detection, PairDecision], ...]  # (removed, kept-by, why)
    decisions: tuple[PairDecision, ...]  # every overlapping pair examined


def remove_duplicates(people: Sequence[Detection], config: DedupConfig) -> DedupResult:
    """Greedy, highest confidence first: a detection is dropped if it duplicates one
    already kept. Order of ``kept`` follows the input order."""
    if not config.enabled or len(people) < 2:
        return DedupResult(tuple(people), (), ())
    order = sorted(range(len(people)), key=lambda i: people[i].confidence, reverse=True)
    kept_idx: list[int] = []
    removed: list[tuple[Detection, Detection, PairDecision]] = []
    decisions: list[PairDecision] = []
    for i in order:
        duplicate_of: tuple[int, PairDecision] | None = None
        for k in kept_idx:
            decision = decide(people[k], people[i], config)
            if decision is None:
                continue
            decisions.append(decision)
            if decision.verdict is Verdict.DUPLICATE and duplicate_of is None:
                duplicate_of = (k, decision)
        if duplicate_of is None:
            kept_idx.append(i)
        else:
            removed.append((people[i], people[duplicate_of[0]], duplicate_of[1]))
    kept = tuple(people[i] for i in sorted(kept_idx))
    return DedupResult(kept, tuple(removed), tuple(decisions))
