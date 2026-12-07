"""Locked occupancy count per table (Module 2.8, I-03).

A stable number of customers per table that still follows real changes:

* **Evidence**: the observed count is the largest *k* such that at least *k* people
  were seated (Module 2.6) in at least ``count_ratio`` of the frames of the last
  ``evidence_window`` seconds: the presence rule of Module 2.7 applied per person.
  Missed detections (the dominant error) do not pull the count down, as a median
  would; rare false "seated" blips cannot add a guest. Lower than the presence ratio
  of 2.7 (0.3) on purpose: there a phantom occupation is the costly error, here a
  missed guest (scenario sweep in the Module 2.8 report).
* **Increase** after the higher count persists ``t_count_change`` (plan: 30 s).
* **Decrease** after the lower count persists ``t_count_drop`` (120 s). Asymmetric on
  purpose: most drops are a guest hidden by a waiter or out of view for a moment.
* **Forced refresh**: a new session (Module 2.7 confirmed guests seated) adopts the
  observed count at once; Empty / Needs Cleaning lock 0; a locked count above the
  table's capacity is replaced as soon as the observed count fits.
* **Away**: the party's count is kept (the guests are coming back).
* **Unobserved** (outage, table hidden): the count is held, and expires to unknown
  (``None``) after ``t_hold_max``.
* **Never stuck**: if no observation agreed with the locked count for ``t_stuck``,
  even though no single new value lasted long enough, the most frequent observed count
  of that period is locked.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.times import from_iso as _dt
from restaurant_ai.core.times import iso as _iso
from restaurant_ai.occupancy.states import TableState


class LockedCountConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    t_count_change: float = Field(default=30.0, ge=0, description="Higher count must persist")
    t_count_drop: float = Field(default=120.0, ge=0, description="Lower count must persist")
    t_stuck: float = Field(default=300.0, gt=0, description="Force a refresh after no agreement")
    t_hold_max: float = Field(default=600.0, gt=0, description="Max time a count is held unseen")
    evidence_window: float = Field(default=5.0, gt=0)
    count_ratio: float = Field(
        default=0.15, gt=0, le=1, description="Share of frames showing >= k people for count k"
    )

    def scaled(self, factor: float) -> LockedCountConfig:
        if factor <= 0:
            raise ValueError("factor must be > 0")
        names = ("t_count_change", "t_count_drop", "t_stuck", "t_hold_max")
        return self.model_copy(update={n: getattr(self, n) * factor for n in names})


@dataclass(frozen=True, slots=True)
class CountChange:
    table_id: str
    timestamp: datetime
    old: int | None
    new: int | None
    reason: str
    session_id: int | None


class LockedCount:
    def __init__(self, table_id: str, config: LockedCountConfig, capacity: int | None = None):
        self.table_id = table_id
        self.config = config
        self.capacity = capacity
        self.locked: int | None = 0
        self.confirmed_at: datetime | None = None
        self.pending: int | None = None
        self.pending_since: datetime | None = None
        self._session: int | None = None
        self._last_observed: datetime | None = None
        self._last_agree: datetime | None = None
        self._window: deque[tuple[datetime, int]] = deque()
        self._history: deque[tuple[datetime, int]] = deque()

    def update(
        self,
        timestamp: datetime,
        seated: int | None,
        base_state: TableState,
        session_id: int | None,
    ) -> CountChange | None:
        """One frame: ``seated`` from 2.6, or ``None`` if the table was not observed;
        ``base_state`` and ``session_id`` from the table's state machine (2.7)."""
        cfg = self.config
        now = timestamp
        if seated is None:
            unseen = (now - self._last_observed).total_seconds() if self._last_observed else 0.0
            if self.locked is not None and unseen >= cfg.t_hold_max:
                return self._lock(now, None, "unobserved too long", session_id)
            return None
        self._last_observed = now
        self._window.append((now, seated))
        while (now - self._window[0][0]).total_seconds() > cfg.evidence_window:
            self._window.popleft()
        observed = self._observed_count()
        self._history.append((now, observed))
        while (now - self._history[0][0]).total_seconds() > cfg.t_stuck:
            self._history.popleft()

        if base_state in (TableState.EMPTY, TableState.NEEDS_CLEANING):
            self._session = None
            return self._lock(now, 0, "no session", session_id) if self.locked != 0 else None
        if session_id is not None and session_id != self._session:
            self._session = session_id
            return self._lock(now, observed, "new session", session_id, force=True)
        if base_state is TableState.AWAY:
            self._clear_pending()
            return None
        if self.locked is None:
            return self._lock(now, observed, "observed again", session_id)
        if self.capacity is not None and self.locked > self.capacity >= observed:
            return self._lock(now, observed, "above capacity", session_id)
        if observed == self.locked:
            self._clear_pending()
            self._last_agree = now
            return None
        if self.pending != observed:
            self.pending, self.pending_since = observed, now
        needed = cfg.t_count_change if observed > self.locked else cfg.t_count_drop
        assert self.pending_since is not None
        if (now - self.pending_since).total_seconds() >= needed:
            reason = "count increased" if observed > self.locked else "count decreased"
            return self._lock(now, observed, reason, session_id)
        if self._last_agree is not None and (now - self._last_agree).total_seconds() >= cfg.t_stuck:
            mode = Counter(n for _, n in self._history).most_common(1)[0][0]
            if mode != self.locked:
                return self._lock(now, mode, "stuck count refreshed", session_id)
            self._last_agree = now
        return None

    def _observed_count(self) -> int:
        values = [n for _, n in self._window]
        for k in range(max(values), 0, -1):
            if sum(v >= k for v in values) / len(values) >= self.config.count_ratio:
                return k
        return 0

    def _lock(
        self,
        now: datetime,
        value: int | None,
        reason: str,
        session_id: int | None,
        *,
        force: bool = False,
    ) -> CountChange | None:
        old = self.locked
        self.locked = value
        self.confirmed_at = now
        self._last_agree = now
        self._clear_pending()
        if old == value and not force:
            return None
        return CountChange(self.table_id, now, old, value, reason, session_id)

    def snapshot(self) -> dict[str, object]:
        """State to resume after a restart (Module 2.10); pending values are not kept."""
        return {
            "table_id": self.table_id,
            "locked": self.locked,
            "confirmed_at": _iso(self.confirmed_at),
            "session": self._session,
            "last_observed": _iso(self._last_observed),
        }

    @classmethod
    def restore(
        cls, data: dict[str, object], config: LockedCountConfig, capacity: int | None = None
    ) -> LockedCount:
        lc = cls(str(data["table_id"]), config, capacity=capacity)
        locked, session = data["locked"], data["session"]
        lc.locked = None if locked is None else int(str(locked))
        lc.confirmed_at = _dt(data["confirmed_at"])
        lc._session = None if session is None else int(str(session))
        lc._last_observed = _dt(data["last_observed"])
        lc._last_agree = lc.confirmed_at
        return lc

    def _clear_pending(self) -> None:
        self.pending = None
        self.pending_since = None
