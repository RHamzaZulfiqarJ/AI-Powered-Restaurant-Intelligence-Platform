"""Compare the server's data with the pipeline's own history (Module 3.16).

After an outage (server down, network loss, a crash) the question is: did everything
arrive, exactly once, in its latest form? The pipeline's history is the truth; this module
rebuilds from it the messages the outbox would send (the 3.7 converters, as
:mod:`restaurant_ai.bridge.outbox` does) and compares them with what the server stored
(``GET /api/v1/pipelines/{id}/stored/{type}``, admin):

* **append-only** messages (layout versions, state and party-size changes, camera health):
  by message id — each must be on the server;
* **upserts** (runs, sessions, hourly figures): by natural key, and their current content
  must match (a session that was completed after an outage must be completed there too);
* **cameras**: every camera in the history must be known to the server.

Rows the server has but the pipeline no longer has are reported separately: the pipeline
prunes its history after ``retention_days``, so they are expected, not errors.

A running pipeline never stops writing (camera health every few seconds), so the comparison
covers what the server has **confirmed**: rows whose latest change is at or before the
outbox's confirmed position. Rows changed after it are still on their way; they are counted
(``pending``) and left out, never reported as missing. Read the pipeline's side **before**
the server's: the server stores a batch before the pipeline confirms it, so everything
confirmed at that moment is already there.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from restaurant_ai.bridge.outbox import STREAM, TABLES, Outbox
from restaurant_ai.contract.v1 import EventMessage

APPEND_ONLY = ("layout_version", "state_change", "party_size_change", "camera_health")
UPSERTS = ("run", "session", "hourly_metrics")
TYPES = ("camera", *UPSERTS, *APPEND_ONLY)

# the natural key of each upsert, and the fields whose current value must match
KEYS: dict[str, tuple[str, ...]] = {
    "run": ("run_id",),
    "session": ("camera_id", "table_id", "started_at"),
    "hourly_metrics": ("camera_id", "table_id", "hour"),
}
CONTENT: dict[str, tuple[str, ...]] = {
    "run": ("ended_at", "last_seen_at", "resumed_from"),
    "session": (
        "status", "ended_at", "cleared_at", "duration_seconds", "away_seconds",
        "unobserved_seconds", "peak_count", "needed_cleaning", "cleaning_delay_seconds", "short",
    ),
    "hourly_metrics": ("in_use_seconds", "unobserved_seconds", "sessions_started", "guest_seconds"),
}  # fmt: skip

Key = tuple[Any, ...]
DATES = frozenset({"started_at", "ended_at", "cleared_at", "hour", "last_seen_at", "resumed_from"})


@dataclass
class TypeResult:
    """One message type: how many the pipeline has, the server has, and what differs."""

    type: str
    expected: int
    stored: int
    missing: list[str] = field(default_factory=list)  # on the pipeline, not on the server
    different: list[str] = field(default_factory=list)  # both, but not the current content
    extra: int = 0  # on the server only (pruned from the pipeline's history)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.different


@dataclass
class Comparison:
    results: list[TypeResult]
    pending: int  # changes after the confirmed position: on their way, left out

    @property
    def ok(self) -> bool:
        """Everything the server confirmed is there, in that form."""
        return all(r.ok for r in self.results)

    @property
    def settled(self) -> bool:
        """Nothing on its way: the comparison covered the whole history."""
        return self.pending == 0


# ------------------------------------------------------------------ the pipeline's side


def expected_messages(database: Path, stream: str = STREAM) -> dict[str, dict[Key, EventMessage]]:
    """Every history row the server has confirmed, as the message the outbox sent, by type
    and key (rows changed after the confirmed position are left out: still on their way)."""
    outbox = Outbox(database, stream)
    try:
        conn = outbox._conn  # the outbox's own connection and converters
        confirmed = outbox.position()
        out: dict[str, dict[Key, EventMessage]] = {t: {} for t in TYPES}
        changed = _last_changes(conn)
        for table in TABLES:
            for row in conn.execute(f"SELECT rowid AS _rowid, * FROM {table}"):  # noqa: S608
                data = dict(row)
                last = changed.get((table, int(data.pop("_rowid"))))
                if last is not None and last[0] > confirmed:
                    continue  # changed since the last confirmation: not compared yet
                message = outbox._message(table, data, last[1] if last else _now_text())
                out[message.type][key_of(message.type, message.model_dump())] = message
        for run in out["run"].values():
            out["camera"][(run.camera_id,)] = run  # the cameras seen in the history
        return out
    finally:
        outbox.close()


def pending_changes(database: Path, stream: str = STREAM) -> int:
    """Changes after the position the server last confirmed (not delivered yet)."""
    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        row = conn.execute("SELECT sent_seq FROM outbox_state WHERE stream = ?", (stream,))
        sent = (row.fetchone() or (0,))[0]
        newest = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM outbox_changes").fetchone()[0]
        return max(0, int(newest) - int(sent))
    except sqlite3.OperationalError:  # no outbox yet: nothing was ever queued
        return 0
    finally:
        conn.close()


def _last_changes(conn: sqlite3.Connection) -> dict[tuple[str, int], tuple[int, str]]:
    """Each row's last change: its sequence number and time (the hourly figures' revision)."""
    try:
        rows = conn.execute(
            "SELECT table_name, row_id, MAX(seq), MAX(changed_at) FROM outbox_changes GROUP BY 1, 2"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {(str(t), int(r)): (int(q), str(c)) for t, r, q, c in rows}


def _now_text() -> str:
    from datetime import UTC

    return datetime.now(UTC).isoformat()


# ------------------------------------------------------------------ comparing


def key_of(kind: str, data: Mapping[str, Any]) -> Key:
    """The identity of a message: its id (append-only), natural key (upserts) or camera.
    A server row has its own numeric ``id``; the message's id is its ``message_id``."""
    if kind in APPEND_ONLY:
        return (str(data["message_id"] if "message_id" in data else data["id"]),)
    if kind == "camera":
        return (str(data["camera_id"]),)
    return tuple(_value(k, data[k]) for k in KEYS[kind])


def _value(name: str, value: Any) -> Any:
    """Comparable form: dates as aware datetimes (the server writes ISO 8601 text)."""
    if name in DATES and isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


def _same(name: str, a: Any, b: Any) -> bool:
    a, b = _value(name, a), _value(name, b)
    if isinstance(a, float) or isinstance(b, float):
        if a is None or b is None:
            return a is b
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-6)
    return bool(a == b)


def compare(
    expected: Mapping[str, Mapping[Key, EventMessage]],
    stored: Mapping[str, Iterable[Mapping[str, Any]]],
    pending: int = 0,
) -> Comparison:
    results = []
    for kind in TYPES:
        mine = {k: m.model_dump() for k, m in expected.get(kind, {}).items()}
        theirs = {key_of(kind, row): row for row in stored.get(kind, [])}
        result = TypeResult(kind, len(mine), len(theirs))
        for k, message in mine.items():
            row = theirs.get(k)
            if row is None:
                result.missing.append(_label(k))
                continue
            for name in CONTENT.get(kind, ()):
                if not _same(name, message.get(name), row.get(name)):
                    result.different.append(
                        f"{_label(k)}: {name} {message.get(name)!r} here, {row.get(name)!r} there"
                    )
        result.extra = len(set(theirs) - set(mine))
        results.append(result)
    return Comparison(results, pending)


def _label(key: Key) -> str:
    return "/".join(v.isoformat() if isinstance(v, datetime) else str(v) for v in key)


# ------------------------------------------------------------------ the server's side


Fetch = Callable[[str, dict[str, Any]], dict[str, Any]]


def stored_messages(fetch: Fetch, pipeline_id: str) -> dict[str, list[dict[str, Any]]]:
    """Every stored row of every type for the pipeline; ``fetch(path, params)`` returns the
    JSON of a GET (signed in as an admin)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in TYPES:
        rows: list[dict[str, Any]] = []
        after: int | None = None
        while True:
            params: dict[str, Any] = {"limit": 5000}
            if after is not None:
                params["after_id"] = after
            page = fetch(f"/api/v1/pipelines/{pipeline_id}/stored/{kind}", params)
            rows.extend(page["items"])
            if not page["truncated"]:
                break
            after = int(page["next_after_id"])
        out[kind] = rows
    return out


def report(comparison: Comparison) -> str:
    """A plain-text table, with the first differences of each type."""
    lines = [
        f"{'Type':<18} {'Pipeline':>9} {'Server':>8} {'Missing':>8} {'Different':>10} {'Extra':>6}"
    ]
    for r in comparison.results:
        lines.append(
            f"{r.type:<18} {r.expected:>9} {r.stored:>8} {len(r.missing):>8} "
            f"{len(r.different):>10} {r.extra:>6}"
        )
    for r in comparison.results:
        for item in r.missing[:5]:
            lines.append(f"  missing {r.type}: {item}")
        for item in r.different[:5]:
            lines.append(f"  different {r.type}: {item}")
    if comparison.ok:
        lines.append(
            "Everything the server confirmed is there, in its latest form."
            if comparison.pending
            else "Everything in the pipeline's history is on the server, in its latest form."
        )
    if comparison.pending:
        lines.append(
            f"{comparison.pending} change(s) after the last confirmation are still on their "
            "way and were left out (normal while the pipeline runs)."
        )
    extra = sum(r.extra for r in comparison.results)
    if extra:
        lines.append(
            f"{extra} row(s) only on the server: older than the pipeline keeps (retention_days)."
        )
    return "\n".join(lines)
