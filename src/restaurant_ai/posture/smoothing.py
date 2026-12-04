"""Posture over a track (Module 2.4).

A seated customer's legs are visible only now and then; most frames carry no
posture evidence at all. Per track:

* **Current evidence first.** When this frame decides (legs visible, or walking),
  that is the answer. The single-frame rule is precise (98 % on the labelled crops);
  measured on the stock clips, letting older votes outvote the current frame lost
  correct "standing" calls and added contradictions (Module 2.4 report).
* **Memory fills the gaps.** In a frame without evidence, the answer is the
  confidence-weighted vote of the recent decided frames, if there are at least
  ``min_votes`` of them, so a glitched frame cannot decide alone.

Votes from the **legs** are kept for ``memory_seconds``; votes from **motion**
("walking") only for ``motion_memory_seconds``, because walking describes the
moment: a guest who walks to a table and sits down must not stay "standing".

Votes also belong to a **place**: pass the track's ``place_since`` (Module 2.3, the
start of its current still period) and older votes are dropped. They describe a
different situation: the person walking in, or, after an identity switch, a
different person somewhere else.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime

from restaurant_ai.posture.rules import Evidence, Posture, PostureEstimate

Vote = tuple[datetime, Posture, float, Evidence]


@dataclass(frozen=True, slots=True)
class TrackPosture:
    posture: Posture
    source: str  # "current" (this frame decided), "memory" or "none"
    votes: int  # decided frames in memory, including the current one


class PostureSmoother:
    def __init__(
        self, memory_seconds: float, motion_memory_seconds: float = 2.0, *, min_votes: int = 1
    ) -> None:
        if memory_seconds <= 0 or motion_memory_seconds <= 0:
            raise ValueError("memory_seconds and motion_memory_seconds must be > 0")
        if min_votes < 1:
            raise ValueError("min_votes must be >= 1")
        self.memory_seconds = memory_seconds
        self.motion_memory_seconds = motion_memory_seconds
        self.min_votes = min_votes
        self._votes: dict[int, deque[Vote]] = {}
        self._last: datetime | None = None

    def update(
        self,
        track_id: int,
        timestamp: datetime,
        estimate: PostureEstimate,
        place_since: datetime | None = None,
    ) -> TrackPosture:
        if self._last is not None and timestamp < self._last:
            self._votes.clear()  # replay restarted
        self._last = timestamp
        votes = self._votes.setdefault(track_id, deque())
        kept = [
            v
            for v in votes
            if (timestamp - v[0]).total_seconds() <= self._memory(v[3])
            and (place_since is None or v[0] >= place_since)
        ]
        votes.clear()
        votes.extend(kept)
        if estimate.posture is not Posture.UNKNOWN:
            votes.append((timestamp, estimate.posture, estimate.confidence, estimate.evidence))
            return TrackPosture(estimate.posture, "current", len(votes))
        return self._from_memory(votes)

    def _memory(self, evidence: Evidence) -> float:
        return self.motion_memory_seconds if evidence is Evidence.MOTION else self.memory_seconds

    def get(self, track_id: int) -> TrackPosture:
        """Memory-only answer for a track (no current frame)."""
        return self._from_memory(self._votes.get(track_id, deque()))

    def _from_memory(self, votes: deque[Vote]) -> TrackPosture:
        if len(votes) < self.min_votes or not votes:
            return TrackPosture(Posture.UNKNOWN, "none", len(votes))
        weight = {Posture.SITTING: 0.0, Posture.STANDING: 0.0}
        for _, posture, confidence, _ in votes:
            weight[posture] += confidence
        if weight[Posture.SITTING] == weight[Posture.STANDING]:
            return TrackPosture(Posture.UNKNOWN, "none", len(votes))
        winner = max(weight, key=lambda p: weight[p])
        return TrackPosture(winner, "memory", len(votes))

    def forget(self, active: set[int]) -> None:
        """Drop tracks that no longer exist."""
        for track_id in [k for k in self._votes if k not in active]:
            del self._votes[track_id]
