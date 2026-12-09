"""Database schema and migrations (Module 3.1, plan §13).

SQLite in WAL mode. Migrations are numbered SQL scripts applied in order; the applied
version is kept in ``PRAGMA user_version``, so opening a database always brings it to
the current schema and never re-applies a step.

Timestamps are stored as fixed-width UTC ISO strings (``2026-12-07T18:00:00.000000+00:00``),
so text order is time order and equal instants are equal strings. Display conversion
uses the venue time zone (``config/settings.json``).

Idempotency (plan: "no duplicate events"): every event has a natural unique key, and
inserts ignore a row that already exists. Replaying the same events never adds rows.
"""

from __future__ import annotations

import sqlite3

MIGRATIONS: tuple[str, ...] = (
    # 1: core history (plan §13).
    """
    CREATE TABLE branches (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        timezone TEXT NOT NULL
    );
    CREATE TABLE cameras (
        id TEXT PRIMARY KEY,
        branch_id TEXT NOT NULL REFERENCES branches(id),
        name TEXT NOT NULL,
        status TEXT,
        last_seen_at TEXT
    );
    CREATE TABLE config_versions (
        id INTEGER PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        content_json TEXT NOT NULL,
        UNIQUE (camera_id, hash)
    );
    CREATE TABLE restaurant_tables (
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        id TEXT NOT NULL,
        label TEXT NOT NULL,
        capacity INTEGER NOT NULL,
        group_id TEXT,
        active INTEGER NOT NULL,
        config_version_id INTEGER NOT NULL REFERENCES config_versions(id),
        PRIMARY KEY (camera_id, id)
    );
    CREATE TABLE seats (
        camera_id TEXT NOT NULL,
        id TEXT NOT NULL,
        table_id TEXT NOT NULL,
        seat_type TEXT NOT NULL,
        polygon_json TEXT NOT NULL,
        PRIMARY KEY (camera_id, id),
        FOREIGN KEY (camera_id, table_id) REFERENCES restaurant_tables(camera_id, id)
    );
    CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        started_at TEXT NOT NULL,
        ended_at TEXT,
        last_seen_at TEXT NOT NULL,
        resumed_from TEXT,
        config_version_id INTEGER REFERENCES config_versions(id)
    );
    CREATE TABLE occupancy_events (
        id INTEGER PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        table_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        since TEXT,
        from_state TEXT NOT NULL,
        to_state TEXT NOT NULL,
        reason TEXT NOT NULL,
        session_no INTEGER,
        base INTEGER NOT NULL,
        shown INTEGER NOT NULL,
        run_id TEXT REFERENCES runs(id),
        config_version_id INTEGER REFERENCES config_versions(id),
        UNIQUE (camera_id, table_id, ts, to_state, base)
    );
    CREATE INDEX occupancy_events_by_table ON occupancy_events (camera_id, table_id, ts);
    CREATE TABLE count_events (
        id INTEGER PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        table_id TEXT NOT NULL,
        ts TEXT NOT NULL,
        from_count INTEGER,
        to_count INTEGER,
        reason TEXT NOT NULL,
        session_no INTEGER,
        run_id TEXT REFERENCES runs(id),
        config_version_id INTEGER REFERENCES config_versions(id),
        UNIQUE (camera_id, table_id, ts)
    );
    CREATE INDEX count_events_by_table ON count_events (camera_id, table_id, ts);
    CREATE TABLE occupancy_sessions (
        id INTEGER PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        table_id TEXT NOT NULL,
        session_no INTEGER NOT NULL,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        cleared_at TEXT,
        status TEXT NOT NULL CHECK (status IN ('open', 'completed', 'abandoned')),
        duration_seconds REAL,
        away_seconds REAL NOT NULL,
        unobserved_seconds REAL NOT NULL,
        peak_count INTEGER NOT NULL,
        avg_count REAL,
        needed_cleaning INTEGER NOT NULL,
        cleaning_delay_seconds REAL,
        short INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (camera_id, table_id, started_at)
    );
    CREATE INDEX occupancy_sessions_by_start ON occupancy_sessions (camera_id, started_at);
    CREATE TABLE state_snapshots (
        id INTEGER PRIMARY KEY,
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        layout_hash TEXT NOT NULL,
        taken_at TEXT NOT NULL,
        state_json TEXT NOT NULL
    );
    CREATE INDEX state_snapshots_latest ON state_snapshots (camera_id, layout_hash, taken_at);
    CREATE TABLE camera_health (
        camera_id TEXT NOT NULL REFERENCES cameras(id),
        ts TEXT NOT NULL,
        status TEXT NOT NULL,
        fps REAL,
        latency_ms REAL,
        PRIMARY KEY (camera_id, ts)
    );
    CREATE TABLE hourly_metrics (
        camera_id TEXT NOT NULL,
        table_id TEXT NOT NULL,
        hour TEXT NOT NULL,
        in_use_seconds REAL NOT NULL,
        unobserved_seconds REAL NOT NULL,
        sessions_started INTEGER NOT NULL,
        guest_seconds REAL NOT NULL,
        seat_utilisation REAL,
        PRIMARY KEY (camera_id, table_id, hour)
    );
    """,
    # 2: outbox for the ASP.NET Core server (Module 3.9, plan §4.3). Triggers record every
    # row the server must receive (inserted or updated) in ``outbox_changes``, in commit
    # order; the bridge sends them in ``seq`` order and keeps its position in
    # ``outbox_state``. Existing history is queued once, so a server sees all of it.
    """
    CREATE TABLE outbox_changes (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        table_name TEXT NOT NULL,
        row_id INTEGER NOT NULL,
        changed_at TEXT NOT NULL
    );
    CREATE TABLE outbox_state (
        stream TEXT PRIMARY KEY,
        sent_seq INTEGER NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TRIGGER outbox_config_versions_insert AFTER INSERT ON config_versions
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('config_versions', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_runs_insert AFTER INSERT ON runs
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('runs', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_runs_update AFTER UPDATE ON runs
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('runs', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_occupancy_events_insert AFTER INSERT ON occupancy_events
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('occupancy_events', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_count_events_insert AFTER INSERT ON count_events
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('count_events', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_occupancy_sessions_insert AFTER INSERT ON occupancy_sessions
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('occupancy_sessions', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_occupancy_sessions_update AFTER UPDATE ON occupancy_sessions
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('occupancy_sessions', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_hourly_metrics_insert AFTER INSERT ON hourly_metrics
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('hourly_metrics', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_hourly_metrics_update AFTER UPDATE ON hourly_metrics
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('hourly_metrics', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    CREATE TRIGGER outbox_camera_health_insert AFTER INSERT ON camera_health
    BEGIN
        INSERT INTO outbox_changes (table_name, row_id, changed_at)
        VALUES ('camera_health', NEW.rowid,
                strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00');
    END;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'config_versions', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM config_versions ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'runs', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM runs ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'occupancy_events', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM occupancy_events ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'count_events', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM count_events ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'occupancy_sessions', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM occupancy_sessions ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'hourly_metrics', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM hourly_metrics ORDER BY rowid;
    INSERT INTO outbox_changes (table_name, row_id, changed_at)
        SELECT 'camera_health', rowid, strftime('%Y-%m-%dT%H:%M:%f', 'now') || '+00:00'
        FROM camera_health ORDER BY rowid;
    """,
)

SCHEMA_VERSION = len(MIGRATIONS)


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply missing migrations; returns the number applied. Refuses a newer database."""
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(f"database schema {current} is newer than this code ({SCHEMA_VERSION})")
    for number in range(current, SCHEMA_VERSION):
        # executescript commits first; each migration and its version bump are atomic
        conn.executescript(
            f"BEGIN;\n{MIGRATIONS[number]}\nPRAGMA user_version = {number + 1};\nCOMMIT;"
        )
    return SCHEMA_VERSION - current
