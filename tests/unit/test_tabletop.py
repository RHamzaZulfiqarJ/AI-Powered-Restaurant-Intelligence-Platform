"""Tabletop analysis: items left on a table (Module 2.9)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.types import BoundingBox, Detection
from restaurant_ai.occupancy.states import TableState as S
from restaurant_ai.occupancy.tabletop import TabletopAnalyzer, TabletopConfig, load_tabletop_config
from restaurant_ai.state import StateTimers, TableObservation, TableStateMachine
from restaurant_ai.table_mapping import CameraLayout

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SIZE = (1000, 1000)
LAYOUT = CameraLayout.model_validate(
    {
        "camera_id": "test",
        "reference": {"width": 1000, "height": 1000, "source": "x"},
        "tables": [
            {
                "id": "T1",
                "polygon": [[0.2, 0.2], [0.6, 0.2], [0.6, 0.6], [0.2, 0.6]],
                "tabletop": [[0.25, 0.3], [0.55, 0.3], [0.55, 0.5], [0.25, 0.5]],
                "seats": [
                    {"id": "S1", "polygon": [[0.2, 0.6], [0.4, 0.6], [0.4, 0.7], [0.2, 0.7]]}
                ],
            }
        ],
    }
)


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def obj(name: str, x: float, base_y: float, h: float = 40, conf: float = 0.6) -> Detection:
    """Object standing at (x, base_y) pixels, ``h`` pixels tall."""
    return Detection(0, name, conf, BoundingBox(x - 10, base_y - h, x + 10, base_y))


CUP = obj("cup", 400, 400)
TALL_BOTTLE = obj("bottle", 300, 320, h=150)  # centre at y=245: above the tabletop (y >= 300)
GLASS = obj("wine glass", 450, 450)
GUEST_COVERING = Detection(0, "person", 0.9, BoundingBox(240, 280, 560, 520))


def analyzer(**cfg: object) -> TabletopAnalyzer:
    return TabletopAnalyzer(LAYOUT, TabletopConfig(**cfg), SIZE)  # type: ignore[arg-type]


class TestItems:
    def test_base_point_not_centre(self) -> None:
        check = analyzer().check(at(0), [TALL_BOTTLE], [], {"T1": S.OCCUPIED})["T1"]
        assert check.items == {"bottle": 1} and check.excess == 1
        assert check.observation.has_items is True

    def test_class_and_confidence_filters(self) -> None:
        objects = [obj("vase", 400, 400), obj("cup", 400, 400, conf=0.1), obj("chair", 300, 450)]
        check = analyzer().check(at(0), objects, [], {"T1": S.OCCUPIED})["T1"]
        assert check.items == {} and check.observation.has_items is False

    def test_objects_off_the_tabletop_do_not_count(self) -> None:
        outside = obj("cup", 700, 400)  # beside the table
        check = analyzer().check(at(0), [outside], [], {"T1": S.OCCUPIED})["T1"]
        assert check.observation.has_items is False

    def test_covered_tabletop_is_not_observable(self) -> None:
        check = analyzer().check(at(0), [CUP], [GUEST_COVERING], {"T1": S.OCCUPIED})["T1"]
        assert not check.observable and check.coverage > 0.9
        assert check.observation.has_items is None


class TestDecision:
    def test_flicker_is_smoothed_over_the_window(self) -> None:
        a = analyzer(window_seconds=15, item_ratio=0.5)
        results = []
        for k in range(8):  # the cup is detected in 2 checks of 3
            seen = [CUP] if k % 3 else []
            results.append(a.check(at(5 * k), seen, [], {"T1": S.AWAY})["T1"])
        assert all(r.observation.has_items for r in results[1:])

    def test_set_table_is_learned_as_clear(self) -> None:
        a = analyzer(baseline_seconds=60)
        setting = [GLASS, obj("wine glass", 330, 450)]
        for k in range(14):  # empty and set for 65 s
            a.check(at(5 * k), setting, [], {"T1": S.EMPTY})
        assert a.baseline("T1") == {"wine glass": 2}
        same = a.check(at(70), setting, [], {"T1": S.AWAY})["T1"]
        assert same.excess == 0 and same.observation.has_items is False
        left = a.check(at(75), [*setting, CUP, GLASS], [], {"T1": S.AWAY})["T1"]
        assert left.excess == 2

    def test_baseline_needs_a_full_empty_period(self) -> None:
        a = analyzer(baseline_seconds=60)
        for k in range(6):
            a.check(at(5 * k), [GLASS], [], {"T1": S.EMPTY})
        a.check(at(30), [GLASS], [], {"T1": S.OCCUPIED})  # occupied before 60 s: no baseline
        for k in range(7, 14):
            a.check(at(5 * k), [GLASS], [], {"T1": S.EMPTY})
        assert a.baseline("T1") == {}

    def test_reference_difference_only_when_enabled(self) -> None:
        clean = np.full((1000, 1000, 3), 120, np.uint8)
        clean[300:500:20] = 60  # some texture on the tabletop
        messy = clean.copy()
        messy[350:450, 300:500] = 250  # something large and flat (a tray)
        for enabled in (False, True):
            a = analyzer(baseline_seconds=10, reference_diff=enabled)
            for k in range(3):
                a.check(at(5 * k), [], [], {"T1": S.EMPTY}, image=clean)
            check = a.check(at(15), [], [], {"T1": S.AWAY}, image=messy)["T1"]
            assert check.difference is not None and check.difference > 0.4
            assert check.observation.has_items is enabled

    def test_config(self) -> None:
        cfg = load_tabletop_config()
        assert "cup" in cfg.item_classes and not cfg.reference_diff
        with pytest.raises(ValidationError):
            TabletopConfig(item_ratio=0)


def test_away_needs_cleaning_then_empty() -> None:
    """End to end with the state machine: guests leave items, then staff clear the table."""
    timers = StateTimers()
    m = TableStateMachine("T1", timers, capacity=2, start=T0)
    a = analyzer(baseline_seconds=60)
    states = []
    for t in range(0, 1200):
        seated = 2 if t < 600 else 0  # guests leave at 600 s
        m.observe(TableObservation(at(t), seated))
        if t % 5 == 0:
            items = [CUP, GLASS] if t < 1000 else []  # cleared at 1000 s
            check = a.check(at(t), items, [], {"T1": m.base})["T1"]
            m.observe_tabletop(check.observation)
        states.append(m.state)
    assert states[0] is S.EMPTY and states[100] is S.OCCUPIED
    assert states[700] is S.AWAY  # absent for 30 s
    assert states[950] is S.NEEDS_CLEANING  # grace (300 s) expired with items
    assert states[1100] is S.EMPTY  # clear for 30 s (and the 15 s decision window)
