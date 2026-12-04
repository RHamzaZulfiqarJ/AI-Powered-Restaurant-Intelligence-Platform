"""Staff and non-customer filtering (Module 2.5, improvement I-05).

Decides, per tracked person and frame, whether the person is **eligible** to be a
seated customer, and if not, why. Seat matching (Module 2.6) only considers
eligible people. The rules use the camera's layout zones, the track's motion and
the smoothed posture; nothing is learned and no appearance is used.

==================  =========================================================
Exclusion           When
==================  =========================================================
``ignore_zone``     anchor in an *ignore* zone (people seen through a window)
``staff``           the track is staff: it spent ``staff_zone_seconds`` in a
                    *staff only* zone (customers do not go behind the bar), or
                    visited ``hop_tables`` different tables (waiter-like)
``staff_zone``      anchor in a *staff only* zone now (before ``staff`` applies)
``walkway``         anchor in a *walkway* zone
``standing``        smoothed posture is standing
``moving``          not stationary (Module 2.3); a waiter serving for a few
                    seconds never becomes eligible
==================  =========================================================

"Staff" is sticky for the life of the track. Customers are never labelled as such:
eligible means "could be a seated customer"; the seat and dwell decide (2.6).
Known gap: a waiter standing still at a table with hidden legs is eligible (no
rule here can tell); a uniform-colour cue is the plan's later option.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir
from restaurant_ai.occupancy.anchor import Anchor, anchor_point
from restaurant_ai.posture import Posture
from restaurant_ai.table_mapping.model import CameraLayout, ZoneKind
from restaurant_ai.tracking import Track


class StaffFilterConfig(BaseModel):
    """Contents of ``config/staff_filter.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    staff_zone_seconds: float = Field(
        default=1.0, ge=0, description="Time in a staff-only zone that marks a track as staff"
    )
    hop_tables: int | None = Field(
        default=None, ge=2, description="Distinct tables visited that mark a track as staff"
    )
    max_gap_seconds: float = Field(
        default=1.0, gt=0, description="Longest gap between observations counted as time in a zone"
    )
    keypoint_confidence: float = Field(default=0.5, gt=0, lt=1)
    notes: str = ""


def load_staff_filter_config(path: Path | None = None) -> StaffFilterConfig:
    path = path or config_dir() / "staff_filter.json"
    return StaffFilterConfig.model_validate_json(path.read_text(encoding="utf-8"))


class Exclusion(StrEnum):
    IGNORE_ZONE = "ignore_zone"
    STAFF = "staff"
    STAFF_ZONE = "staff_zone"
    WALKWAY = "walkway"
    STANDING = "standing"
    MOVING = "moving"


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    track_id: int
    eligible: bool
    exclusions: tuple[Exclusion, ...]
    anchor: Anchor
    position: tuple[float, float]  # anchor, normalised to the image
    zones: tuple[str, ...]  # ids of the zones containing the anchor
    table_id: str | None  # table whose outline or seat contains the anchor
    staff_reason: str | None  # why the track is staff, if it is


@dataclass(slots=True)
class _TrackState:
    last_seen: datetime
    staff_zone_s: float = 0.0
    tables: set[str] = field(default_factory=set)
    staff_reason: str | None = None


class StaffFilter:
    def __init__(
        self,
        config: StaffFilterConfig,
        layout: CameraLayout | None,
        image_size: tuple[int, int],
    ) -> None:
        self.config = config
        self.layout = layout
        self.width, self.height = image_size
        self._tracks: dict[int, _TrackState] = {}

    def update(
        self,
        timestamp: datetime,
        tracks: tuple[Track, ...],
        postures: dict[int, Posture],
    ) -> tuple[CandidateDecision, ...]:
        return tuple(self._decide(timestamp, t, postures.get(t.track_id)) for t in tracks)

    def _decide(self, ts: datetime, track: Track, posture: Posture | None) -> CandidateDecision:
        cfg = self.config
        anchor = anchor_point(track.detection, cfg.keypoint_confidence)
        x, y = anchor.normalised(self.width, self.height)
        kinds: set[ZoneKind] = set()
        zone_ids: tuple[str, ...] = ()
        table_id = None
        if self.layout is not None:
            zones = self.layout.zones_at(x, y)
            zone_ids = tuple(z.id for z in zones)
            kinds = {z.kind for z in zones}
            table_id = self._table_at(x, y)

        state = self._tracks.get(track.track_id)
        if state is None:
            state = self._tracks[track.track_id] = _TrackState(last_seen=ts)
        dt = min((ts - state.last_seen).total_seconds(), cfg.max_gap_seconds)
        state.last_seen = ts
        if ZoneKind.STAFF_ONLY in kinds:
            state.staff_zone_s += max(dt, 0.0)
            if state.staff_reason is None and state.staff_zone_s >= cfg.staff_zone_seconds:
                state.staff_reason = "staff-only zone"
        if table_id is not None:
            state.tables.add(table_id)
            if (
                state.staff_reason is None
                and cfg.hop_tables is not None
                and len(state.tables) >= cfg.hop_tables
            ):
                state.staff_reason = f"visited {len(state.tables)} tables"

        exclusions = []
        if ZoneKind.IGNORE in kinds:
            exclusions.append(Exclusion.IGNORE_ZONE)
        if state.staff_reason is not None:
            exclusions.append(Exclusion.STAFF)
        elif ZoneKind.STAFF_ONLY in kinds:
            exclusions.append(Exclusion.STAFF_ZONE)
        if ZoneKind.WALKWAY in kinds:
            exclusions.append(Exclusion.WALKWAY)
        if posture is Posture.STANDING:
            exclusions.append(Exclusion.STANDING)
        if not track.is_stationary:
            exclusions.append(Exclusion.MOVING)
        return CandidateDecision(
            track_id=track.track_id,
            eligible=not exclusions,
            exclusions=tuple(exclusions),
            anchor=anchor,
            position=(x, y),
            zones=zone_ids,
            table_id=table_id,
            staff_reason=state.staff_reason,
        )

    def _table_at(self, x: float, y: float) -> str | None:
        assert self.layout is not None
        for table in self.layout.tables:
            if table.polygon.contains(x, y) or any(s.polygon.contains(x, y) for s in table.seats):
                return table.id
        return None

    def forget(self, active: set[int]) -> None:
        for track_id in [k for k in self._tracks if k not in active]:
            del self._tracks[track_id]

    def is_staff(self, track_id: int) -> bool:
        state = self._tracks.get(track_id)
        return state is not None and state.staff_reason is not None
