"""Repository: the only code that knows SQL (Module 3.1, plan §4.1).

The pipeline and the API talk to ``Repository`` methods, never to tables, so SQLite
can later be replaced (PostgreSQL / SQL Server) without touching CV code.

One ``Repository`` wraps one connection and is used from one thread. In the pipeline
that thread is the background ``DatabaseWriter``; the API opens its own read
connections (WAL lets readers and the writer work at the same time).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

from restaurant_ai.database.connection import (
    connect,
    parse,
    parse_or_none,
    ts,
    ts_or_none,
    ts_text,
)
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.locked_count import CountChange
from restaurant_ai.state.machine import Transition
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.timers.sessions import Session
from restaurant_ai.timers.snapshot import usable_snapshot

SESSION_STATUSES = ("open", "completed", "abandoned")


class Repository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def open(cls, path: Any) -> Repository:
        return cls(connect(path))

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # ---------------------------------------------------------------- registry

    def register_camera(
        self,
        camera_id: str,
        *,
        name: str | None = None,
        branch_id: str = "main",
        branch_name: str = "Main",
        timezone: str = "UTC",
    ) -> None:
        with self.transaction() as c:
            c.execute(
                "INSERT INTO branches (id, name, timezone) VALUES (?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET timezone = excluded.timezone",
                (branch_id, branch_name, timezone),
            )
            c.execute(
                "INSERT INTO cameras (id, branch_id, name) VALUES (?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET branch_id = excluded.branch_id",
                (camera_id, branch_id, name or camera_id),
            )

    def register_layout(
        self, layout: CameraLayout, at: datetime, *, camera_id: str | None = None
    ) -> int:
        """Store this layout version (once per content hash) and make its tables the
        active ones for ``camera_id`` (default: the layout's camera); returns the config
        version id that events are tagged with."""
        camera_id = camera_id or layout.camera_id
        digest = layout.content_hash()
        with self.transaction() as c:
            c.execute(
                "INSERT OR IGNORE INTO config_versions (camera_id, hash, created_at, content_json)"
                " VALUES (?, ?, ?, ?)",
                (camera_id, digest, ts(at), layout.model_dump_json()),
            )
            version_id = int(
                c.execute(
                    "SELECT id FROM config_versions WHERE camera_id = ? AND hash = ?",
                    (camera_id, digest),
                ).fetchone()[0]
            )
            c.execute("UPDATE restaurant_tables SET active = 0 WHERE camera_id = ?", (camera_id,))
            for table in layout.tables:
                c.execute(
                    "INSERT INTO restaurant_tables "
                    "(camera_id, id, label, capacity, group_id, active, config_version_id) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT (camera_id, id) DO UPDATE SET "
                    "label = excluded.label, capacity = excluded.capacity, "
                    "group_id = excluded.group_id, active = 1, "
                    "config_version_id = excluded.config_version_id",
                    (camera_id, table.id, table.label or table.id, table.effective_capacity,
                     table.group, version_id),
                )  # fmt: skip
                for seat in table.seats:
                    c.execute(
                        "INSERT INTO seats (camera_id, id, table_id, seat_type, polygon_json) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (camera_id, id) DO UPDATE SET "
                        "table_id = excluded.table_id, seat_type = excluded.seat_type, "
                        "polygon_json = excluded.polygon_json",
                        (camera_id, seat.id, table.id, seat.type.value,
                         json.dumps(seat.model_dump(mode="json")["polygon"])),
                    )  # fmt: skip
        return version_id

    def tables(self, camera_id: str, *, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM restaurant_tables WHERE camera_id = ?"
        if active_only:
            sql += " AND active = 1"
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY id", (camera_id,))]

    # -------------------------------------------------------------------- runs

    def start_run(
        self,
        run_id: str,
        camera_id: str,
        started_at: datetime,
        *,
        resumed_from: datetime | None = None,
        config_version_id: int | None = None,
    ) -> None:
        with self.transaction() as c:
            c.execute(
                "INSERT INTO runs (id, camera_id, started_at, last_seen_at, resumed_from, "
                "config_version_id) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, camera_id, ts(started_at), ts(started_at),
                 None if resumed_from is None else ts(resumed_from), config_version_id),
            )  # fmt: skip

    def touch_run(self, run_id: str, at: datetime) -> None:
        """Heartbeat: the run was alive at ``at`` (bounds its coverage after a crash).

        Never backwards: a no-frame tick can run a little ahead of the next frame's
        timestamp, and the run's revision (its last-seen time) must only grow, or the
        server keeps the older version (3.16 drills). Stored times are fixed-width UTC
        text, so text order is time order."""
        with self.transaction() as c:
            c.execute(
                "UPDATE runs SET last_seen_at = MAX(?, COALESCE(last_seen_at, ?)) WHERE id = ?",
                (ts(at), ts(at), run_id),
            )

    def end_run(self, run_id: str, ended_at: datetime) -> None:
        """The run ended, after it was last seen.

        The end changes the run, so its revision (the end time) must be newer than the
        last heartbeat's, which usually has the same time: a server that already has the
        heartbeat version would take an equal revision for a resend and keep the run
        "running" (3.16 drills). An end at or before the last heartbeat is therefore
        placed one microsecond after it."""
        with self.transaction() as c:
            row = c.execute("SELECT last_seen_at FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is not None and row[0] is not None:
                seen = parse(row[0])
                if ended_at <= seen:
                    ended_at = seen + timedelta(microseconds=1)
            c.execute(
                "UPDATE runs SET ended_at = ?, last_seen_at = ? WHERE id = ?",
                (ts(ended_at), ts(ended_at), run_id),
            )

    def runs(self, camera_id: str) -> list[dict[str, Any]]:
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM runs WHERE camera_id = ? ORDER BY started_at", (camera_id,)
            )
        ]

    # ------------------------------------------------------------------ events

    def insert_event(
        self,
        event: dict[str, Any],
        *,
        run_id: str | None = None,
        config_version_id: int | None = None,
    ) -> bool:
        """Store one event dict of ``timers.events``; ``False`` if it was already stored
        (idempotent: the same event replayed never adds a row)."""
        kind = event["type"]
        with self.transaction() as c:
            if kind == "transition":
                cur = c.execute(
                    "INSERT OR IGNORE INTO occupancy_events (camera_id, table_id, ts, since, "
                    "from_state, to_state, reason, session_no, base, shown, run_id, "
                    "config_version_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event["camera"], event["table"], ts_text(event["ts"]),
                     ts_or_none(event["since"]), event["from"], event["to"], event["reason"],
                     event["session"], int(event["base"]), int(event["shown"]), run_id,
                     config_version_id),
                )  # fmt: skip
            elif kind == "count":
                cur = c.execute(
                    "INSERT OR IGNORE INTO count_events (camera_id, table_id, ts, from_count, "
                    "to_count, reason, session_no, run_id, config_version_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event["camera"], event["table"], ts_text(event["ts"]), event["from"],
                     event["to"], event["reason"], event["session"], run_id, config_version_id),
                )  # fmt: skip
            elif kind == "session":
                return self._upsert_session(c, event["camera"], event, "completed", event["ts"])
            else:
                raise ValueError(f"unknown event type {kind!r}")
            return cur.rowcount == 1

    def upsert_open_sessions(
        self, camera_id: str, sessions: Iterable[Session], at: datetime
    ) -> None:
        """Keep sessions in progress visible (peak / average guests so far)."""
        with self.transaction() as c:
            for s in sessions:
                self._upsert_session(c, camera_id, s.as_dict(), "open", at.isoformat())

    @staticmethod
    def _upsert_session(
        c: sqlite3.Connection, camera_id: str, s: dict[str, Any], status: str, at: str
    ) -> bool:
        cur = c.execute(
            "INSERT INTO occupancy_sessions (camera_id, table_id, session_no, started_at, "
            "ended_at, cleared_at, status, duration_seconds, away_seconds, unobserved_seconds, "
            "peak_count, avg_count, needed_cleaning, cleaning_delay_seconds, short, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (camera_id, table_id, started_at) DO UPDATE SET "
            "session_no = excluded.session_no, ended_at = excluded.ended_at, "
            "cleared_at = excluded.cleared_at, status = excluded.status, "
            "duration_seconds = excluded.duration_seconds, away_seconds = excluded.away_seconds, "
            "unobserved_seconds = excluded.unobserved_seconds, peak_count = excluded.peak_count, "
            "avg_count = excluded.avg_count, needed_cleaning = excluded.needed_cleaning, "
            "cleaning_delay_seconds = excluded.cleaning_delay_seconds, short = excluded.short, "
            "updated_at = excluded.updated_at "
            # a completed session is final: a late 'open' update never reopens it
            "WHERE occupancy_sessions.status = 'open'",
            (camera_id, s["table"], s["session"], ts_text(s["start"]), ts_or_none(s["end"]),
             ts_or_none(s["cleared"]), status, s["duration_s"], s["away_s"], s["unobserved_s"],
             s["peak_guests"], s["mean_guests"], int(s["needed_cleaning"]),
             s["cleaning_delay_s"], int(s["short"]), ts_text(at)),
        )  # fmt: skip
        return cur.rowcount == 1

    def abandon_open_sessions(
        self, camera_id: str, at: datetime, *, keep: Iterable[tuple[str, datetime]] = ()
    ) -> int:
        """Mark sessions left open by an earlier run as abandoned (never completed),
        except ``keep`` (table, start): sessions a resumed run continues."""
        kept = {(table, ts(start)) for table, start in keep}
        rows = self.conn.execute(
            "SELECT id, table_id, started_at FROM occupancy_sessions "
            "WHERE camera_id = ? AND status = 'open'",
            (camera_id,),
        ).fetchall()
        stale = [r["id"] for r in rows if (r["table_id"], r["started_at"]) not in kept]
        with self.transaction() as c:
            for row_id in stale:
                c.execute(
                    "UPDATE occupancy_sessions SET status = 'abandoned', updated_at = ? "
                    "WHERE id = ?",
                    (ts(at), row_id),
                )
        return len(stale)

    # --------------------------------------------------------------- retention

    def prune(self, camera_id: str, before: datetime) -> dict[str, int]:
        """Delete this camera's history older than ``before`` (plan D-07: events kept 12
        months). Sessions still open are kept whatever their age; runs, layout versions
        and snapshots are small and kept (snapshots are already capped)."""
        cutoff = ts(before)
        deleted: dict[str, int] = {}
        with self.transaction() as c:
            for table, column in (
                ("occupancy_events", "ts"),
                ("count_events", "ts"),
                ("camera_health", "ts"),
                ("hourly_metrics", "hour"),
            ):
                cur = c.execute(
                    f"DELETE FROM {table} WHERE camera_id = ? AND {column} < ?",  # noqa: S608
                    (camera_id, cutoff),
                )  # table and column names are the constants above
                deleted[table] = cur.rowcount
            cur = c.execute(
                "DELETE FROM occupancy_sessions WHERE camera_id = ? AND started_at < ? "
                "AND status != 'open'",
                (camera_id, cutoff),
            )
            deleted["occupancy_sessions"] = cur.rowcount
        return deleted

    # --------------------------------------------------------------- snapshots

    def save_snapshot(self, data: dict[str, Any], *, keep: int = 20) -> None:
        """Store a ``timers.build_snapshot`` dict; keeps the newest ``keep`` per camera."""
        camera_id = data["camera_id"]
        with self.transaction() as c:
            c.execute(
                "INSERT INTO state_snapshots (camera_id, layout_hash, taken_at, state_json) "
                "VALUES (?, ?, ?, ?)",
                (camera_id, data["layout_hash"], ts_text(data["taken_at"]),
                 json.dumps(data, separators=(",", ":"))),
            )  # fmt: skip
            c.execute(
                "DELETE FROM state_snapshots WHERE camera_id = ? AND id NOT IN ("
                "SELECT id FROM state_snapshots WHERE camera_id = ? "
                "ORDER BY taken_at DESC, id DESC LIMIT ?)",
                (camera_id, camera_id, keep),
            )

    def latest_snapshot(self, camera_id: str, layout_hash: str) -> dict[str, Any] | None:
        """The newest snapshot of this camera, if it was taken with this layout."""
        row = self.conn.execute(
            "SELECT state_json FROM state_snapshots WHERE camera_id = ? "
            "ORDER BY taken_at DESC, id DESC LIMIT 1",
            (camera_id,),
        ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row["state_json"])
        except json.JSONDecodeError:
            return None
        return usable_snapshot(data, camera_id=camera_id, layout_hash=layout_hash)

    # ------------------------------------------------------------------ health

    def record_health(
        self,
        camera_id: str,
        at: datetime,
        status: str,
        *,
        fps: float | None = None,
        latency_ms: float | None = None,
    ) -> None:
        with self.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO camera_health (camera_id, ts, status, fps, latency_ms) "
                "VALUES (?, ?, ?, ?, ?)",
                (camera_id, ts(at), status, fps, latency_ms),
            )
            c.execute(
                "UPDATE cameras SET status = ?, last_seen_at = ? WHERE id = ?",
                (status, ts(at), camera_id),
            )

    # ----------------------------------------------------------------- queries

    def transitions(
        self,
        camera_id: str,
        table_id: str | None = None,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        shown_only: bool = False,
        limit: int | None = None,
    ) -> list[Transition]:
        """Stored transitions in time order (``start`` <= ts < ``end``); ``shown_only``:
        displayed changes only; ``limit``: the oldest ``limit`` rows."""
        sql, args = self._range(
            "SELECT * FROM occupancy_events WHERE camera_id = ?", camera_id, table_id, start, end
        )
        if shown_only:
            sql += " AND shown = 1"
        return [
            Transition(
                r["table_id"],
                parse(r["ts"]),
                TableState(r["from_state"]),
                TableState(r["to_state"]),
                r["reason"],
                r["session_no"],
                parse_or_none(r["since"]),
                base=bool(r["base"]),
                shown=bool(r["shown"]),
            )
            for r in self.conn.execute(sql + " ORDER BY ts, id" + _limit(limit), args)
        ]

    def event_rows(self, camera_id: str) -> list[dict[str, Any]]:
        """Raw transition rows (with run ids) in insertion order, for consistency checks."""
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM occupancy_events WHERE camera_id = ? ORDER BY id", (camera_id,)
            )
        ]

    def last_shown_before(
        self, camera_id: str, table_id: str, moment: datetime
    ) -> tuple[datetime, TableState] | None:
        """Time and target of the last displayed change before ``moment``."""
        row = self.conn.execute(
            "SELECT ts, to_state FROM occupancy_events WHERE camera_id = ? AND table_id = ? "
            "AND shown = 1 AND ts < ? ORDER BY ts DESC, id DESC LIMIT 1",
            (camera_id, table_id, ts(moment)),
        ).fetchone()
        return None if row is None else (parse(row["ts"]), TableState(row["to_state"]))

    def count_changes(
        self,
        camera_id: str,
        table_id: str | None = None,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> list[CountChange]:
        sql, args = self._range(
            "SELECT * FROM count_events WHERE camera_id = ?", camera_id, table_id, start, end
        )
        return [
            CountChange(
                r["table_id"],
                parse(r["ts"]),
                r["from_count"],
                r["to_count"],
                r["reason"],
                r["session_no"],
            )
            for r in self.conn.execute(sql + " ORDER BY ts, id" + _limit(limit), args)
        ]

    def last_count_before(
        self, camera_id: str, table_id: str, moment: datetime
    ) -> tuple[datetime, int | None] | None:
        """Time and value of the last locked-count change before ``moment``."""
        row = self.conn.execute(
            "SELECT ts, to_count FROM count_events WHERE camera_id = ? AND table_id = ? "
            "AND ts < ? ORDER BY ts DESC, id DESC LIMIT 1",
            (camera_id, table_id, ts(moment)),
        ).fetchone()
        return None if row is None else (parse(row["ts"]), row["to_count"])

    def sessions(
        self,
        camera_id: str | None = None,
        table_id: str | None = None,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        status: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Sessions that started in [start, end), oldest first (the oldest ``limit``)."""
        clauses, args = [], []
        for column, value in (("camera_id", camera_id), ("table_id", table_id),
                              ("status", status)):  # fmt: skip
            if value is not None:
                clauses.append(f"{column} = ?")
                args.append(value)
        if start is not None:
            clauses.append("started_at >= ?")
            args.append(ts(start))
        if end is not None:
            clauses.append("started_at < ?")
            args.append(ts(end))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return [
            dict(r)
            for r in self.conn.execute(
                # columns and operators are fixed strings; values are bound parameters
                f"SELECT * FROM occupancy_sessions{where} ORDER BY started_at, id"  # noqa: S608
                + _limit(limit),
                args,
            )
        ]

    def cameras(self) -> list[dict[str, Any]]:
        """Registered cameras with their last recorded status."""
        return [dict(r) for r in self.conn.execute("SELECT * FROM cameras ORDER BY id")]

    def stored_hourly_metrics(
        self,
        camera_id: str,
        table_id: str | None = None,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Hourly metrics as last refreshed by the service (hour in [start, end))."""
        sql, args = "SELECT * FROM hourly_metrics WHERE camera_id = ?", [camera_id]
        if table_id is not None:
            sql += " AND table_id = ?"
            args.append(table_id)
        if start is not None:
            sql += " AND hour >= ?"
            args.append(ts(start))
        if end is not None:
            sql += " AND hour < ?"
            args.append(ts(end))
        return [
            dict(r)
            for r in self.conn.execute(sql + " ORDER BY hour, table_id" + _limit(limit), args)
        ]

    @staticmethod
    def _range(
        sql: str,
        camera_id: str,
        table_id: str | None,
        start: datetime | None,
        end: datetime | None,
    ) -> tuple[str, list[Any]]:
        args: list[Any] = [camera_id]
        if table_id is not None:
            sql += " AND table_id = ?"
            args.append(table_id)
        if start is not None:
            sql += " AND ts >= ?"
            args.append(ts(start))
        if end is not None:
            sql += " AND ts < ?"
            args.append(ts(end))
        return sql, args


def _limit(limit: int | None) -> str:
    if limit is None:
        return ""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    return f" LIMIT {int(limit)}"
