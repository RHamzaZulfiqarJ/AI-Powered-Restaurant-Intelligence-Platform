"""Persistent history: SQLite store behind a repository (Module 3.1)."""

from restaurant_ai.database.connection import connect
from restaurant_ai.database.consistency import ConsistencyReport, Finding, check_consistency
from restaurant_ai.database.history import (
    HourMetrics,
    hourly_metrics,
    refresh_hourly_metrics,
    run_markers,
    table_timeline,
)
from restaurant_ai.database.repository import Repository
from restaurant_ai.database.schema import SCHEMA_VERSION, migrate
from restaurant_ai.database.writer import DatabaseWriter

__all__ = [
    "SCHEMA_VERSION",
    "ConsistencyReport",
    "DatabaseWriter",
    "Finding",
    "HourMetrics",
    "Repository",
    "check_consistency",
    "connect",
    "hourly_metrics",
    "migrate",
    "refresh_hourly_metrics",
    "run_markers",
    "table_timeline",
]
