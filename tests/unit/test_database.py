"""SQLite store, history rebuild, consistency checks and background writer (Module 3.1)."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from restaurant_ai.database import (
    SCHEMA_VERSION,
    DatabaseWriter,
    Repository,
    check_consistency,
    connect,
    hourly_metrics,
    refresh_hourly_metrics,
    table_timeline,
)
from restaurant_ai.database.connection import ts
from restaurant_ai.occupancy.states import TableState as S
from restaurant_ai.state import (
    LockedCount,
    LockedCountConfig,
    StateTimers,
    TableObservation,
    TableStateMachine,
    TabletopObservation,
)
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.timers import (
    UNOBSERVED,
    SessionTracker,
    TableTimeline,
    build_snapshot,
    count_event,
    session_event,
    transition_event,
)

T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
TIMERS = StateTimers()
CAM = "cam01"


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


@pytest.fixture
def layout() -> CameraLayout:
    return load_layout(layout_path("cam01"))


@pytest.fixture
def repo(layout: CameraLayout) -> Repository:
    r = Repository(connect(":memory:"))
    r.register_camera(CAM)
    r.register_layout(layout, T0)
    return r


class Table:
    """Table T1 end to end, recording every event into a repository."""

    def __init__(self, repo: Repository, run_id: str, start: datetime = T0, *, fresh: bool = True):
        self.repo, self.run_id = repo, run_id
        self.machine = TableStateMachine("T1", TIMERS, capacity=2, start=start)
        self.count = LockedCount("T1", LockedCountConfig(), capacity=2)
        self.tracker = SessionTracker()
        self.timeline = TableTimeline("T1", start)
        self.events: list[dict[str, Any]] = []
        if fresh:
            repo.start_run(run_id, CAM, start)

    def record(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        self.repo.insert_event(event, run_id=self.run_id)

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
            self.record(transition_event(CAM, tr))
            for done in self.tracker.on_transition(tr):
                self.record(session_event(CAM, done, t))
        change = self.count.update(t, seated, self.machine.base, self.machine.session_id)
        if change is not None:
            self.tracker.on_count(change)
            self.record(count_event(CAM, change))

    def run(self, start: float, end: float, seated: int | None, items: bool | None = None) -> None:
        t = start
        while t < end:
            self.step(at(t), seated, items)
            t += 1.0


def meal(table: Table, offset: float = 0.0) -> None:
    """Empty 60 s; 2 guests 940 s with a 120 s break; leave items; cleared at 1500 s."""
    o = offset
    table.run(o + 0, o + 60, 0, False)
    table.run(o + 60, o + 660, 2, True)
    table.run(o + 660, o + 780, 0, True)
    table.run(o + 780, o + 1000, 2, True)
    table.run(o + 1000, o + 1500, 0, True)
    table.run(o + 1500, o + 1600, 0, False)


def rows(repo: Repository, table: str) -> int:
    return int(repo.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


class TestSchema:
    def test_migrations_apply_once_and_refuse_newer(self, tmp_path: Path) -> None:
        path = tmp_path / "db.sqlite"
        conn = connect(path)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        conn.close()
        connect(path).close()  # reopening applies nothing and keeps the data
        raw = sqlite3.connect(path)
        raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        raw.close()
        with pytest.raises(RuntimeError, match="newer"):
            connect(path)

    def test_times_are_utc_fixed_width_and_naive_refused(self) -> None:
        local = datetime(2026, 12, 7, 23, 0, tzinfo=UTC).astimezone()
        assert ts(local) == "2026-12-07T23:00:00.000000+00:00"
        with pytest.raises(ValueError, match="naive"):
            ts(datetime(2026, 12, 7, 23, 0))


class TestRegistry:
    def test_layout_versions_and_active_tables(
        self, repo: Repository, layout: CameraLayout
    ) -> None:
        first = repo.register_layout(layout, T0)  # same content: same version
        assert first == repo.register_layout(layout, at(60))
        assert [t["id"] for t in repo.tables(CAM)] == sorted(t.id for t in layout.tables)
        smaller = layout.model_copy(update={"tables": layout.tables[:2]})
        second = repo.register_layout(smaller, at(120))
        assert second != first
        active = repo.tables(CAM)
        assert len(active) == 2 and all(t["config_version_id"] == second for t in active)
        assert len(repo.tables(CAM, active_only=False)) == len(layout.tables)


class TestEvents:
    def test_replayed_events_are_not_duplicated(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        counts = {t: rows(repo, t) for t in ("occupancy_events", "count_events",
                                             "occupancy_sessions")}  # fmt: skip
        assert counts["occupancy_events"] > 0 and counts["occupancy_sessions"] == 1
        replay = [repo.insert_event(e, run_id="run1") for e in table.events]
        assert not any(replay)  # every event already stored
        assert {t: rows(repo, t) for t in counts} == counts

    def test_stored_transitions_round_trip(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        stored = repo.transitions(CAM, "T1")
        original = [e for e in table.events if e["type"] == "transition"]
        assert [(t.to_state.value, t.base, t.shown) for t in stored] == [
            (e["to"], e["base"], e["shown"]) for e in original
        ]
        assert stored[0].timestamp.tzinfo is not None


class TestSessions:
    def test_open_then_completed_never_reopened(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        table.run(0, 60, 0, False)
        table.run(60, 400, 2, True)
        repo.upsert_open_sessions(CAM, table.tracker.open_sessions(at(400)).values(), at(400))
        (row,) = repo.sessions(CAM)
        assert row["status"] == "open" and row["peak_count"] == 2 and row["ended_at"] is None
        stale_open = table.tracker.open_sessions(at(400))
        table.run(400, 800, 0, False)  # they leave; table clear: completed
        (row,) = repo.sessions(CAM)
        assert row["status"] == "completed" and row["ended_at"] == ts(at(400))
        repo.upsert_open_sessions(CAM, stale_open.values(), at(801))  # late open update
        assert repo.sessions(CAM)[0]["status"] == "completed"

    def test_sessions_left_open_by_a_stopped_run_are_abandoned(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        table.run(0, 60, 0, False)
        table.run(60, 400, 2, True)
        repo.upsert_open_sessions(CAM, table.tracker.open_sessions(at(400)).values(), at(400))
        assert repo.abandon_open_sessions(CAM, at(500), keep=[("T1", at(60))]) == 0  # resumed
        assert repo.abandon_open_sessions(CAM, at(500)) == 1  # fresh start
        assert repo.sessions(CAM)[0]["status"] == "abandoned"


class TestSnapshots:
    def test_latest_usable_snapshot_and_pruning(self, repo: Repository) -> None:
        for i in range(25):
            repo.save_snapshot(build_snapshot(camera_id=CAM, layout_hash="abc", taken_at=at(i),
                                              tables={"i": i}, sessions={}))  # fmt: skip
        assert rows(repo, "state_snapshots") == 20
        snap = repo.latest_snapshot(CAM, "abc")
        assert snap is not None and snap["tables"] == {"i": 24}
        assert repo.latest_snapshot(CAM, "changed-layout") is None
        assert repo.latest_snapshot("cam02", "abc") is None


class TestHistory:
    def test_timeline_from_the_database_matches_the_live_one(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        repo.end_run("run1", at(1600))
        rebuilt = table_timeline(repo, CAM, "T1", T0, at(1600))
        live = table.timeline.durations(at(1600))
        assert rebuilt.durations(at(1600)) == pytest.approx(live)

    def test_restart_gap_is_unobserved_across_runs(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        table.run(0, 60, 0, False)
        table.run(60, 600, 2, True)
        snapshot = {"machine": table.machine.snapshot(), "count": table.count.snapshot()}
        sessions = table.tracker.snapshot()
        repo.end_run("run1", at(599))
        # --- restart 5 min later, resumed from the snapshot ---
        resumed = Table(repo, "run2", at(900), fresh=False)
        repo.start_run("run2", CAM, at(900), resumed_from=at(599))
        resumed.machine = TableStateMachine.restore(snapshot["machine"], TIMERS, capacity=2)
        resumed.count = LockedCount.restore(snapshot["count"], LockedCountConfig(), capacity=2)
        resumed.tracker.restore(sessions)
        resumed.run(900, 1000, 2, True)
        resumed.run(1000, 1400, 0, False)
        repo.end_run("run2", at(1400))
        d = table_timeline(repo, CAM, "T1", T0, at(1400)).durations(at(1400))
        assert d[UNOBSERVED] == pytest.approx(301, abs=2)  # 599 s → 900 s, never empty
        assert d["empty"] == pytest.approx(60 + 400 - 30, abs=35)
        (session,) = repo.sessions(CAM)
        assert session["status"] == "completed" and session["started_at"] == ts(at(60))
        assert session["unobserved_seconds"] == pytest.approx(301, abs=2)
        assert check_consistency(repo).ok
        # the party size restored by the resumed run keeps counting (no new count event):
        # 2 guests in use from 80 s (count locked) to 599 s and from 900 s until they left
        (m,) = [x for x in hourly_metrics(repo, CAM, T0, at(1400)) if x.table_id == "T1"]
        assert m.guest_seconds == pytest.approx(2 * (m.in_use_seconds - 20), abs=2)
        assert m.in_use_seconds == pytest.approx((599 - 60) + (1000 - 900), abs=2)

    def test_fresh_run_after_a_crash(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        table.run(0, 60, 0, False)
        table.run(60, 300, 2, True)
        repo.touch_run("run1", at(299))  # last heartbeat; the process then dies
        Table(repo, "run2", at(1000)).run(1000, 1100, 0, False)  # fresh start: tables Empty
        tl = table_timeline(repo, CAM, "T1", T0, at(1100))
        d = tl.durations(at(1100))
        assert d[UNOBSERVED] == pytest.approx(1000 - 299, abs=1)
        assert tl.state_at(at(1050)) is S.EMPTY
        report = check_consistency(repo, now=at(1100))
        assert report.ok and any("stopped without ending" in f.detail for f in report.findings)

    def test_nothing_known_before_the_first_run_is_unobserved(self, repo: Repository) -> None:
        Table(repo, "run1", at(1800)).run(1800, 1900, 0, False)
        d = table_timeline(repo, CAM, "T1", T0, at(1900)).durations(at(1900))
        assert d == pytest.approx({UNOBSERVED: 1800.0, "empty": 100.0})

    def test_hourly_metrics(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        repo.end_run("run1", at(1600))
        metrics = {m.table_id: m for m in hourly_metrics(repo, CAM, T0, at(1600))}
        m = metrics["T1"]
        assert m.hour == T0 and m.sessions_started == 1
        assert m.in_use_seconds == pytest.approx(940, abs=2)  # seated 60 s → left 1000 s
        assert m.unobserved_seconds == pytest.approx(3600 - 1600)  # after the run ended
        # party of 2 from the locked count (80 s: seated + 20 s settle) until they left
        # (1000 s): not during the Away grace that follows (retrospective)
        assert m.guest_seconds == pytest.approx(2 * (1000 - 80))
        assert m.seat_utilisation == pytest.approx(m.guest_seconds / (2 * 1600), abs=1e-3)
        other = metrics["T2"]  # no history: unobserved before the run, empty during it
        assert other.in_use_seconds == 0 and other.guest_seconds == 0
        assert refresh_hourly_metrics(repo, CAM, T0, at(1600)) == len(metrics)
        assert refresh_hourly_metrics(repo, CAM, T0, at(1600)) == len(metrics)  # replaces
        assert rows(repo, "hourly_metrics") == len(metrics)


class TestConsistency:
    def test_clean_history_passes(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        repo.end_run("run1", at(1600))
        report = check_consistency(repo, now=at(1700))
        assert report.ok and report.findings == []
        assert report.checked["transitions"] > 0 and report.checked["sessions"] == 1

    def test_broken_history_is_reported(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        bad = {**transition_event(CAM, repo.transitions(CAM, "T1")[0]), "ts": at(1700).isoformat(),
               "from": "away", "to": "empty"}  # fmt: skip
        repo.insert_event(bad, run_id="run1")
        repo.conn.execute("UPDATE occupancy_sessions SET avg_count = 9")
        report = check_consistency(repo)
        checks = {f.check for f in report.findings if f.severity == "error"}
        assert not report.ok and {"state chain", "session"} <= checks

    def test_overlapping_sessions_and_stale_run(self, repo: Repository) -> None:
        table = Table(repo, "run1")
        meal(table)
        meal(table, offset=1600)  # two sessions, in order: fine
        assert check_consistency(repo).ok
        repo.conn.execute(
            "UPDATE occupancy_sessions SET ended_at = ? WHERE session_no = 1", (ts(at(1700)),)
        )
        assert not check_consistency(repo).ok
        stale = check_consistency(repo, now=at(5000)).findings
        assert any("no heartbeat" in f.detail for f in stale)


class TestWriter:
    def test_background_writes_in_order_and_failures_do_not_raise(
        self, tmp_path: Path, layout: CameraLayout
    ) -> None:
        path = tmp_path / "db.sqlite"
        with DatabaseWriter(path) as db:
            db.call(lambda r: r.register_camera(CAM))
            db.config_version_id = db.call(lambda r: r.register_layout(layout, T0))
            db.run_id = "run1"
            db.call(lambda r: r.start_run("run1", CAM, T0))
            machine = TableStateMachine("T1", TIMERS, capacity=2, start=T0)
            caller = threading.get_ident()
            for i in range(120):
                for tr in machine.observe(TableObservation(at(i), 2 if i < 60 else 0)):
                    db.append(transition_event(CAM, tr))
            db.append({"type": "nonsense"})  # logged and counted, not raised
            seen = db.call(lambda _: threading.get_ident())
            assert seen != caller  # jobs run on the writer thread
            db.flush()
            assert db.failures == 1 and "nonsense" in (db.last_error or "")
        repo = Repository.open(path)  # persisted, readable from another connection
        stored = repo.transitions(CAM, "T1")
        assert [t.to_state for t in stored if t.base] == [S.OCCUPIED, S.AWAY]
        row = repo.conn.execute("SELECT run_id, config_version_id FROM occupancy_events").fetchone()
        assert row["run_id"] == "run1" and row["config_version_id"] is not None
        with pytest.raises(RuntimeError, match="closed"):
            db.append({"type": "transition"})

    def test_unopenable_database_raises_at_start(self, tmp_path: Path) -> None:
        (tmp_path / "dir.sqlite").mkdir()
        with pytest.raises(sqlite3.Error):
            DatabaseWriter(tmp_path / "dir.sqlite")


def test_retention_prunes_old_history_but_keeps_open_sessions(repo: Repository) -> None:
    table = Table(repo, "run1")
    meal(table)  # completed session from 60 s
    table.run(1600, 1700, 0, False)
    table.run(1700, 2000, 2, True)  # a session still open
    repo.upsert_open_sessions(CAM, table.tracker.open_sessions(at(2000)).values(), at(2000))
    repo.record_health(CAM, at(100), "connected", fps=3.0)
    deleted = repo.prune(CAM, at(1650))
    assert deleted["occupancy_sessions"] == 1 and deleted["camera_health"] == 1
    assert deleted["occupancy_events"] > 0
    assert [s["status"] for s in repo.sessions(CAM)] == ["open"]
    assert all(t.timestamp >= at(1650) for t in repo.transitions(CAM))
    assert repo.prune(CAM, at(1650)) == dict.fromkeys(deleted, 0)  # idempotent


def test_a_run_never_goes_back_in_time(repo: Repository) -> None:
    """3.16 drills: a no-frame tick can run a little ahead of the next frame's timestamp.
    The run's last-seen time is its revision on the server: it must only grow."""
    repo.start_run("run9", CAM, at(0))
    repo.touch_run("run9", at(10.013))  # a tick, ahead of the frames
    repo.touch_run("run9", at(10))  # the next frame, 13 ms earlier: not backwards
    (run,) = [r for r in repo.runs(CAM) if r["id"] == "run9"]
    assert run["last_seen_at"] == ts(at(10.013))


@pytest.mark.parametrize("end", [10.0, 10.013])  # before, and exactly at, the last heartbeat
def test_a_run_ends_after_it_was_last_seen(repo: Repository, end: float) -> None:
    """The end changes the run, so its revision must be newer than the last heartbeat's
    (an equal revision is a resend to the server, which would keep the run running)."""
    repo.start_run("run9", CAM, at(0))
    repo.touch_run("run9", at(10.013))
    repo.end_run("run9", at(end))
    (run,) = [r for r in repo.runs(CAM) if r["id"] == "run9"]
    later = at(10.013) + timedelta(microseconds=1)
    assert run["ended_at"] == run["last_seen_at"] == ts(later)


def test_a_normal_end_keeps_its_time(repo: Repository) -> None:
    repo.start_run("run9", CAM, at(0))
    repo.touch_run("run9", at(10))
    repo.end_run("run9", at(20))
    (run,) = [r for r in repo.runs(CAM) if r["id"] == "run9"]
    assert run["ended_at"] == run["last_seen_at"] == ts(at(20))
