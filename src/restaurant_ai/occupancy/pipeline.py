"""Per-frame people pipeline: tracking -> posture -> staff filter (Modules 2.3 to 2.5).

One object per camera, called once per processed frame with the counted people
(confidence-filtered, duplicates removed). The detection run, the offline
evaluations and later the live processor all use this class, so they cannot drift
apart.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from restaurant_ai.detection.types import Detection
from restaurant_ai.occupancy.staff_filter import (
    CandidateDecision,
    StaffFilter,
    StaffFilterConfig,
)
from restaurant_ai.posture import (
    Posture,
    PostureConfig,
    PostureSmoother,
    PostureThresholds,
    TrackPosture,
    classify,
)
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.tracking import PeopleTracking, Track, TrackingConfig
from restaurant_ai.tracking.camera_motion import Image
from restaurant_ai.tracking.motion import Offset


@dataclass(frozen=True, slots=True)
class PersonState:
    """One counted person in one frame. ``track`` is None until the tracker confirms
    the person; posture and candidacy exist only for tracked people."""

    detection: Detection
    track: Track | None
    posture: TrackPosture | None
    candidate: CandidateDecision | None

    @property
    def posture_value(self) -> Posture:
        return Posture.UNKNOWN if self.posture is None else self.posture.posture


class PersonPipeline:
    def __init__(
        self,
        *,
        fps: float,
        image_size: tuple[int, int],
        layout: CameraLayout | None,
        tracking: TrackingConfig,
        posture: PostureConfig,
        staff: StaffFilterConfig,
        posture_thresholds: PostureThresholds | None = None,
    ) -> None:
        self.tracking = PeopleTracking(tracking, fps)
        self.thresholds = posture_thresholds or posture.default
        self.posture = PostureSmoother(
            posture.memory_seconds, posture.motion_memory_seconds, min_votes=posture.min_votes
        )
        self.staff = StaffFilter(staff, layout, image_size)
        self._keep_s = tracking.lost_seconds + posture.memory_seconds
        self._last_seen: dict[int, datetime] = {}

    def update(
        self,
        timestamp: datetime,
        people: Sequence[Detection],
        *,
        image: Image | None = None,
        camera_offset: Offset | None = None,
    ) -> list[PersonState]:
        tracks = self.tracking.update(timestamp, people, image=image, camera_offset=camera_offset)
        postures: dict[int, TrackPosture] = {}
        for t in tracks:
            estimate = classify(t.detection, self.thresholds, speed=t.speed)
            postures[t.track_id] = self.posture.update(
                t.track_id, timestamp, estimate, t.place_since
            )
            self._last_seen[t.track_id] = timestamp
        decisions = self.staff.update(
            timestamp, tracks, {k: v.posture for k, v in postures.items()}
        )
        by_detection = {id(t.detection): (t, d) for t, d in zip(tracks, decisions, strict=True)}
        states = []
        for det in people:
            hit = by_detection.get(id(det))
            if hit is None:
                states.append(PersonState(det, None, None, None))
            else:
                track, decision = hit
                states.append(PersonState(det, track, postures[track.track_id], decision))
        self._forget(timestamp)
        return states

    def _forget(self, now: datetime) -> None:
        active = {
            k for k, v in self._last_seen.items() if (now - v).total_seconds() <= self._keep_s
        }
        for k in [k for k in self._last_seen if k not in active]:
            del self._last_seen[k]
        self.posture.forget(active)
        self.staff.forget(active)
