"""Table state machine with a fake clock: every transition (Module 2.7)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from restaurant_ai.occupancy.association import AssociationResult, TableCount
from restaurant_ai.occupancy.states import TableState as S
from restaurant_ai.state import (
    StateTimers,
    TableMonitor,
    TableObservation,
    TableStateMachine,
    TabletopObservation,
    Transition,
    load_table_states_config,
)
from restaurant_ai.table_mapping import CameraLayout

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
TIMERS = (
    StateTimers()
)  # plan defaults: enter 20, absent 30, grace 300, clean 30, unknown 10, verify 60


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def feed(
    m: TableStateMachine, start: float, end: float, seated: int, step: float = 1.0, **kw: Any
) -> list[Transition]:
    """Observations every ``step`` s from ``start`` (inclusive) to ``end`` (exclusive)."""
    out: list[Transition] = []
    t = start
    while t < end - 1e-9:
        out += m.observe(TableObservation(at(t), seated, **kw))
        t += step
    return out


def machine(**kw: Any) -> TableStateMachine:
    return TableStateMachine("T1", kw.pop("timers", TIMERS), capacity=kw.pop("capacity", 4), **kw)


def states(transitions: list[Transition]) -> list[tuple[S, S]]:
    return [(t.from_state, t.to_state) for t in transitions]


class TestDiningCycle:
    def test_empty_to_occupied_after_t_enter(self) -> None:
        m = machine()
        assert feed(m, 0, 20, seated=2) == []  # 0..19 s: not yet 20 s
        (t,) = feed(m, 20, 21, seated=2)
        assert (t.from_state, t.to_state, t.reason) == (S.EMPTY, S.OCCUPIED, "guests seated")
        assert t.session_id == 1 and m.session_start == at(0)  # session backdated to arrival
        assert t.timestamp == at(20) and t.since == at(0)  # confirmed at 20 s, began at 0 s

    def test_brief_presence_never_occupies(self) -> None:
        m = machine()
        out = []
        for k in range(10):  # 15 s seated, 5 s empty, repeatedly
            out += feed(m, 20 * k, 20 * k + 15, seated=1)
            out += feed(m, 20 * k + 15, 20 * k + 20, seated=0)
        assert out == [] and m.state is S.EMPTY

    def test_sparse_false_blips_never_occupy(self) -> None:
        m = machine()
        out = []
        for k in range(600):  # one false seated frame in ten
            out += m.observe(TableObservation(at(k), 1 if k % 10 == 0 else 0))
        assert out == []

    def test_person_missed_in_half_the_frames_still_occupies(self) -> None:
        m = machine()
        out = []
        for k in range(30):
            out += m.observe(TableObservation(at(k), k % 2))
        assert states(out) == [(S.EMPTY, S.OCCUPIED)]
        assert m.session_start == at(1)  # backdated to the first seated frame

    def test_occupied_to_away_and_back(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        assert feed(m, 21, 50, seated=0) == []  # 29 s absent: still occupied
        (away,) = feed(m, 50, 52, seated=0)
        assert (away.from_state, away.to_state, away.reason) == (
            S.OCCUPIED,
            S.AWAY,
            "nobody seated",
        )
        # one seated frame is 1 in 6 of the 5 s window (< 30 %): confirmed on the second
        (back,) = feed(m, 52, 54, seated=1)
        assert (back.to_state, back.reason, back.session_id) == (S.OCCUPIED, "guest back", 1)

    def test_single_frame_dropouts_never_cause_away(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        out = []
        for k in range(21, 400):
            out += m.observe(TableObservation(at(k), 0 if k % 7 == 0 else 2))
        assert out == [] and m.state is S.OCCUPIED

    def test_away_expires_without_tabletop_evidence(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        out = feed(m, 21, 21 + 301, seated=0)
        assert states(out) == [(S.OCCUPIED, S.AWAY), (S.AWAY, S.EMPTY)]
        assert out[-1].reason == "guests left (tabletop not observed)"
        assert out[-1].session_id is None and m.session_start is None

    def test_away_expires_to_needs_cleaning_when_configured(self) -> None:
        m = machine(timers=StateTimers(clean_without_tabletop=False))
        feed(m, 0, 21, seated=2)
        out = feed(m, 21, 21 + 301, seated=0)
        assert out[-1].to_state is S.NEEDS_CLEANING and m.session_id == 1

    def test_items_left_then_cleaned(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        m.observe_tabletop(TabletopObservation(at(25), True))
        out = feed(m, 21, 21 + 301, seated=0)
        assert out[-1].to_state is S.NEEDS_CLEANING
        assert out[-1].reason == "guests left, items on table"
        m.observe_tabletop(TabletopObservation(at(330), False))
        assert feed(m, 322, 359, seated=0) == []  # clear for 29 s
        (done,) = feed(m, 360, 361, seated=0)
        assert (done.to_state, done.reason, done.session_id) == (S.EMPTY, "tabletop cleared", None)
        assert done.since == at(330)  # cleaned when the tabletop became clear

    def test_items_back_on_table_restart_the_clean_timer(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        m.observe_tabletop(TabletopObservation(at(25), True))
        feed(m, 21, 330, seated=0)  # needs cleaning from 321 s
        out = m.observe_tabletop(TabletopObservation(at(330), False))
        out += feed(m, 330, 350, seated=0)
        out += m.observe_tabletop(TabletopObservation(at(350), True))  # items again
        out += feed(m, 350, 355, seated=0)
        out += m.observe_tabletop(TabletopObservation(at(355), False))
        out += feed(m, 355, 385, seated=0)  # clear since 355: 29 s at 384
        assert out == [] and m.state is S.NEEDS_CLEANING
        assert feed(m, 385, 386, seated=0)[0].to_state is S.EMPTY

    def test_away_with_clear_table_goes_empty(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        m.observe_tabletop(TabletopObservation(at(30), False))
        out = feed(m, 21, 322, seated=0)
        assert out[-1].reason == "guests left, table clear" and out[-1].to_state is S.EMPTY

    def test_new_guests_at_uncleared_table_start_a_new_session(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        m.observe_tabletop(TabletopObservation(at(25), True))
        feed(m, 21, 322, seated=0)
        (t,) = feed(m, 322, 343, seated=1)
        assert (t.from_state, t.to_state) == (S.NEEDS_CLEANING, S.OCCUPIED)
        assert t.reason == "guests seated at an uncleared table" and t.session_id == 2

    def test_a_late_observation_can_justify_several_steps(self) -> None:
        fast = StateTimers(t_enter=2, t_absent=1, t_away_grace=5, t_unknown=60)
        m = machine(timers=fast)
        feed(m, 0, 3, seated=2)
        m.observe(TableObservation(at(10), 0))  # absent since 10 s
        out = m.observe(TableObservation(at(20), 0))  # 10 s later, still observed (< 60 s)
        assert states(out) == [(S.OCCUPIED, S.AWAY), (S.AWAY, S.EMPTY)]

    def test_a_long_silence_is_unobserved_not_absence(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        m.observe(TableObservation(at(100), 0))  # absent since 100
        out = m.observe(TableObservation(at(401), 0))  # no observation for 301 s
        assert states(out) == [(S.OCCUPIED, S.UNKNOWN), (S.UNKNOWN, S.OCCUPIED)]
        assert out[0].since == at(100)  # unobserved from the last observation


class TestOverlays:
    def test_unknown_after_t_unknown_and_back(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        assert m.tick(at(29)) == []
        (u,) = m.tick(at(30.5))  # last observation at 20 s
        assert (u.from_state, u.to_state, u.reason) == (S.OCCUPIED, S.UNKNOWN, "not observed")
        assert m.base is S.OCCUPIED
        (r,) = m.observe(TableObservation(at(40), 2))
        assert (r.to_state, r.reason) == (S.OCCUPIED, "evidence restored")

    def test_unobserved_frames_count_as_no_observation(self) -> None:
        m = machine()
        feed(m, 0, 5, seated=0)
        out = feed(m, 5, 16, seated=0, observed=False)
        assert states(out) == [(S.EMPTY, S.UNKNOWN)]

    def test_outage_does_not_count_as_absence(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        feed(m, 21, 25, seated=0)  # absent since 21
        m.tick(at(40))  # unknown
        # back after the outage, still nobody: absence must be re-established (30 s)
        out = feed(m, 60, 89, seated=0)
        assert states(out) == [(S.UNKNOWN, S.OCCUPIED)]
        assert feed(m, 89, 91, seated=0)[0].to_state is S.AWAY

    def test_away_grace_runs_through_an_outage(self) -> None:
        m = machine()
        feed(m, 0, 21, seated=2)
        feed(m, 21, 60, seated=0)  # away since 51 (absent since 21)
        m.tick(at(100))
        out = m.observe(TableObservation(at(330), 0))  # 309 s after the table emptied
        assert states(out)[-1] == (S.UNKNOWN, S.EMPTY)

    def test_over_capacity_needs_verification(self) -> None:
        m = machine(capacity=2)
        feed(m, 0, 21, seated=2)
        assert feed(m, 21, 81, seated=3) == []  # 59 s over capacity
        (v,) = feed(m, 81, 82, seated=3)
        assert (v.from_state, v.to_state) == (S.OCCUPIED, S.NEEDS_VERIFICATION)
        # the window median stays 3 until most frames show 2 again
        (ok,) = feed(m, 82, 88, seated=2)
        assert (ok.to_state, ok.reason) == (S.OCCUPIED, "evidence restored")

    def test_ambiguity_needs_verification_and_hides_base_changes(self) -> None:
        m = machine()
        out = feed(m, 0, 61, seated=1, ambiguous=1)
        # occupied at 20 s (shown), verification at 60 s
        assert states(out) == [(S.EMPTY, S.OCCUPIED), (S.OCCUPIED, S.NEEDS_VERIFICATION)]
        assert m.base is S.OCCUPIED and m.state is S.NEEDS_VERIFICATION

    def test_first_tick_without_any_observation_is_unknown(self) -> None:
        m = TableStateMachine("T1", TIMERS)
        assert states(m.tick(at(0))) == [(S.EMPTY, S.UNKNOWN)]


class TestConfig:
    def test_repository_config_and_validation(self) -> None:
        cfg = load_table_states_config()
        assert cfg.for_camera("x") == cfg.default and cfg.default.t_enter == 20
        with pytest.raises(ValidationError):
            StateTimers(t_absent=60, t_away_grace=30)
        with pytest.raises(ValueError):
            TableStateMachine("T1", TIMERS, initial=S.UNKNOWN)

    def test_scaled(self) -> None:
        fast = TIMERS.scaled(0.1)
        assert fast.t_enter == pytest.approx(2.0) and fast.t_away_grace == pytest.approx(30.0)
        with pytest.raises(ValueError):
            TIMERS.scaled(0)

    def test_initial_occupied_starts_a_session(self) -> None:
        m = TableStateMachine("T1", TIMERS, initial=S.OCCUPIED, start=at(0))
        assert m.session_id == 1 and m.session_start == at(0)


def test_monitor_feeds_every_table() -> None:
    layout = CameraLayout.model_validate(
        {
            "camera_id": "test",
            "reference": {"width": 100, "height": 100, "source": "x"},
            "tables": [
                {
                    "id": tid,
                    "polygon": [[x, 0.1], [x + 0.1, 0.1], [x + 0.1, 0.2], [x, 0.2]],
                    "seats": [
                        {
                            "id": f"{tid}-S1",
                            "polygon": [[x, 0.2], [x + 0.1, 0.2], [x + 0.1, 0.3], [x, 0.3]],
                        }
                    ],
                }
                for tid, x in (("T1", 0.1), ("T2", 0.5))
            ],
        }
    )
    monitor = TableMonitor(layout, TIMERS)
    out: list[Transition] = []
    for k in range(25):
        tables = {"T1": TableCount("T1", 1, 1, 0), "T2": TableCount("T2", 0, 1, 0)}
        out += monitor.update(at(k), AssociationResult((), (), tables))
    assert [(t.table_id, t.to_state) for t in out] == [("T1", S.OCCUPIED)]
    out = monitor.update(at(40), None)  # no frame for 15 s
    assert {t.table_id for t in out} == {"T1", "T2"} and set(monitor.states().values()) == {
        S.UNKNOWN
    }
    assert monitor.update_tabletops({"T2": TabletopObservation(at(41), False)}) == []
