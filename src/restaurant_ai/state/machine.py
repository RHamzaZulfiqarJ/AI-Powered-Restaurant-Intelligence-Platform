"""Table state machine with asymmetric timers (Module 2.7, plan section 7, I-03, I-04).

Two layers:

**Base states** follow the dining cycle::

    EMPTY ──seated >= t_enter──► OCCUPIED ──no one seated >= t_absent──► AWAY
      ▲                             ▲                                    │
      │                             └──────── a person is back ──────────┤
      │                                                                  │
      ├──── grace expired, tabletop clear (or not observed*) ◄───────────┤
      │                                                                  │
      └── tabletop clear >= t_clean_confirm ── NEEDS_CLEANING ◄─ grace expired, items on table
                                                    │
                                                    └─ seated >= t_enter ─► OCCUPIED (new session)

    * ``clean_without_tabletop`` (until Module 2.9 provides tabletop evidence)

**Overlay states** take precedence and keep the base state underneath:

* ``UNKNOWN``: no observation for ``t_unknown`` (camera offline, frames dropped).
  The base state is frozen; when observations resume, the display returns to it.
* ``NEEDS_VERIFICATION``: conflicting evidence for ``t_verify`` (more people seated
  than the table's capacity, or people assigned ambiguously between tables).

**Evidence window.** Detection is noisy in both directions: seated people are missed
in some frames, and false "seated" observations appear now and then. Before the
timers, each table's evidence is summarised over the last ``evidence_window``
seconds: *someone is seated* if seated people were observed in at least
``presence_ratio`` of those frames; *conflict* if the median seated count exceeds the
capacity or most frames had ambiguous people. A condition's start is backdated to its
first supporting frame, so the timers keep their meaning. Every timer then measures
how long a summarised condition has held continuously.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from restaurant_ai.core.times import from_iso as _dt
from restaurant_ai.core.times import iso as _iso
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.config import StateTimers

Snapshot = dict[str, object]


BASE_STATES = frozenset(
    {TableState.EMPTY, TableState.OCCUPIED, TableState.AWAY, TableState.NEEDS_CLEANING}
)


@dataclass(frozen=True, slots=True)
class TableObservation:
    timestamp: datetime
    seated: int  # seated people assigned to this table (Module 2.6)
    ambiguous: int = 0  # of which assigned ambiguously
    observed: bool = True  # False: the table could not be seen in this frame


@dataclass(frozen=True, slots=True)
class TabletopObservation:
    timestamp: datetime
    has_items: bool | None  # None: tabletop not observable


@dataclass(frozen=True, slots=True)
class Transition:
    table_id: str
    timestamp: datetime
    from_state: TableState
    to_state: TableState
    reason: str
    session_id: int | None  # the dining session the table is in after the transition
    since: datetime | None = None  # when the condition behind it began (confirmation lags)
    base: bool = True  # a change of the dining cycle (False: an overlay, Unknown / Verification)
    shown: bool = True  # the displayed state changed to ``to_state``


class TableStateMachine:
    def __init__(
        self,
        table_id: str,
        timers: StateTimers,
        *,
        capacity: int | None = None,
        initial: TableState = TableState.EMPTY,
        start: datetime | None = None,
    ) -> None:
        if initial not in BASE_STATES:
            raise ValueError(f"initial state must be one of {sorted(BASE_STATES)}")
        self.table_id = table_id
        self.timers = timers
        self.capacity = capacity
        self.base = initial
        self.state = initial  # what is shown: base, or an overlay
        self.since: datetime | None = start
        self.session_id: int | None = None
        self.session_start: datetime | None = None
        self._sessions = 0
        self._last_observed: datetime | None = start
        self._seated_since: datetime | None = None
        self._absent_since: datetime | None = start if initial is not TableState.OCCUPIED else None
        self._conflict_since: datetime | None = None
        self._items: bool | None = None
        self._clear_since: datetime | None = None
        self._window: deque[TableObservation] = deque()
        if initial in (TableState.OCCUPIED, TableState.AWAY):
            self._start_session(start)

    # ------------------------------------------------------------------ inputs

    def observe(self, obs: TableObservation) -> list[Transition]:
        if not obs.observed:
            return self.tick(obs.timestamp)
        now = obs.timestamp
        out: list[Transition] = []
        if self._last_observed is not None and self.state is not TableState.UNKNOWN:
            # A silence longer than t_unknown without ticks (e.g. after a restart, or
            # frames resuming): show it as Unknown from the last observation first.
            out += self._show(now)
        if self.state is TableState.UNKNOWN:
            # Observations resume. The gap is unobserved: it is evidence of nothing.
            # Seated / conflict evidence restarts; an Occupied table must be seen empty
            # afresh before Away. Away keeps its grace clock (an outage must not extend
            # a session indefinitely).
            self._window.clear()
            self._seated_since = None
            self._conflict_since = None
            if self.base is TableState.OCCUPIED:
                self._absent_since = None
        self._last_observed = now
        self._window.append(obs)
        horizon = self.timers.evidence_window
        while (now - self._window[0].timestamp).total_seconds() > horizon:
            self._window.popleft()
        frames = list(self._window)
        present = sum(f.seated > 0 for f in frames) / len(frames) >= self.timers.presence_ratio
        if present:
            self._absent_since = None
            if self._seated_since is None:  # backdated to the first supporting frame
                self._seated_since = next(f.timestamp for f in frames if f.seated > 0)
        else:
            self._seated_since = None
            if self._absent_since is None:  # backdated to the frame after the last seated one
                last = max((k for k, f in enumerate(frames) if f.seated > 0), default=-1)
                self._absent_since = frames[min(last + 1, len(frames) - 1)].timestamp
        conflict = self._conflicting(frames)
        if not conflict:
            self._conflict_since = None
        elif self._conflict_since is None:
            self._conflict_since = next(f.timestamp for f in frames if self._conflicting([f]))
        out += self._step_base(now)
        out += self._show(now)
        return out

    def observe_tabletop(self, obs: TabletopObservation) -> list[Transition]:
        self._items = obs.has_items
        if obs.has_items is False:
            self._clear_since = self._clear_since or obs.timestamp
        else:
            self._clear_since = None
        out = self._step_base(obs.timestamp) if self.state is not TableState.UNKNOWN else []
        return out + self._show(obs.timestamp)

    def tick(self, now: datetime) -> list[Transition]:
        """Time passes without an observation of this table."""
        return self._show(now)

    def _conflicting(self, frames: list[TableObservation]) -> bool:
        """Over capacity (median seated count) or mostly ambiguous over ``frames``."""
        over = (
            self.capacity is not None
            and statistics.median(f.seated for f in frames) > self.capacity
        )
        ambiguous = sum(f.ambiguous > 0 for f in frames) / len(frames) >= 0.5
        return bool(over or ambiguous)

    # ------------------------------------------------------------------ logic

    def _held(self, since: datetime | None, now: datetime, duration: float) -> bool:
        return since is not None and (now - since).total_seconds() >= duration

    def _step_base(self, now: datetime) -> list[Transition]:
        t = self.timers
        out: list[Transition] = []
        for _ in range(4):  # a long gap can justify more than one step
            before = self.base
            if self.base in (TableState.EMPTY, TableState.NEEDS_CLEANING):
                if self._held(self._seated_since, now, t.t_enter):
                    reason = (
                        "guests seated at an uncleared table"
                        if self.base is TableState.NEEDS_CLEANING
                        else "guests seated"
                    )
                    since = self._seated_since
                    self._start_session(since)
                    self._set_base(TableState.OCCUPIED)
                    out.append(self._transition(now, before, reason, since))
                elif self.base is TableState.NEEDS_CLEANING and self._held(
                    self._clear_since, now, t.t_clean_confirm
                ):
                    self._set_base(TableState.EMPTY)
                    self._end_session()
                    out.append(self._transition(now, before, "tabletop cleared", self._clear_since))
            elif self.base is TableState.OCCUPIED:
                if self._held(self._absent_since, now, t.t_absent):
                    self._set_base(TableState.AWAY)
                    out.append(self._transition(now, before, "nobody seated", self._absent_since))
            elif self.base is TableState.AWAY:
                if self._seated_since is not None:
                    self._set_base(TableState.OCCUPIED)
                    out.append(self._transition(now, before, "guest back", self._seated_since))
                elif self._held(self._absent_since, now, t.t_away_grace):
                    if self._items or (self._items is None and not t.clean_without_tabletop):
                        target, reason = TableState.NEEDS_CLEANING, "guests left, items on table"
                    elif self._items is False:
                        target, reason = TableState.EMPTY, "guests left, table clear"
                    else:
                        target, reason = TableState.EMPTY, "guests left (tabletop not observed)"
                    self._set_base(target)
                    if target is TableState.EMPTY:
                        self._end_session()
                    out.append(self._transition(now, before, reason, self._absent_since))
            if self.base is before:
                break
        return out

    def _show(self, now: datetime) -> list[Transition]:
        """Apply the overlays; emit a transition if the displayed state changes."""
        t = self.timers
        unobserved = self._last_observed is None or (
            (now - self._last_observed).total_seconds() >= t.t_unknown
        )
        since = now
        if unobserved:
            target, reason = TableState.UNKNOWN, "not observed"
            since = self._last_observed or now  # unobserved from the last observation on
        elif self._held(self._conflict_since, now, t.t_verify):
            target, reason = TableState.NEEDS_VERIFICATION, "conflicting evidence"
        else:
            target, reason = self.base, "evidence restored"
        if target is self.state:
            return []
        before = self.state
        self.state = target
        self.since = now
        return [
            Transition(
                self.table_id, now, before, target, reason, self.session_id, since, base=False
            )
        ]

    def _set_base(self, state: TableState) -> None:
        self.base = state

    def _transition(
        self, now: datetime, before: TableState, reason: str, since: datetime | None
    ) -> Transition:
        """A base transition; shown immediately unless an overlay hides it. ``since`` is
        when the condition behind it began (e.g. guests seated, tabletop clear)."""
        shown = self.state in BASE_STATES
        if shown:
            self.state = self.base
            self.since = now
        return Transition(
            self.table_id, now, before, self.base, reason, self.session_id, since or now,
            shown=shown,
        )  # fmt: skip

    # ------------------------------------------------------------------ restart

    def snapshot(self) -> Snapshot:
        """Everything needed to resume after a restart (Module 2.10). Short-lived
        evidence (the evidence window) is not kept: it is rebuilt from new frames."""
        return {
            "table_id": self.table_id,
            "base": self.base.value,
            "state": self.state.value,
            "since": _iso(self.since),
            "session_id": self.session_id,
            "session_start": _iso(self.session_start),
            "sessions": self._sessions,
            "last_observed": _iso(self._last_observed),
            "seated_since": _iso(self._seated_since),
            "absent_since": _iso(self._absent_since),
            "items": self._items,
            "clear_since": _iso(self._clear_since),
        }

    @classmethod
    def restore(
        cls, data: Snapshot, timers: StateTimers, *, capacity: int | None = None
    ) -> TableStateMachine:
        """Resume from :meth:`snapshot`. The time since the snapshot was not observed:
        the next tick shows Unknown from the last observation on, and the table must
        be seen again before its evidence counts (same as after an outage)."""
        machine = cls(str(data["table_id"]), timers, capacity=capacity)
        machine.base = TableState(str(data["base"]))
        machine.state = TableState(str(data["state"]))
        machine.since = _dt(data["since"])
        session_id = data["session_id"]
        machine.session_id = int(str(session_id)) if session_id is not None else None
        machine.session_start = _dt(data["session_start"])
        machine._sessions = int(str(data["sessions"]))
        machine._last_observed = _dt(data["last_observed"])
        machine._seated_since = _dt(data["seated_since"])
        machine._absent_since = _dt(data["absent_since"])
        items = data["items"]
        machine._items = None if items is None else bool(items)
        machine._clear_since = _dt(data["clear_since"])
        return machine

    def _start_session(self, start: datetime | None) -> None:
        self._sessions += 1
        self.session_id = self._sessions
        self.session_start = start

    def _end_session(self) -> None:
        self.session_id = None
        self.session_start = None
