"""Timers, sessions, event log and restart recovery with a fake clock (Module 2.10)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from restaurant_ai.occupancy.states import TableState as S
from restaurant_ai.state import (
    LockedCount,
    LockedCountConfig,
    StateTimers,
    TableObservation,
    TableStateMachine,
    TabletopObservation,
    Transition,
)
from restaurant_ai.timers import (
    UNOBSERVED,
    JsonlEventLog,
    SessionTracker,
    TableTimeline,
    count_event,
    load_snapshot,
    read_events,
    save_snapshot,
    session_event,
    split_by_day,
    transition_event,
)

T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
TIMERS = StateTimers()  # enter 20, absent 30, grace 300, clean 30, unknown 10 s


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


class Table:
    """One table end to end: state machine, locked count, sessions, timeline."""

    def __init__(self, start: datetime = T0) -> None:
        self.machine = TableStateMachine("T1", TIMERS, capacity=4, start=start)
        self.count = LockedCount("T1", LockedCountConfig(), capacity=4)
        self.tracker = SessionTracker()
        self.timeline = TableTimeline("T1", start)
        self.transitions: list[Transition] = []

    def step(self, t: datetime, seated: int | None, items: bool | None = None) -> None:
        out = (
            self.machine.tick(t)
            if seated is None
            else self.machine.observe(TableObservation(t, seated))
        )
        if items is not None or seated is not None:
            out += self.machine.observe_tabletop(TabletopObservation(t, items))
        for tr in out:
            self.timeline.add(tr)
            self.tracker.on_transition(tr)
        self.transitions += out
        change = self.count.update(t, seated, self.machine.base, self.machine.session_id)
        if change is not None:
            self.tracker.on_count(change)

    def run(self, start: float, end: float, seated: int | None, items: bool | None = None) -> None:
        t = start
        while t < end:
            self.step(at(t), seated, items)
            t += 1.0


def meal(table: Table) -> None:
    """Empty 60 s; 2 guests 600 s (a third for 300 s); a 120 s smoke break; leave items;
    staff clear 200 s after the grace."""
    table.run(0, 60, 0, False)
    table.run(60, 360, 2, True)
    table.run(360, 660, 3, True)
    table.run(660, 780, 0, True)  # break: Away after 30 s
    table.run(780, 1000, 2, True)
    table.run(1000, 1500, 0, True)  # leave at 1000 s: grace expires at 1300 s
    table.run(1500, 1600, 0, False)  # cleared at 1500 s


class TestSessions:
    def test_full_session_record(self) -> None:
        table = Table()
        meal(table)
        (s,) = table.tracker.completed
        assert (s.session_id, s.start, s.end) == (1, at(60), at(1000))
        assert s.duration_seconds == pytest.approx(940)
        assert s.away_seconds == pytest.approx(120, abs=6)  # the smoke break
        assert s.needed_cleaning and s.cleared is not None
        assert s.cleaning_delay_seconds == pytest.approx(500, abs=16)  # left 1000 s, clear 1500
        assert s.peak_guests == 3 and s.mean_guests is not None and 2 < s.mean_guests < 3
        assert not s.short and s.unobserved_seconds == 0

    def test_open_session_reports_guests_so_far(self) -> None:
        table = Table()
        table.run(0, 60, 0, False)
        table.run(60, 400, 2, True)  # session open, 2 guests
        raw = table.tracker.open_sessions()["T1"]
        assert raw.peak_guests == 0 and raw.mean_guests is None  # placeholders
        live = table.tracker.open_sessions(at(400))["T1"]
        assert live.peak_guests == 2 and live.mean_guests == pytest.approx(2.0)
        assert live.end is None and live.session_id == 1

    def test_short_session_is_flagged(self) -> None:
        table = Table()
        table.run(0, 10, 0, False)
        table.run(10, 70, 1, False)  # 60 s
        table.run(70, 500, 0, False)
        (s,) = table.tracker.completed
        assert s.short and not s.needed_cleaning and s.cleared is None

    def test_new_guests_at_an_uncleared_table_complete_the_old_session(self) -> None:
        table = Table()
        table.run(0, 60, 0, False)
        table.run(60, 400, 2, True)
        table.run(400, 750, 0, True)  # Needs Cleaning at 730 s
        table.run(750, 900, 2, True)  # new guests, never cleaned
        assert len(table.tracker.completed) == 1
        old = table.tracker.completed[0]
        assert old.needed_cleaning and old.cleared is None and old.cleaning_delay_seconds is None
        assert table.tracker.open_sessions()["T1"].session_id == 2


class TestTimers:
    def test_durations_and_current(self) -> None:
        table = Table()
        meal(table)
        end = at(1600)
        d = table.timeline.durations(end)
        assert sum(d.values()) == pytest.approx(1600)
        assert d["empty"] == pytest.approx(60 + (1600 - 1500), abs=20)
        # retrospective: once the grace expires, the table is known to have been left
        # since the guests walked out (1000 s), so the grace counts as needing cleaning
        assert d["occupied"] + d["away"] == pytest.approx(1000 - 60, abs=2)
        assert d["away"] == pytest.approx(120, abs=6)  # the smoke break
        assert d["needs_cleaning"] == pytest.approx(500, abs=16)
        state, seconds = table.timeline.current(end)
        assert state is S.EMPTY and seconds == pytest.approx(100, abs=20)

    def test_disconnect_mid_session_is_unobserved_not_empty(self) -> None:
        table = Table()
        table.run(0, 60, 0, False)
        table.run(60, 600, 2, True)
        table.run(600, 720, None)  # camera offline for 2 min
        table.run(720, 900, 2, True)
        d = table.timeline.durations(at(900))
        assert d[UNOBSERVED] == pytest.approx(121, abs=2)  # from the last observation (599 s)
        assert "empty" in d and d["empty"] == pytest.approx(60, abs=1)
        session = table.tracker.open_sessions()["T1"]
        assert session.session_id == 1 and session.unobserved_seconds == pytest.approx(121, abs=2)
        assert table.machine.state is S.OCCUPIED

    def test_midnight_crossing(self) -> None:
        start = datetime(2026, 12, 7, 23, 30, tzinfo=UTC)
        split = split_by_day(start, start + timedelta(minutes=75), "UTC")
        assert split == {date(2026, 12, 7): 1800.0, date(2026, 12, 8): 2700.0}

    def test_dst_spring_forward_and_autumn_back(self) -> None:
        # London 29 Mar 2026: clocks jump 01:00 -> 02:00 (UTC+1 from 01:00 UTC)
        start = datetime(2026, 3, 28, 23, 30, tzinfo=UTC)  # 23:30 local (GMT)
        split = split_by_day(start, start + timedelta(hours=2.5), "Europe/London")
        assert split == {date(2026, 3, 28): 1800.0, date(2026, 3, 29): 7200.0}
        # 25 Oct 2026 has 25 hours in London
        day_start = datetime(2026, 10, 24, 23, 0, tzinfo=UTC)  # 00:00 BST on the 25th
        day_end = datetime(2026, 10, 26, 0, 0, tzinfo=UTC)  # 00:00 GMT on the 26th
        assert split_by_day(day_start, day_end, "Europe/London") == {date(2026, 10, 25): 90000.0}
        assert split_by_day(day_end, day_start, "UTC") == {}


class TestRestart:
    def test_restart_mid_session_resumes_it(self, tmp_path: Path) -> None:
        table = Table()
        table.run(0, 60, 0, False)
        table.run(60, 600, 2, True)  # occupied, session 1 from 60 s
        path = tmp_path / "snapshot.json"
        save_snapshot(
            path, camera_id="cam01", layout_hash="abc", taken_at=at(600),
            tables={"T1": {"machine": table.machine.snapshot(), "count": table.count.snapshot()}},
            sessions=table.tracker.snapshot(), tabletop_baselines={"T1": {"wine glass": 2}},
        )  # fmt: skip
        # --- process restarts 5 min later ---
        data = load_snapshot(path, camera_id="cam01", layout_hash="abc")
        assert data is not None and data["tabletop_baselines"] == {"T1": {"wine glass": 2}}
        resumed = Table(start=at(900))
        resumed.machine = TableStateMachine.restore(
            data["tables"]["T1"]["machine"], TIMERS, capacity=4
        )
        resumed.count = LockedCount.restore(
            data["tables"]["T1"]["count"], LockedCountConfig(), capacity=4
        )
        resumed.tracker.restore(data["sessions"])
        resumed.timeline = TableTimeline("T1", at(600), initial=resumed.machine.state)
        resumed.run(900, 1000, 2, True)  # guests still there
        assert resumed.machine.session_id == 1 and resumed.machine.session_start == at(60)
        assert resumed.count.locked == 2
        unknown = [t for t in resumed.transitions if t.to_state is S.UNKNOWN]
        assert unknown and unknown[0].since == at(599)  # unobserved from the last observation
        assert resumed.timeline.durations(at(1000))[UNOBSERVED] == pytest.approx(301, abs=2)
        resumed.run(1000, 1400, 0, False)  # they leave: Away, then Empty (table clear)
        (s,) = resumed.tracker.completed
        assert (s.session_id, s.start, s.end) == (1, at(60), at(1000))
        assert s.unobserved_seconds == pytest.approx(301, abs=2)

    def test_snapshot_refused_for_another_camera_or_layout(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        save_snapshot(path, camera_id="cam01", layout_hash="abc", taken_at=at(0), tables={},
                      sessions={})  # fmt: skip
        assert load_snapshot(path, camera_id="cam02", layout_hash="abc") is None
        assert load_snapshot(path, camera_id="cam01", layout_hash="changed") is None
        assert load_snapshot(tmp_path / "missing.json", camera_id="cam01", layout_hash="x") is None
        path.write_text("{not json", encoding="utf-8")
        assert load_snapshot(path, camera_id="cam01", layout_hash="abc") is None


def test_venue_timezone_setting() -> None:
    from pydantic import ValidationError

    from restaurant_ai.core.venue import VenueSettings, load_venue_settings

    assert load_venue_settings().timezone == "UTC"
    assert VenueSettings(version=1, timezone="Europe/London").timezone == "Europe/London"
    with pytest.raises(ValidationError, match="time zone"):
        VenueSettings(version=1, timezone="Mars/Base")


def test_event_log(tmp_path: Path) -> None:
    table = Table()
    meal(table)
    path = tmp_path / "events.jsonl"
    with JsonlEventLog(path) as log:
        for tr in table.transitions:
            log.append(transition_event("cam01", tr))
        log.append(session_event("cam01", table.tracker.completed[0], at(1600)))
    with JsonlEventLog(path) as log:  # appends after a restart
        log.append(count_event("cam01", table.count.update(at(2000), 3, S.OCCUPIED, 9)))  # type: ignore[arg-type]
    events = read_events(path)
    kinds = [e["type"] for e in events]
    assert kinds.count("session") == 1 and kinds[-1] == "count"
    first = events[0]
    assert first["type"] == "transition" and first["to"] == "occupied" and first["base"]
    assert events[kinds.index("session")]["duration_s"] == pytest.approx(940)
