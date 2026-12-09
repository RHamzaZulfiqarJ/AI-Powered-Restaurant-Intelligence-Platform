"""Opening the database (Module 3.1)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from restaurant_ai.database.schema import migrate

MEMORY = ":memory:"


def connect(path: Path | str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open (and create or migrate) the database.

    WAL journal: readers (the API) never block the writer, and a crash loses at most
    the transaction in progress. ``synchronous=NORMAL`` is durable across process
    crashes in WAL mode (a power cut can lose the last commits, not corrupt the file).
    """
    if str(path) != MEMORY:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(path), timeout=10.0, isolation_level=None, check_same_thread=check_same_thread
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if str(path) != MEMORY:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    migrate(conn)
    return conn


def connect_readonly(path: Path | str) -> sqlite3.Connection:
    """Open an existing database for reading only (the API, Module 3.3).

    Never creates, migrates or writes: a reader cannot damage the history or block
    the pipeline's writer (WAL). Raises ``FileNotFoundError`` if the file is missing.
    """
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"database not found: {file}")
    # check_same_thread off: a web request may open the connection in one worker thread
    # and query it in another; it is still used by one request at a time.
    conn = sqlite3.connect(
        f"{file.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA query_only = ON")
    return conn


def ts(moment: datetime) -> str:
    """Fixed-width UTC text: text order is time order. Naive datetimes are refused."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"naive datetime {moment!r}: all stored times must be timezone-aware")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def ts_text(value: str) -> str:
    """Normalise an ISO timestamp string from an event dict."""
    return ts(datetime.fromisoformat(value))


def ts_or_none(value: str | None) -> str | None:
    return None if value is None else ts_text(value)


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value)


def parse_or_none(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)
