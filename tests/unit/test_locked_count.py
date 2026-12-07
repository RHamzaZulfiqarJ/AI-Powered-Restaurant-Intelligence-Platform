"""Locked occupancy count with a fake clock (Module 2.8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from restaurant_ai.occupancy.association import AssociationResult, TableCount
from restaurant_ai.occupancy.states import TableState as S
from restaurant_ai.state import (
    CountChange,
    LockedCount,
    LockedCountConfig,
    StateTimers,
    TableMonitor,
    load_table_states_config,
)
from restaurant_ai.table_mapping import CameraLayout

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
CFG = LockedCountConfig()  # change 30 s, drop 120 s, stuck 300 s, hold 600 s, window 5 s


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def run(
    lc: LockedCount,
    start: float,
    end: float,
    seated: int | None,
    state: S = S.OCCUPIED,
    session: int | None = 1,
) -> list[CountChange]:
    out = []
    t = start
    while t < end - 1e-9:
        change = lc.update(at(t), seated, state, session)
        if change is not None:
            out.append(change)
        t += 1.0
    return out


def seated_table(n: int = 2, capacity: int = 4) -> LockedCount:
    lc = LockedCount("T1", CFG, capacity=capacity)
    run(lc, 0, 1, n)  # session 1 starts: count adopted at once
    return lc


class TestLockedCount:
    def test_new_session_adopts_the_count_at_once(self) -> None:
        lc = LockedCount("T1", CFG, capacity=4)
        (c,) = run(lc, 0, 1, 2)
        assert (c.old, c.new, c.reason, c.session_id) == (0, 2, "new session", 1)

    def test_increase_after_t_count_change(self) -> None:
        lc = seated_table(2)
        run(lc, 1, 100, 2)
        assert run(lc, 100, 130, 3) == []  # the third guest for 30 s, minus the window lag
        (c,) = run(lc, 130, 140, 3)
        assert (c.old, c.new, c.reason) == (2, 3, "count increased")

    def test_decrease_needs_longer(self) -> None:
        lc = seated_table(3)
        run(lc, 1, 100, 3)
        assert run(lc, 100, 220, 2) == []  # 120 s, minus the window lag
        (c,) = run(lc, 220, 230, 2)
        assert (c.new, c.reason) == (2, "count decreased")

    def test_occlusion_and_noise_never_change_the_count(self) -> None:
        lc = seated_table(3)
        out = run(lc, 1, 100, 3)
        out += run(lc, 100, 190, 1)  # two guests hidden for 90 s
        for k in range(190, 1200):  # one frame in five misses a guest
            change = lc.update(at(k), 2 if k % 5 == 0 else 3, S.OCCUPIED, 1)
            if change:
                out.append(change)
        assert out == [] and lc.locked == 3

    def test_away_keeps_the_party_and_empty_resets(self) -> None:
        lc = seated_table(2)
        assert run(lc, 1, 400, 0, state=S.AWAY) == [] and lc.locked == 2
        (c,) = run(lc, 400, 401, 0, state=S.EMPTY, session=None)
        assert (c.new, c.reason) == (0, "no session")
        run(lc, 401, 421, 1, state=S.EMPTY, session=None)  # seated until 2.7 confirms
        (again,) = run(lc, 421, 422, 1, session=2)
        assert (again.new, again.reason, again.session_id) == (1, "new session", 2)

    def test_needs_cleaning_counts_zero(self) -> None:
        lc = seated_table(2)
        (c,) = run(lc, 1, 2, 0, state=S.NEEDS_CLEANING)
        assert c.new == 0

    def test_held_while_unobserved_then_expires(self) -> None:
        lc = seated_table(2)
        run(lc, 1, 10, 2)
        assert run(lc, 10, 609, None) == [] and lc.locked == 2  # 9 s seen + 599 s unseen
        (gone,) = run(lc, 609, 610, None)
        assert (gone.new, gone.reason) == (None, "unobserved too long")
        (back,) = run(lc, 700, 701, 2)
        assert (back.old, back.new, back.reason) == (None, 2, "observed again")

    def test_above_capacity_is_replaced_at_once(self) -> None:
        lc = LockedCount("T1", CFG, capacity=2)
        run(lc, 0, 1, 3)  # new session locks 3 on a 2-seat table
        (c,) = run(lc, 1, 10, 2)  # replaced as soon as the window shows 2
        assert (c.old, c.new, c.reason) == (3, 2, "above capacity")

    def test_never_permanently_stuck(self) -> None:
        lc = seated_table(2)
        out: list[CountChange] = []
        for block in range(30):  # 3 and 4 alternate every 20 s: neither lasts 30 s
            out += run(lc, 1 + 20 * block, 21 + 20 * block, 3 + block % 2)
        assert [c.reason for c in out] == ["stuck count refreshed"]
        assert out[0].new in (3, 4) and out[0].timestamp <= at(1 + 300 + 5)

    def test_missed_detections_do_not_lower_the_count(self) -> None:
        lc = seated_table(2)
        out = []
        # both guests seen together in only 40 % of frames: a median would say 1
        pattern = (2, 2, 2, 2, 1, 1, 1, 1, 0, 0)
        for k in range(1, 600):
            change = lc.update(at(k), pattern[k % 10], S.OCCUPIED, 1)
            if change:
                out.append(change)
        assert out == [] and lc.locked == 2

    def test_config(self) -> None:
        cfg = load_table_states_config().locked_count
        assert cfg.t_count_change == 30 and cfg.t_count_drop == 120
        fast = cfg.scaled(0.1)
        assert fast.t_stuck == pytest.approx(30.0) and fast.evidence_window == 5.0
        with pytest.raises(ValueError):
            cfg.scaled(-1)


def test_monitor_reports_locked_counts() -> None:
    layout = CameraLayout.model_validate(
        {
            "camera_id": "test",
            "reference": {"width": 100, "height": 100, "source": "x"},
            "tables": [
                {
                    "id": "T1",
                    "polygon": [[0.1, 0.1], [0.2, 0.1], [0.2, 0.2], [0.1, 0.2]],
                    "seats": [
                        {
                            "id": f"S{k}",
                            "polygon": [[x, 0.2], [x + 0.05, 0.2], [x + 0.05, 0.3], [x, 0.3]],
                        }
                        for k, x in ((1, 0.1), (2, 0.15))
                    ],
                }
            ],
        }
    )
    monitor = TableMonitor(layout, StateTimers(), counts=CFG)
    changes: list[CountChange] = []
    for k in range(25):
        result = AssociationResult((), (), {"T1": TableCount("T1", 2, 2, 0)})
        monitor.update(at(k), result)
        changes += monitor.count_changes
    assert monitor.states()["T1"] is S.OCCUPIED and monitor.counts() == {"T1": 2}
    assert [(c.new, c.reason) for c in changes] == [(2, "new session")]
    monitor.update(at(26), None)
    assert monitor.counts() == {"T1": 2}  # held while unobserved
