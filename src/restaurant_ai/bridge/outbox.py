"""The outbox: what the server has not confirmed yet (Module 3.9).

Database triggers (migration 2) append every inserted or updated history row to
``outbox_changes`` with a sequence number. The outbox reads the changes after the
position the server last confirmed, turns the rows into contract messages (the
converters of 3.7) and moves the position forward only after the server's answer.

* **Nothing is lost:** a crash or a refused batch leaves the position where it was,
  so the same changes are read and sent again (the server recognises duplicates).
* **Updates are covered:** a session that is refreshed, then completed, is sent each
  time with its current content and revision.
* **Several changes of one row** in one read are sent once, with the current content.
* **A row deleted in the meantime** (history pruning) is skipped.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from restaurant_ai.contract import convert
from restaurant_ai.contract.v1 import EventMessage
from restaurant_ai.database.connection import connect

STREAM = "server"  # the position of the ASP.NET Core server
TABLES = (
    "config_versions", "runs", "occupancy_events", "count_events",
    "occupancy_sessions", "hourly_metrics", "camera_health",
)  # fmt: skip


@dataclass(frozen=True)
class Read:
    messages: list[EventMessage]
    last_seq: int | None  # the position to confirm once the messages are delivered
    skipped: int  # changes whose row no longer exists


class Outbox:
    def __init__(self, path: Path, stream: str = STREAM) -> None:
        self.path, self.stream = path, stream
        self._conn = connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._hashes: dict[int, str] = {}

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ position

    def position(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT sent_seq FROM outbox_state WHERE stream = ?", (self.stream,)
            ).fetchone()
        return int(row[0]) if row else 0

    def confirm(self, seq: int) -> None:
        """The server has the changes up to ``seq``."""
        now = datetime.now(UTC).isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO outbox_state (stream, sent_seq, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT (stream) DO UPDATE SET sent_seq = MAX(sent_seq, excluded.sent_seq), "
                "updated_at = excluded.updated_at",
                (self.stream, seq, now),
            )

    def backlog(self) -> int:
        position = self.position()
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM outbox_changes WHERE seq > ?", (position,)
            ).fetchone()
        return int(row[0])

    def prune(self) -> int:
        """Forget changes the server has confirmed; returns how many."""
        position = self.position()
        with self._lock:
            cur = self._conn.execute("DELETE FROM outbox_changes WHERE seq <= ?", (position,))
        return int(cur.rowcount)

    # ------------------------------------------------------------------ reading

    def read(self, limit: int) -> Read:
        """Up to ``limit`` changes after the confirmed position, as messages."""
        position = self.position()
        with self._lock:
            changes = self._conn.execute(
                "SELECT seq, table_name, row_id, changed_at FROM outbox_changes "
                "WHERE seq > ? ORDER BY seq LIMIT ?",
                (position, limit),
            ).fetchall()
            if not changes:
                return Read([], None, 0)
            latest: dict[tuple[str, int], str] = {}  # one message per row, newest change time
            order: list[tuple[str, int]] = []
            for c in changes:
                key = (c["table_name"], c["row_id"])
                if key not in latest:
                    order.append(key)
                latest[key] = c["changed_at"]
            messages: list[EventMessage] = []
            skipped = 0
            for table, row_id in order:
                if table not in TABLES:
                    skipped += 1
                    continue
                row = self._conn.execute(
                    f"SELECT * FROM {table} WHERE rowid = ?",  # noqa: S608  # fixed table names
                    (row_id,),
                ).fetchone()
                if row is None:
                    skipped += 1
                    continue
                messages.append(self._message(table, dict(row), latest[(table, row_id)]))
        return Read(messages, int(changes[-1]["seq"]), skipped)

    def _layout_hashes(self) -> dict[int, str]:
        rows = self._conn.execute("SELECT id, hash FROM config_versions").fetchall()
        self._hashes = {int(r["id"]): str(r["hash"]) for r in rows}
        return self._hashes

    def _hashes_for(self, row: dict[str, Any]) -> dict[int, str]:
        version = row.get("config_version_id")
        if version is not None and version not in self._hashes:
            return self._layout_hashes()
        return self._hashes

    def _message(self, table: str, row: dict[str, Any], changed_at: str) -> EventMessage:
        if table == "config_versions":
            return convert.layout_version_message(row)
        if table == "runs":
            return convert.run_message(row, self._hashes_for(row))
        if table == "occupancy_events":
            return convert.state_change_message(row, self._hashes_for(row))
        if table == "count_events":
            return convert.party_size_change_message(row, self._hashes_for(row))
        if table == "occupancy_sessions":
            return convert.session_message(row)
        if table == "hourly_metrics":
            return convert.hourly_metrics_message(row, datetime.fromisoformat(changed_at))
        return convert.camera_health_message(row)
