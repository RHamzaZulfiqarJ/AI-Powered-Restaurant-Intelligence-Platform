"""Datetime serialisation helpers (ISO 8601, timezone-aware; None passes through)."""

from __future__ import annotations

from datetime import datetime


def iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def from_iso(value: object) -> datetime | None:
    return None if value is None else datetime.fromisoformat(str(value))
