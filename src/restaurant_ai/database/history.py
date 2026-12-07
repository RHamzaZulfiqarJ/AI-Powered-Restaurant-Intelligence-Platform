"""History rebuilt from the database (Module 3.1).

Closes the 2.10 limitation "timelines after a restart are rebuilt from the snapshot
onwards": the stored transitions give the displayed-state timeline of any table over
any period, across restarts, and from it the hourly aggregates of plan §13.

Hourly metrics (UTC hours; the API converts to the venue time zone):

* ``in_use_seconds``: the table was taken (Occupied or Away);
* ``unobserved_seconds``: Unknown, i.e. not seen (I-12), excluded from utilisation;
* ``sessions_started``: sessions (any length; short ones are flagged in the session);
* ``guest_seconds``: the locked count (2.8, the party size) integrated over the time
  the table was in use;
* ``seat_utilisation``: guest seconds / (capacity x observed seconds).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from restaurant_ai.database.connection import parse, ts
from restaurant_ai.database.repository import Repository
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.machine import Transition
from restaurant_ai.timers.timeline import TableTimeline

IN_USE = frozenset({TableState.OCCUPIED, TableState.AWAY})


def run_markers(repo: Repository, camera_id: str) -> list[tuple[datetime, TableState]]:
    """Displayed-state changes implied by the runs, in time order.

    * a **fresh** run starts every table Empty (the state machine's initial state);
    * after a run ends, nothing is observed (**Unknown**) until the next run. A run that
      crashed ends at its last heartbeat. The latest run, if not ended, is running.

    A *resumed* run needs no marker: its restored machines report the outage
    themselves (Unknown from the last observation, 2.10).
    """
    runs = repo.runs(camera_id)
    markers: list[tuple[datetime, TableState]] = []
    for i, run in enumerate(runs):
        if run["resumed_from"] is None:
            markers.append((parse(run["started_at"]), TableState.EMPTY))
        end = run["ended_at"] or (run["last_seen_at"] if i + 1 < len(runs) else None)
        if end is not None:
            markers.append((parse(end), TableState.UNKNOWN))
    return sorted(markers, key=lambda m: m[0])


def table_timeline(
    repo: Repository,
    camera_id: str,
    table_id: str,
    start: datetime,
    end: datetime,
    *,
    markers: list[tuple[datetime, TableState]] | None = None,
) -> TableTimeline:
    """Displayed-state timeline of one table over [start, end), across runs.

    The state at ``start`` is the latest of the last displayed change and the last run
    marker before it; **Unknown** if nothing is known (the system was not running).
    Transitions are placed at their ``since`` (retrospective, as in 2.10), clamped so
    the timeline runs forward.
    """
    if markers is None:
        markers = run_markers(repo, camera_id)
    known = [m for m in markers if m[0] < start]
    last = repo.last_shown_before(camera_id, table_id, start)
    if last is not None:
        known.append(last)
    initial = max(known, key=lambda m: m[0])[1] if known else TableState.UNKNOWN
    timeline = TableTimeline(table_id, start, initial=initial)
    changes: list[tuple[datetime, int, Transition]] = [
        (tr.timestamp, 1, tr) for tr in repo.transitions(camera_id, table_id, start=start, end=end)
    ]
    for at, state in markers:
        if start <= at < end:
            reason = "run started" if state is TableState.EMPTY else "not running"
            marker = Transition(table_id, at, state, state, reason, None, at, base=False)
            changes.append((at, 0 if state is TableState.EMPTY else 2, marker))
    for _, _, tr in sorted(changes, key=lambda c: (c[0], c[1])):
        timeline.add(tr)
    return timeline


@dataclass(frozen=True, slots=True)
class HourMetrics:
    table_id: str
    hour: datetime  # UTC hour start
    in_use_seconds: float
    unobserved_seconds: float
    sessions_started: int
    guest_seconds: float
    seat_utilisation: float | None


def _hours(start: datetime, end: datetime) -> list[datetime]:
    hour = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    out = []
    while hour < end:
        out.append(hour)
        hour += timedelta(hours=1)
    return out


def _overlap(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def _count_periods(
    repo: Repository,
    camera_id: str,
    table_id: str,
    h0: datetime,
    h1: datetime,
    markers: list[tuple[datetime, TableState]],
) -> list[tuple[datetime, datetime, int | None]]:
    """The locked count as a step function over [h0, h1).

    Only a **fresh** run start resets it (its tables start Empty, without a count). A
    resumed run restores the count from the snapshot without a new count event, so a
    run end must not reset it; time not observed is excluded by the caller anyway.
    """
    fresh = [at for at, state in markers if state is TableState.EMPTY]
    before = [at for at in fresh if at < h0]
    last = repo.last_count_before(camera_id, table_id, h0)
    initial = None
    if last is not None and not (before and before[-1] >= last[0]):
        initial = last[1]
    steps: list[tuple[datetime, int, int | None]] = [(h0, 0, initial)]
    steps += [(at, 0, None) for at in fresh if h0 <= at < h1]
    steps += [
        (c.timestamp, 1, c.new) for c in repo.count_changes(camera_id, table_id, start=h0, end=h1)
    ]
    steps.sort(key=lambda s: (s[0], s[1]))
    ends = [s[0] for s in steps[1:]] + [h1]
    return [(t0, t1, n) for (t0, _, n), t1 in zip(steps, ends, strict=True)]


def hourly_metrics(
    repo: Repository, camera_id: str, start: datetime, end: datetime
) -> list[HourMetrics]:
    """Metrics per active table and UTC hour, for the whole hours touching [start, end)."""
    hours = _hours(start, end)
    if not hours:
        return []
    h0, h1 = hours[0], hours[-1] + timedelta(hours=1)
    out: list[HourMetrics] = []
    markers = run_markers(repo, camera_id)
    for table in repo.tables(camera_id):
        tid, capacity = table["id"], int(table["capacity"])
        periods = table_timeline(repo, camera_id, tid, h0, h1, markers=markers).periods(h1)
        in_use_periods = [(a, b) for a, b, s in periods if s in IN_USE]
        count_periods = _count_periods(repo, camera_id, tid, h0, h1, markers)
        starts = [
            datetime.fromisoformat(s["started_at"])
            for s in repo.sessions(camera_id, tid, start=h0, end=h1)
        ]
        for hour in hours:
            hour_end = hour + timedelta(hours=1)
            in_use = sum(_overlap(a, b, hour, hour_end) for a, b, s in periods if s in IN_USE)
            unobserved = sum(
                _overlap(a, b, hour, hour_end) for a, b, s in periods if s is TableState.UNKNOWN
            )
            # party size while the table is in use (retrospective: until the guests left,
            # not until the Away grace expired); never while unobserved (I-12)
            guests = 0.0
            for c0, c1, n in count_periods:
                if n:
                    for o0, o1 in in_use_periods:
                        lo, hi = max(c0, o0, hour), min(c1, o1, hour_end)
                        guests += n * max(0.0, (hi - lo).total_seconds())
            observed = 3600.0 - unobserved
            out.append(
                HourMetrics(
                    tid,
                    hour,
                    round(in_use, 3),
                    round(unobserved, 3),
                    sum(hour <= s < hour_end for s in starts),
                    round(guests, 3),
                    round(guests / (capacity * observed), 4) if observed > 0 else None,
                )
            )
    return out


def refresh_hourly_metrics(repo: Repository, camera_id: str, start: datetime, end: datetime) -> int:
    """Recompute and store the hours touching [start, end); returns the rows written."""
    rows = hourly_metrics(repo, camera_id, start, end)
    with repo.transaction() as c:
        for m in rows:
            c.execute(
                "INSERT OR REPLACE INTO hourly_metrics (camera_id, table_id, hour, "
                "in_use_seconds, unobserved_seconds, sessions_started, guest_seconds, "
                "seat_utilisation) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (camera_id, m.table_id, ts(m.hour), m.in_use_seconds, m.unobserved_seconds,
                 m.sessions_started, m.guest_seconds, m.seat_utilisation),
            )  # fmt: skip
    return len(rows)
