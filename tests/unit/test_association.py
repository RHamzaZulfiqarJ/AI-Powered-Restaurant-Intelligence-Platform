"""Seat association and people per table (Module 2.6)."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.types import NUM_KEYPOINTS, BoundingBox, Detection, Keypoints
from restaurant_ai.detection.types import CocoKeypoint as K
from restaurant_ai.occupancy.anchor import AnchorSource, box_anchor
from restaurant_ai.occupancy.association import (
    AnchorPolicy,
    AssociationConfig,
    SeatAssigner,
    SeatCandidate,
    load_association_config,
)
from restaurant_ai.occupancy.pipeline import PersonPipeline
from restaurant_ai.occupancy.staff_filter import StaffFilterConfig
from restaurant_ai.posture import PostureConfig
from restaurant_ai.table_mapping import CameraLayout
from restaurant_ai.tracking import TrackingConfig

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
CFG = AssociationConfig()


def rect(x1: float, y1: float, x2: float, y2: float) -> list[list[float]]:
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def layout(tables: list[dict[str, Any]], zones: list[dict[str, Any]] | None = None) -> CameraLayout:
    return CameraLayout.model_validate(
        {
            "camera_id": "test",
            "reference": {"width": 1000, "height": 1000, "source": "synthetic"},
            "tables": tables,
            "zones": zones or [],
        }
    )


def table(tid: str, x: float, n_seats: int = 1, y: float = 0.5) -> dict[str, Any]:
    """Table at x, seats side by side below it, each 0.05 wide."""
    return {
        "id": tid,
        "polygon": rect(x, y, x + 0.05 * n_seats, y + 0.05),
        "seats": [
            {
                "id": f"{tid}-S{k + 1}",
                "polygon": rect(x + 0.05 * k, y + 0.05, x + 0.05 * (k + 1), y + 0.1),
            }
            for k in range(n_seats)
        ],
    }


def cand(tid: int, x: float, y: float, h: float = 0.2) -> SeatCandidate:
    return SeatCandidate(tid, (x, y), h, AnchorSource.HIPS)


TWO_TABLES = layout([table("T1", 0.1, n_seats=2), table("T2", 0.5)])


class TestSeatAssigner:
    def test_person_in_a_seat(self) -> None:
        result = SeatAssigner(CFG, TWO_TABLES, 1.0).assign([cand(1, 0.125, 0.575)])
        (a,) = result.assignments
        assert (a.seat_id, a.table_id, a.ambiguous) == ("T1-S1", "T1", False)
        assert a.cost == pytest.approx(0.0)  # at the seat centre: inside, centroid distance 0
        assert result.tables["T1"].seated == 1 and result.tables["T2"].seated == 0
        assert result.tables["T1"].capacity == 2 and result.unassigned == ()

    def test_one_person_per_seat(self) -> None:
        # Two people in seat S1 of T1: one gets S1, the other the neighbouring S2.
        result = SeatAssigner(CFG, TWO_TABLES, 1.0).assign(
            [cand(1, 0.125, 0.575), cand(2, 0.14, 0.575)]
        )
        seats = sorted(a.seat_id for a in result.assignments)
        assert seats == ["T1-S1", "T1-S2"] and result.tables["T1"].seated == 2

    def test_too_far_or_no_free_seat_is_unassigned(self) -> None:
        assigner = SeatAssigner(CFG, TWO_TABLES, 1.0)
        far = assigner.assign([cand(1, 0.35, 0.9)])
        assert far.assignments == () and far.unassigned == (1,)
        # Three people for one seat at T2 (T1 seats out of reach): one seated, two not.
        crowd = assigner.assign([cand(k, 0.525, 0.575) for k in (1, 2, 3)])
        assert len(crowd.assignments) == 1 and len(crowd.unassigned) == 2

    def test_tolerance_scales_with_person_size(self) -> None:
        assigner = SeatAssigner(CFG, TWO_TABLES, 1.0)
        gap = 0.04  # below the T2 seat
        small = assigner.assign([cand(1, 0.525, 0.6 + gap, h=0.1)])  # 0.4 box heights away
        large = assigner.assign([cand(1, 0.525, 0.6 + gap, h=0.4)])  # 0.1 box heights away
        assert small.assignments == () and len(large.assignments) == 1

    def test_aspect_ratio(self) -> None:
        # On a 2:1 image a horizontal gap of 0.02 is 0.04 image heights.
        one = layout([table("T1", 0.5)])
        point = cand(1, 0.57, 0.575, h=0.1)  # 0.02 right of the seat outline
        assert len(SeatAssigner(CFG, one, 1.0).assign([point]).assignments) == 1  # 0.2 h
        assert SeatAssigner(CFG, one, 2.0).assign([point]).assignments == ()  # 0.4 h

    def test_between_two_tables_is_ambiguous(self) -> None:
        between = layout([table("T1", 0.40), table("T2", 0.50)])
        (a,) = SeatAssigner(CFG, between, 1.0).assign([cand(1, 0.47, 0.575)]).assignments
        assert a.ambiguous
        result = SeatAssigner(CFG, between, 1.0).assign([cand(1, 0.425, 0.575)])
        assert not result.assignments[0].ambiguous
        assert result.tables["T1"].ambiguous == 0 and not result.tables["T1"].over_capacity

    def test_results_are_plain_python_and_json_serialisable(self) -> None:
        between = layout([table("T1", 0.40), table("T2", 0.50)])
        result = SeatAssigner(CFG, between, 1.0).assign([cand(1, 0.47, 0.575), cand(2, 0.6, 0.9)])
        (a,) = result.assignments
        assert type(a.ambiguous) is bool and type(a.cost) is float
        summary = {
            "ambiguous": sum(x.ambiguous for x in result.assignments),
            "tables": {t: (c.seated, c.ambiguous) for t, c in result.tables.items()},
            "unassigned": list(result.unassigned),
        }
        json.dumps(summary)  # the run summary failed on numpy types (clip 4385)

    def test_empty_inputs(self) -> None:
        result = SeatAssigner(CFG, TWO_TABLES, 1.0).assign([])
        assert result.assignments == () and all(t.seated == 0 for t in result.tables.values())
        assert result.seat_of(5) is None

    def test_config(self) -> None:
        cfg = load_association_config()
        assert cfg.anchor in set(AnchorPolicy)
        with pytest.raises(ValidationError):
            AssociationConfig(seat_tolerance=-1)
        with pytest.raises(ValidationError):
            AssociationConfig.model_validate({"anchor": "feet"})


def test_property_one_to_one_and_optimal() -> None:
    """Random scenes: never two people on a seat or two seats per person; within the
    tolerance; and on small scenes as many people seated, as cheaply, as brute force."""
    rng = np.random.default_rng(7)
    for trial in range(300):
        n_tables = int(rng.integers(1, 4))
        tables = [
            table(f"T{k}", 0.05 + 0.3 * k, n_seats=int(rng.integers(1, 3)), y=0.3)
            for k in range(n_tables)
        ]
        lay = layout(tables)
        people = [
            cand(
                i,
                float(rng.uniform(0, 1)),
                float(rng.uniform(0.25, 0.5)),
                h=float(rng.uniform(0.05, 0.3)),
            )
            for i in range(int(rng.integers(0, 6)))
        ]
        assigner = SeatAssigner(CFG, lay, 1.0)
        result = assigner.assign(people)
        seats = [a.seat_id for a in result.assignments]
        tracks = [a.track_id for a in result.assignments]
        assert len(seats) == len(set(seats)) and len(tracks) == len(set(tracks)), trial
        assert set(tracks) | set(result.unassigned) == {p.track_id for p in people}
        assert all(a.cost < 1e6 for a in result.assignments)
        assert sum(t.seated for t in result.tables.values()) == len(result.assignments)
        if len(people) <= 4 and len(assigner.seats) <= 5:
            cost = assigner.costs(people)
            best = (0, 0.0)  # (seated, -total cost), maximised
            n_people, n_seats = cost.shape
            if n_people <= n_seats:  # each person picks a distinct seat
                matchings = (
                    list(enumerate(perm))
                    for perm in itertools.permutations(range(n_seats), n_people)
                )
            else:  # each seat picks a distinct person
                matchings = (
                    [(i, j) for j, i in enumerate(perm)]
                    for perm in itertools.permutations(range(n_people), n_seats)
                )
            for matching in matchings:
                pairs = [(i, j) for i, j in matching if cost[i, j] < 1e6]
                best = max(best, (len(pairs), -sum(cost[i, j] for i, j in pairs)))
            got = (len(result.assignments), -sum(a.cost for a in result.assignments))
            assert got[0] == best[0] and got[1] == pytest.approx(best[1]), trial


# ------------------------------------------------------------------ pipeline


def seated_person(x: float, y: float, *, hips: bool = True) -> Detection:
    px, py = x * 1000, y * 1000
    xy = np.zeros((NUM_KEYPOINTS, 2), np.float32)
    conf = np.zeros(NUM_KEYPOINTS, np.float32)
    if hips:
        for k in (K.LEFT_HIP, K.RIGHT_HIP):
            xy[k] = (px, py)
            conf[k] = 0.9
    box = BoundingBox(px - 30, py - 150, px + 30, py + 50)  # box anchor 30 px above the hips
    return Detection(0, "person", 0.9, box, Keypoints(xy, conf))


def pipeline(
    association: AssociationConfig | None = CFG, lay: CameraLayout | None = TWO_TABLES
) -> PersonPipeline:
    return PersonPipeline(
        fps=3, image_size=(1000, 1000), layout=lay, tracking=TrackingConfig(),
        posture=PostureConfig(), staff=StaffFilterConfig(), association=association,
    )  # fmt: skip


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class TestPipelineSeats:
    def test_seated_after_settling_and_dwell(self) -> None:
        p = pipeline()
        guest = seated_person(0.125, 0.575)
        frames = [p.update(at(k / 3), [guest]) for k in range(18)]  # 6 s
        seated = [f.people[0].seated for f in frames]
        # still from t=0: stationary at 2 s, seated once still for the 3 s dwell (t=3 s);
        # dwell counts from arriving at the place, settling included (Module 2.3)
        assert not any(seated[:9]) and all(seated[9:])
        last = frames[-1]
        assert last.people[0].seat is not None and last.people[0].seat.seat_id == "T1-S1"
        assert last.association is not None and last.association.tables["T1"].seated == 1

    def test_walkway_person_never_seated(self) -> None:
        aisle = layout(
            [table("T1", 0.1, n_seats=2)],
            [{"id": "Z-A", "kind": "walkway", "polygon": rect(0.1, 0.55, 0.2, 0.6)}],
        )
        p = pipeline(lay=aisle)
        frames = [p.update(at(k / 3), [seated_person(0.125, 0.575)]) for k in range(18)]
        assert not frames[-1].people[0].seated and frames[-1].association is not None

    def test_box_anchor_policy_and_no_layout(self) -> None:
        guest = seated_person(0.125, 0.575)
        box = box_anchor(guest).normalised(1000, 1000)
        assert box != (0.125, 0.575)
        p = pipeline(AssociationConfig(anchor=AnchorPolicy.BOX, seated_dwell_seconds=0))
        frames = [p.update(at(k / 3), [guest]) for k in range(9)]
        assert frames[-1].people[0].seated
        assert pipeline(lay=None).update(at(0), [guest]).association is None
        assert pipeline(association=None).update(at(0), [guest]).association is None
