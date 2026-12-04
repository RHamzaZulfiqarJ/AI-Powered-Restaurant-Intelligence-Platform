"""Count-level ground truth and scoring.

Count labels carry an uncertainty band (``certain`` .. ``certain + uncertain``)
because some people (motion blur, partial limbs) are genuinely ambiguous.
"""

from __future__ import annotations

import csv
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from restaurant_ai.detection.dedup import DedupConfig, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord
from restaurant_ai.occupancy.counting import CountSmoother, count_people


@dataclass(frozen=True, slots=True)
class CountLabel:
    clip: str
    frame_index: int
    people_certain: int
    people_uncertain: int
    seated_certain: int

    def __post_init__(self) -> None:
        if min(self.people_certain, self.people_uncertain, self.seated_certain) < 0:
            raise ValueError(f"negative count in {self}")
        if self.seated_certain > self.people_certain:
            raise ValueError(f"seated > people in {self}")

    @property
    def upper(self) -> int:
        return self.people_certain + self.people_uncertain

    def error(self, predicted: int) -> int:
        """Distance from ``predicted`` to the accepted band (0 = correct)."""
        if predicted < self.people_certain:
            return self.people_certain - predicted
        if predicted > self.upper:
            return predicted - self.upper
        return 0


def load_count_labels(path: Path) -> list[CountLabel]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    labels = [
        CountLabel(
            clip=row["clip"],
            frame_index=int(row["frame_index"]),
            people_certain=int(row["people_certain"]),
            people_uncertain=int(row["people_uncertain"]),
            seated_certain=int(row["seated_certain"]),
        )
        for row in rows
    ]
    keys = [(label.clip, label.frame_index) for label in labels]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate (clip, frame_index) rows in {path}")
    return labels


@dataclass(frozen=True, slots=True)
class CountScore:
    frames: int
    within_band: int
    mean_abs_error: float
    total_false_people_on_empty: int
    empty_frames: int

    @property
    def accuracy(self) -> float:
        return self.within_band / self.frames if self.frames else 0.0


def score_counts(pairs: Iterable[tuple[CountLabel, int]]) -> CountScore:
    """Score (label, predicted_count) pairs."""
    frames = within = empty_frames = false_on_empty = 0
    error_sum = 0
    for label, predicted in pairs:
        frames += 1
        err = label.error(predicted)
        error_sum += err
        within += err == 0
        if label.upper == 0:
            empty_frames += 1
            false_on_empty += predicted
    return CountScore(
        frames=frames,
        within_band=within,
        mean_abs_error=error_sum / frames if frames else 0.0,
        total_false_people_on_empty=false_on_empty,
        empty_frames=empty_frames,
    )


def count_changes(counts: Sequence[int]) -> int:
    """Number of frame-to-frame changes in a count series."""
    return sum(a != b for a, b in itertools.pairwise(counts))


def changes_per_minute(timestamps: Sequence[datetime], counts: Sequence[int]) -> float:
    """Flicker metric: count changes per minute of footage."""
    if len(timestamps) != len(counts):
        raise ValueError("timestamps and counts differ in length")
    if len(counts) < 2:
        return 0.0
    minutes = (timestamps[-1] - timestamps[0]).total_seconds() / 60
    if minutes <= 0:
        raise ValueError("timestamps must increase")
    return count_changes(counts) / minutes


@dataclass(frozen=True, slots=True)
class CountReplay:
    raw: tuple[int, ...]
    smoothed: tuple[int, ...]
    duplicate_merges: int


def replay_counts(
    log: Sequence[DetectionRecord],
    *,
    min_confidence: float,
    duplicate_iou: float,
    window_s: float,
    max_gap_s: float | None = 5.0,
    dedup: DedupConfig | None = None,
) -> CountReplay:
    """Re-run the live counting chain over a detection log (causal): optional duplicate
    removal (2.2, needs keypoints for its pose test), count rule and smoother (1.5)."""
    smoother = CountSmoother(window_s, max_gap_seconds=max_gap_s)
    raw: list[int] = []
    smoothed: list[int] = []
    merges = 0
    for record in log:
        people = [p.to_detection() for p in record.people]
        if dedup is not None:
            people = list(remove_duplicates(people, dedup).kept)
        confs = [p.confidence for p in people]
        n = count_people(
            [p.box.as_tuple() for p in people],
            confs,
            min_confidence=min_confidence,
            duplicate_iou=duplicate_iou,
        )
        merges += sum(c >= min_confidence for c in confs) - n
        raw.append(n)
        smoothed.append(smoother.update(record.timestamp, n).smoothed)
    return CountReplay(tuple(raw), tuple(smoothed), merges)
