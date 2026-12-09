"""History rows → contract messages (Module 3.7; used by the bridge of Module 3.9).

The rows are those of the local history database (``database/schema.py``) as
dictionaries. ``hashes`` maps the database's local layout version numbers
(``config_version_id``) to layout hashes: the server never sees local numbers, only
hashes, which are the same everywhere.

Message ids are UUIDs derived from each record's natural key (the database's unique
keys) and, for upserts, its revision, so the same content always has the same id,
across resends and restarts.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from restaurant_ai.camera.config import CameraConfig
from restaurant_ai.contract.v1 import (
    CameraHealthMessage,
    CameraMessage,
    HourlyMetricsMessage,
    LayoutVersionMessage,
    PartySizeChangeMessage,
    RunMessage,
    SessionMessage,
    StateChangeMessage,
)
from restaurant_ai.layout_discovery import AUTO_SOURCE
from restaurant_ai.table_mapping.model import CameraLayout

NAMESPACE = uuid.UUID("5d0b8a52-6c1e-4f0a-9a3e-2f7c1e0b7a41")  # fixed for contract v1

Row = Mapping[str, Any]


def message_id(kind: str, *key: object) -> str:
    """Stable id of a message: the same ``kind`` and key always give the same id."""
    text = "|".join(["v1", kind, *("" if k is None else str(k) for k in key)])
    return str(uuid.uuid5(NAMESPACE, text))


def _hash(hashes: Mapping[int, str], version_id: int | None) -> str | None:
    return None if version_id is None else hashes.get(version_id)


def _source_type(camera: CameraConfig) -> str:
    kind: str = camera.source.type
    return kind


def camera_message(camera: CameraConfig, timezone: str, revision: datetime) -> CameraMessage:
    return CameraMessage(
        id=message_id("camera", camera.camera_id, revision.isoformat()),
        camera_id=camera.camera_id,
        branch_id=camera.branch_id,
        name=camera.name,
        timezone=timezone,
        source_type=_source_type(camera),  # type: ignore[arg-type]
        processing_fps=camera.processing_fps,
        revision=revision,
    )


def run_message(row: Row, hashes: Mapping[int, str]) -> RunMessage:
    revision = row["ended_at"] or row["last_seen_at"]
    return RunMessage(
        id=message_id("run", row["id"], revision),
        camera_id=row["camera_id"],
        run_id=row["id"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        last_seen_at=row["last_seen_at"],
        resumed_from=row["resumed_from"],
        layout_hash=_hash(hashes, row["config_version_id"]),
        revision=revision,
    )


def layout_version_message(row: Row) -> LayoutVersionMessage:
    layout = CameraLayout.model_validate(json.loads(row["content_json"]))
    automatic = layout.reference.source == AUTO_SOURCE
    source: Literal["automatic", "hand-drawn"] = "automatic" if automatic else "hand-drawn"
    return LayoutVersionMessage(
        id=message_id("layout_version", row["camera_id"], row["hash"]),
        camera_id=row["camera_id"],
        layout_hash=row["hash"],
        created_at=row["created_at"],
        source=source,
        layout=layout,
    )


def state_change_message(row: Row, hashes: Mapping[int, str]) -> StateChangeMessage:
    base = bool(row["base"])
    return StateChangeMessage(
        id=message_id(
            "state_change", row["camera_id"], row["table_id"], row["ts"], row["to_state"], int(base)
        ),
        camera_id=row["camera_id"],
        table_id=row["table_id"],
        at=row["ts"],
        since=row["since"],
        from_state=row["from_state"],
        to_state=row["to_state"],
        reason=row["reason"],
        session_no=row["session_no"],
        base=base,
        shown=bool(row["shown"]),
        run_id=row["run_id"],
        layout_hash=_hash(hashes, row["config_version_id"]),
    )


def party_size_change_message(row: Row, hashes: Mapping[int, str]) -> PartySizeChangeMessage:
    return PartySizeChangeMessage(
        id=message_id("party_size_change", row["camera_id"], row["table_id"], row["ts"]),
        camera_id=row["camera_id"],
        table_id=row["table_id"],
        at=row["ts"],
        from_count=row["from_count"],
        to_count=row["to_count"],
        reason=row["reason"],
        session_no=row["session_no"],
        run_id=row["run_id"],
        layout_hash=_hash(hashes, row["config_version_id"]),
    )


def session_message(row: Row) -> SessionMessage:
    return SessionMessage(
        id=message_id(
            "session", row["camera_id"], row["table_id"], row["started_at"], row["updated_at"]
        ),
        camera_id=row["camera_id"],
        table_id=row["table_id"],
        session_no=row["session_no"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        cleared_at=row["cleared_at"],
        status=row["status"],
        duration_seconds=row["duration_seconds"],
        away_seconds=row["away_seconds"],
        unobserved_seconds=row["unobserved_seconds"],
        peak_count=row["peak_count"],
        avg_count=row["avg_count"],
        needed_cleaning=bool(row["needed_cleaning"]),
        cleaning_delay_seconds=row["cleaning_delay_seconds"],
        short=bool(row["short"]),
        revision=row["updated_at"],
    )


def hourly_metrics_message(row: Row, revision: datetime) -> HourlyMetricsMessage:
    """``revision``: when the figures were computed (the service refreshes them)."""
    return HourlyMetricsMessage(
        id=message_id(
            "hourly_metrics", row["camera_id"], row["table_id"], row["hour"], revision.isoformat()
        ),
        camera_id=row["camera_id"],
        table_id=row["table_id"],
        hour=row["hour"],
        in_use_seconds=row["in_use_seconds"],
        unobserved_seconds=row["unobserved_seconds"],
        sessions_started=row["sessions_started"],
        guest_seconds=row["guest_seconds"],
        seat_utilisation=row["seat_utilisation"],
        revision=revision,
    )


def camera_health_message(row: Row) -> CameraHealthMessage:
    return CameraHealthMessage(
        id=message_id("camera_health", row["camera_id"], row["ts"]),
        camera_id=row["camera_id"],
        at=row["ts"],
        status=row["status"],
        fps=row["fps"],
        latency_ms=row["latency_ms"],
    )
