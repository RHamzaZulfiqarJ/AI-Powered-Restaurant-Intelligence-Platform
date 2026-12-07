"""Per-table timeline of the displayed state, and durations (Module 2.10, I-12).

Timestamp arithmetic only, in UTC. Each displayed change takes effect at its
``since`` (when the condition behind it began: guests seated, table emptied, last
observation before an outage), clamped so the timeline never runs backwards. The
timeline is therefore **retrospective**: when the Away grace expires, the table is
known to have been left since the guests walked out, and that time counts as Empty /
Needs Cleaning, not Away. Time in *Unknown* is reported as **unobserved**, never as
empty.

``split_by_day`` attributes a period to local calendar days in the venue's time zone
(``zoneinfo``: midnight and daylight-saving changes handled by the library), while all
stored times stay UTC.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.machine import Transition

UNOBSERVED = "unobserved"


def category(state: TableState) -> str:
    """Reporting category of a displayed state."""
    if state is TableState.UNKNOWN:
        return UNOBSERVED
    return state.value


@dataclass
class TableTimeline:
    table_id: str
    start: datetime
    initial: TableState = TableState.EMPTY
    changes: list[tuple[datetime, TableState]] = field(default_factory=list)

    def add(self, transition: Transition) -> None:
        if transition.table_id != self.table_id or not transition.shown:
            return
        at = transition.since or transition.timestamp
        last = self.changes[-1][0] if self.changes else self.start
        self.changes.append((max(at, last), transition.to_state))

    def state_at(self, moment: datetime) -> TableState:
        state = self.initial
        for at, s in self.changes:
            if at > moment:
                break
            state = s
        return state

    def periods(self, end: datetime) -> list[tuple[datetime, datetime, TableState]]:
        """(start, end, state) from the timeline start to ``end``."""
        out = []
        current_start, current = self.start, self.initial
        for at, state in self.changes:
            if at >= end:
                break
            if at > current_start:
                out.append((current_start, at, current))
            current_start, current = max(at, current_start), state
        if end > current_start:
            out.append((current_start, end, current))
        return out

    def durations(self, end: datetime) -> dict[str, float]:
        """Seconds per reporting category up to ``end``."""
        totals: dict[str, float] = defaultdict(float)
        for a, b, state in self.periods(end):
            totals[category(state)] += (b - a).total_seconds()
        return dict(totals)

    def current(self, now: datetime) -> tuple[TableState, float]:
        """Displayed state and how long it has lasted (seconds) at ``now``."""
        periods = self.periods(now)
        if not periods:
            return self.initial, 0.0
        a, b, state = periods[-1]
        return state, (b - a).total_seconds()


def split_by_day(start: datetime, end: datetime, tz: str) -> dict[date, float]:
    """Seconds of [start, end) per local calendar day in ``tz`` (UTC inputs)."""
    if end <= start:
        return {}
    zone = ZoneInfo(tz)
    out: dict[date, float] = {}
    cursor = start
    while cursor < end:
        local_day = cursor.astimezone(zone).date()
        next_midnight = datetime.combine(local_day + timedelta(days=1), time(0), zone)
        boundary = min(end, next_midnight.astimezone(start.tzinfo))
        out[local_day] = out.get(local_day, 0.0) + (boundary - cursor).total_seconds()
        cursor = boundary
    return out


def timelines(
    table_ids: Iterable[str], transitions: Iterable[Transition], start: datetime
) -> dict[str, TableTimeline]:
    out = {tid: TableTimeline(tid, start) for tid in table_ids}
    for tr in transitions:
        if tr.table_id in out:
            out[tr.table_id].add(tr)
    return out
