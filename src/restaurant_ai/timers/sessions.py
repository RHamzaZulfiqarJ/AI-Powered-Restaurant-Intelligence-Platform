"""Dining sessions per table (Module 2.10).

A session is built from the table's **base** transitions (Module 2.7), its overlay
transitions (outages) and its locked-count changes (Module 2.8):

* **start**: guests seated, backdated to when they sat down (the transition's
  ``since``);
* **away**: breaks that ended with a guest back; the final absence is not a break,
  it is the end of the session;
* **end**: guests left: when the table emptied (``since`` of the grace-expiry
  transition), not when the grace expired;
* **unobserved**: outages inside the session (Unknown), never counted as anything else;
* **peak / average guests**: from the locked count, the average weighted by time;
* **cleaning delay**: guests left → tabletop clear (``since`` of the "tabletop
  cleared" transition), if the table needed cleaning;
* **short**: shorter than ``min_session`` (plan: 2 min): flagged, not counted in
  analytics.

A session is *completed* when the table is Empty again, or when the next session
starts at an uncleared table (cleaning delay then unknown).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from restaurant_ai.core.times import from_iso as _dt
from restaurant_ai.core.times import iso as _iso
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.locked_count import CountChange
from restaurant_ai.state.machine import Transition


@dataclass(frozen=True, slots=True)
class Session:
    table_id: str
    session_id: int
    start: datetime
    end: datetime | None = None  # guests left
    cleared: datetime | None = None  # tabletop clear (if the table needed cleaning)
    needed_cleaning: bool = False
    away_seconds: float = 0.0
    unobserved_seconds: float = 0.0
    peak_guests: int = 0
    mean_guests: float | None = None
    short: bool = False

    @property
    def duration_seconds(self) -> float | None:
        return None if self.end is None else (self.end - self.start).total_seconds()

    @property
    def cleaning_delay_seconds(self) -> float | None:
        if self.end is None or self.cleared is None:
            return None
        return (self.cleared - self.end).total_seconds()

    def as_dict(self) -> dict[str, object]:
        return {
            "table": self.table_id,
            "session": self.session_id,
            "start": self.start.isoformat(),
            "end": _iso(self.end),
            "duration_s": self.duration_seconds,
            "away_s": round(self.away_seconds, 1),
            "unobserved_s": round(self.unobserved_seconds, 1),
            "peak_guests": self.peak_guests,
            "mean_guests": self.mean_guests,
            "needed_cleaning": self.needed_cleaning,
            "cleared": _iso(self.cleared),
            "cleaning_delay_s": self.cleaning_delay_seconds,
            "short": self.short,
        }


@dataclass
class _Open:
    session: Session
    away_since: datetime | None = None
    unobserved_since: datetime | None = None
    counts: list[tuple[datetime, int]] = field(default_factory=list)


class SessionTracker:
    """Feed transitions and count changes of one camera in time order."""

    def __init__(self, min_session_seconds: float = 120.0) -> None:
        self.min_session_seconds = min_session_seconds
        self._open: dict[str, _Open] = {}
        self.completed: list[Session] = []

    def drop(self, table_id: str) -> Session | None:
        """Forget a table's session in progress (the table left the layout, e.g. the
        camera was turned); the history records it as abandoned, not completed."""
        current = self._open.pop(table_id, None)
        return None if current is None else current.session

    def open_sessions(self, now: datetime | None = None) -> dict[str, Session]:
        """Sessions in progress; with ``now``, peak and average guests up to ``now``."""
        if now is None:
            return {tid: o.session for tid, o in self._open.items()}
        return {tid: self._with_guests(o, now) for tid, o in self._open.items()}

    @staticmethod
    def _with_guests(current: _Open, end: datetime) -> Session:
        counts = current.counts
        peak = max((n for _, n in counts), default=0)
        mean = None
        if counts and end > counts[0][0]:
            total = 0.0
            for (t0, n), (t1, _) in zip(counts, [*counts[1:], (end, 0)], strict=True):
                total += n * max(0.0, (min(t1, end) - t0).total_seconds())
            mean = round(total / (end - counts[0][0]).total_seconds(), 2)
        return replace(current.session, peak_guests=peak, mean_guests=mean)

    def on_transition(self, tr: Transition) -> list[Session]:
        """Returns the sessions completed by this transition."""
        tid, at = tr.table_id, tr.since or tr.timestamp
        done: list[Session] = []
        current = self._open.get(tid)
        if not tr.base:  # overlay: account outages inside a session
            if current is not None:
                if tr.to_state is TableState.UNKNOWN and current.unobserved_since is None:
                    current.unobserved_since = at
                elif tr.from_state is TableState.UNKNOWN and current.unobserved_since:
                    gap = (tr.timestamp - current.unobserved_since).total_seconds()
                    current.session = replace(
                        current.session,
                        unobserved_seconds=current.session.unobserved_seconds + max(0.0, gap),
                    )
                    current.unobserved_since = None
            return done
        if tr.to_state is TableState.OCCUPIED and tr.from_state in (
            TableState.EMPTY,
            TableState.NEEDS_CLEANING,
        ):
            if current is not None:  # new guests at an uncleared table
                done.append(self._complete(tid))
            if tr.session_id is not None:
                self._open[tid] = _Open(Session(tid, tr.session_id, at))
        elif current is None:
            return done
        elif tr.to_state is TableState.AWAY:
            current.away_since = at
        elif tr.from_state is TableState.AWAY and tr.to_state is TableState.OCCUPIED:
            if current.away_since is not None:
                away = (at - current.away_since).total_seconds()
                current.session = replace(
                    current.session, away_seconds=current.session.away_seconds + max(0.0, away)
                )
            current.away_since = None
        elif tr.from_state is TableState.AWAY:  # guests left: Empty or Needs Cleaning
            current.session = replace(
                current.session,
                end=at,
                needed_cleaning=tr.to_state is TableState.NEEDS_CLEANING,
            )
            current.away_since = None
            if tr.to_state is TableState.EMPTY:
                done.append(self._complete(tid))
        elif tr.from_state is TableState.NEEDS_CLEANING and tr.to_state is TableState.EMPTY:
            current.session = replace(current.session, cleared=at)
            done.append(self._complete(tid))
        return done

    def on_count(self, change: CountChange) -> None:
        current = self._open.get(change.table_id)
        if current is not None and change.new is not None:
            current.counts.append((change.timestamp, change.new))

    def _complete(self, tid: str) -> Session:
        current = self._open.pop(tid)
        end = current.session.end or current.session.cleared
        session = self._with_guests(current, end) if end is not None else current.session
        duration = session.duration_seconds
        session = replace(
            session, short=duration is not None and duration < self.min_session_seconds
        )
        self.completed.append(session)
        return session

    # ------------------------------------------------------------------ restart

    def snapshot(self) -> dict[str, object]:
        return {
            tid: {
                "session": o.session.as_dict(),
                "away_since": _iso(o.away_since),
                "unobserved_since": _iso(o.unobserved_since),
                "counts": [[t.isoformat(), n] for t, n in o.counts],
            }
            for tid, o in self._open.items()
        }

    def restore(self, data: dict[str, object]) -> None:
        for tid, raw in data.items():
            assert isinstance(raw, dict)
            s = raw["session"]
            assert isinstance(s, dict)
            start = _dt(s["start"])
            assert start is not None
            session = Session(
                tid,
                int(s["session"]),
                start,
                end=_dt(s["end"]),
                needed_cleaning=bool(s["needed_cleaning"]),
                away_seconds=float(s["away_s"]),
                unobserved_seconds=float(s["unobserved_s"]),
            )
            counts = [(datetime.fromisoformat(t), int(n)) for t, n in raw["counts"]]
            self._open[tid] = _Open(
                session, _dt(raw["away_since"]), _dt(raw["unobserved_since"]), counts
            )
