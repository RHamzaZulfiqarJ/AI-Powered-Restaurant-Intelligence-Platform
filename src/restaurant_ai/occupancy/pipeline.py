"""Per-frame people pipeline: tracking -> posture -> staff filter -> seats (Modules 2.3-2.6).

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
from restaurant_ai.occupancy.anchor import box_anchor
from restaurant_ai.occupancy.association import (
    AnchorPolicy,
    AssociationConfig,
    AssociationResult,
    SeatAssigner,
    SeatAssignment,
    SeatCandidate,
)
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
    the person; posture, candidacy and seat exist only for tracked people."""

    detection: Detection
    track: Track | None
    posture: TrackPosture | None
    candidate: CandidateDecision | None
    seated: bool = False  # eligible and stationary for the seated dwell
    seat: SeatAssignment | None = None

    @property
    def posture_value(self) -> Posture:
        return Posture.UNKNOWN if self.posture is None else self.posture.posture


@dataclass(frozen=True, slots=True)
class FrameResult:
    people: list[PersonState]
    association: AssociationResult | None  # None without a layout or association config
    seated: tuple[SeatCandidate, ...] = ()  # seated people, with or without a layout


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
        association: AssociationConfig | None = None,
        posture_thresholds: PostureThresholds | None = None,
    ) -> None:
        self.tracking = PeopleTracking(tracking, fps)
        self.thresholds = posture_thresholds or posture.default
        self.posture = PostureSmoother(
            posture.memory_seconds, posture.motion_memory_seconds, min_votes=posture.min_votes
        )
        self.staff = StaffFilter(staff, layout, image_size)
        self.width, self.height = image_size
        self.association = association
        self.seats = (
            SeatAssigner(association, layout, self.width / self.height)
            if association is not None and layout is not None
            else None
        )
        self._keep_s = tracking.lost_seconds + posture.memory_seconds
        self._last_seen: dict[int, datetime] = {}

    def update(
        self,
        timestamp: datetime,
        people: Sequence[Detection],
        *,
        image: Image | None = None,
        camera_offset: Offset | None = None,
    ) -> FrameResult:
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
        seated = {
            t.track_id: self._seat_candidate(t, d)
            for t, d in zip(tracks, decisions, strict=True)
            if self._is_seated(t, d)
        }
        association = self.seats.assign(list(seated.values())) if self.seats else None
        by_detection = {id(t.detection): (t, d) for t, d in zip(tracks, decisions, strict=True)}
        states = []
        for det in people:
            hit = by_detection.get(id(det))
            if hit is None:
                states.append(PersonState(det, None, None, None))
                continue
            track, decision = hit
            states.append(
                PersonState(
                    det,
                    track,
                    postures[track.track_id],
                    decision,
                    seated=track.track_id in seated,
                    seat=association.seat_of(track.track_id) if association else None,
                )
            )
        self._forget(timestamp)
        return FrameResult(states, association, tuple(seated.values()))

    def set_layout(self, layout: CameraLayout | None) -> None:
        """Use a new layout from the next frame (automatic layout, Module 3.5): zones
        for the staff filter and seats for the association. Tracks and postures are
        kept."""
        self.staff.layout = layout
        self.seats = (
            SeatAssigner(self.association, layout, self.width / self.height)
            if self.association is not None and layout is not None
            else None
        )

    def _is_seated(self, track: Track, decision: CandidateDecision) -> bool:
        if self.association is None or not decision.eligible:
            return False
        return track.stationary_seconds >= self.association.seated_dwell_seconds

    def _seat_candidate(self, track: Track, decision: CandidateDecision) -> SeatCandidate:
        assert self.association is not None
        anchor = decision.anchor  # hips when visible, else box (Module 2.5)
        if self.association.anchor is AnchorPolicy.BOX:
            anchor = box_anchor(track.detection)
        return SeatCandidate(
            track.track_id,
            anchor.normalised(self.width, self.height),
            track.box.height / self.height,
            anchor.source,
        )

    def _forget(self, now: datetime) -> None:
        active = {
            k for k, v in self._last_seen.items() if (now - v).total_seconds() <= self._keep_s
        }
        for k in [k for k in self._last_seen if k not in active]:
            del self._last_seen[k]
        self.posture.forget(active)
        self.staff.forget(active)
