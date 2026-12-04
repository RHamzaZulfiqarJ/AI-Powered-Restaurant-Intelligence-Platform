"""Scoring sitting / standing against human labels (Module 2.4).

Truth and prediction are each ``sitting``, ``standing`` or ``unknown``; for the
truth, ``unknown`` means the human labeller could not tell either.

Reported (plan section 16, posture): sitting accuracy, standing accuracy, Unknown
rate, plus the two numbers that matter most downstream:

* **decided precision**: of the people the classifier calls sitting or standing
  (and the human could tell), the share it gets right
* **contradictions**: sitting called standing or standing called sitting. An
  Unknown is recoverable (the seat zone and dwell decide), a contradiction is not.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

CLASSES = ("sitting", "standing", "unknown")


@dataclass
class PostureConfusion:
    counts: Counter[tuple[str, str]] = field(default_factory=Counter)  # (truth, predicted)

    def add(self, truth: str, predicted: str) -> None:
        if truth not in CLASSES or predicted not in CLASSES:
            raise ValueError(f"unknown class in ({truth}, {predicted})")
        self.counts[(truth, predicted)] += 1

    def __add__(self, other: PostureConfusion) -> PostureConfusion:
        return PostureConfusion(self.counts + other.counts)

    def total(self, truth: str | None = None) -> int:
        return sum(n for (t, _), n in self.counts.items() if truth is None or t == truth)

    def _share(self, numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 3) if denominator else None

    def accuracy(self, truth: str) -> float | None:
        """Share of people with this true posture that are classified as it."""
        return self._share(self.counts[(truth, truth)], self.total(truth))

    def unknown_rate(self, truth: str | None = None) -> float | None:
        """Share classified Unknown (among people with ``truth``, or all labelled ones)."""
        truths = (truth,) if truth else ("sitting", "standing")
        n = sum(self.total(t) for t in truths)
        return self._share(sum(self.counts[(t, "unknown")] for t in truths), n)

    @property
    def contradictions(self) -> int:
        return self.counts[("sitting", "standing")] + self.counts[("standing", "sitting")]

    def decided_precision(self) -> float | None:
        correct = self.counts[("sitting", "sitting")] + self.counts[("standing", "standing")]
        return self._share(correct, correct + self.contradictions)

    def as_dict(self) -> dict[str, object]:
        return {
            "labelled": self.total(),
            "matrix": {t: {p: self.counts[(t, p)] for p in CLASSES} for t in CLASSES},
            "sitting_accuracy": self.accuracy("sitting"),
            "standing_accuracy": self.accuracy("standing"),
            "unknown_rate": self.unknown_rate(),
            "decided_precision": self.decided_precision(),
            "contradictions": self.contradictions,
        }
