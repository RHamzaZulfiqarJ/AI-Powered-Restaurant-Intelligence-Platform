"""Recordings of a pipeline's contract messages (Module 3.8).

A recording is what one pipeline run would send to the ASP.NET Core server, with the
time of each message: the event messages (from the run's history database, via
``convert``) and the live state of each camera whenever a shown value changed. The
simulator plays it back against a server; no camera, model or GPU is needed.

File format (JSON Lines): the first line is a ``RecordingHeader``; every further line
is an ``Entry`` with ``t`` (seconds from the start) and either ``event`` (an event
message) or ``live`` (one camera's live state). Recordings hold no pictures.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.api.models import CameraOccupancy
from restaurant_ai.api.push import shown
from restaurant_ai.api.routes.occupancy import live_occupancy
from restaurant_ai.camera.config import CameraConfig
from restaurant_ai.contract import convert
from restaurant_ai.contract.v1 import CONTRACT_VERSION, CameraInfo, EventMessage
from restaurant_ai.pipeline.engine import FrameOutput
from restaurant_ai.pipeline.service import LiveState
from restaurant_ai.table_mapping.model import CameraLayout

FORMAT = "restaurant-ai-recording"


class RecordingHeader(BaseModel):
    model_config = ConfigDict(frozen=True)

    format: Literal["restaurant-ai-recording"] = "restaurant-ai-recording"
    version: int = 1
    name: str
    contract: str = CONTRACT_VERSION
    source: str = Field(description="What was replayed, e.g. the stock clip and its settings")
    start: datetime = Field(description="Pipeline time at t = 0")
    duration_s: float
    cameras: list[CameraInfo]
    notes: str = ""


class Entry(BaseModel):
    model_config = ConfigDict(frozen=True)

    t: float = Field(ge=0, description="Seconds from the start of the recording")
    event: EventMessage | None = None
    live: CameraOccupancy | None = None

    @model_validator(mode="after")
    def _one(self) -> Entry:
        if (self.event is None) == (self.live is None):
            raise ValueError("an entry holds exactly one of 'event' and 'live'")
        return self


class Recording(BaseModel):
    model_config = ConfigDict(frozen=True)

    header: RecordingHeader
    entries: list[Entry]

    @property
    def events(self) -> list[Entry]:
        return [e for e in self.entries if e.event is not None]

    @property
    def lives(self) -> list[Entry]:
        return [e for e in self.entries if e.live is not None]

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [self.header.model_dump_json()]
        lines += [
            e.model_dump_json(exclude={"live" if e.event is not None else "event"})
            for e in self.entries
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    @classmethod
    def load(cls, path: Path) -> Recording:
        lines = [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
        if not lines:
            raise ValueError(f"{path} is empty")
        header = RecordingHeader.model_validate_json(lines[0])
        return cls(header=header, entries=[Entry.model_validate_json(x) for x in lines[1:]])


# ------------------------------------------------------------------ building one

_FIRST = {"camera": 0, "layout_version": 1, "run": 2}  # referenced by later messages


def _rows(db: Path) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    tables = (
        "config_versions",
        "runs",
        "occupancy_events",
        "count_events",
        "occupancy_sessions",
        "hourly_metrics",
        "camera_health",
    )
    query = "SELECT * FROM {} ORDER BY rowid"  # table names: the fixed strings above
    try:
        return {t: [dict(r) for r in conn.execute(query.format(t))] for t in tables}
    finally:
        conn.close()


def live_states(
    outputs: Iterable[tuple[FrameOutput, CameraLayout | None]],
    camera_id: str,
    start: datetime,
) -> list[Entry]:
    """The live state at every frame where a shown value changed."""
    entries: list[Entry] = []
    last: str | None = None
    hashes: dict[int, str] = {}
    for out, layout in outputs:
        live = LiveState(
            camera_id,
            out.frame.timestamp,
            out.frame.sequence,
            out.raw_count,
            out.smoothed_count,
            out.readout.as_dict(),
            out.tables,
        )
        layout_hash = None
        if layout is not None:
            layout_hash = hashes.setdefault(id(layout), layout.content_hash())
        cam = live_occupancy(live, layout, layout_hash, "connected")
        key = shown(cam)
        if key != last:
            t = max(0.0, (out.frame.timestamp - start).total_seconds())
            entries.append(Entry(t=t, live=cam))
            last = key
    return entries


def event_entries(
    db: Path,
    camera: CameraConfig,
    timezone: str,
    start: datetime,
    end: datetime,
    *,
    health_every_s: float = 10.0,
) -> list[Entry]:
    """Every event of the run's history database, at the time it would be sent.
    Camera health is generated (connected, every ``health_every_s``): a replay has no
    camera to report on."""
    rows = _rows(db)
    hashes = {r["id"]: r["hash"] for r in rows["config_versions"]}

    def at(value: str | datetime) -> float:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else value
        return min(max(0.0, (moment - start).total_seconds()), (end - start).total_seconds())

    timed: list[tuple[float, EventMessage]] = [
        (0.0, convert.camera_message(camera, timezone, start))
    ]
    timed += [
        (at(r["created_at"]), convert.layout_version_message(r)) for r in rows["config_versions"]
    ]
    for r in rows["runs"]:
        opening = r | {"ended_at": None, "last_seen_at": r["started_at"]}
        timed.append((at(r["started_at"]), convert.run_message(opening, hashes)))
        if r["ended_at"] is not None:
            timed.append((at(r["ended_at"]), convert.run_message(r, hashes)))
    timed += [
        (at(r["ts"]), convert.state_change_message(r, hashes)) for r in rows["occupancy_events"]
    ]
    timed += [
        (at(r["ts"]), convert.party_size_change_message(r, hashes)) for r in rows["count_events"]
    ]
    timed += [(at(r["updated_at"]), convert.session_message(r)) for r in rows["occupancy_sessions"]]
    timed += [(at(end), convert.hourly_metrics_message(r, end)) for r in rows["hourly_metrics"]]
    seconds = 0.0
    while seconds <= (end - start).total_seconds():
        moment = (start + timedelta(seconds=seconds)).isoformat()
        row = {
            "camera_id": camera.camera_id,
            "ts": moment,
            "status": "connected",
            "fps": camera.processing_fps,
            "latency_ms": None,
        }
        timed.append((seconds, convert.camera_health_message(row)))
        seconds += health_every_s
    timed.sort(key=lambda x: (x[0], _FIRST.get(x[1].type, 3)))
    return [Entry(t=t, event=m) for t, m in timed]


def build_recording(
    name: str,
    source: str,
    camera: CameraConfig,
    timezone: str,
    outputs: Sequence[tuple[FrameOutput, CameraLayout | None]],
    db: Path,
    *,
    notes: str = "",
) -> Recording:
    """A recording of one camera's run: ``outputs`` are the engine's frames (with the
    layout in use at each), ``db`` the history database the engine wrote."""
    if not outputs:
        raise ValueError("no frames")
    start = outputs[0][0].frame.timestamp
    end = outputs[-1][0].frame.timestamp
    entries = live_states(outputs, camera.camera_id, start)
    entries += event_entries(db, camera, timezone, start, end)
    entries.sort(key=lambda e: (e.t, 0 if e.event is not None else 1))
    info = CameraInfo(camera_id=camera.camera_id, name=camera.name, branch_id=camera.branch_id)
    header = RecordingHeader(
        name=name,
        source=source,
        start=start,
        duration_s=(end - start).total_seconds(),
        cameras=[info],
        notes=notes,
    )
    return Recording(header=header, entries=entries)


def summary(recording: Recording) -> dict[str, Any]:
    kinds: dict[str, int] = {}
    for e in recording.events:
        assert e.event is not None
        kinds[e.event.type] = kinds.get(e.event.type, 0) + 1
    return {
        "name": recording.header.name,
        "duration_s": round(recording.header.duration_s, 1),
        "events": kinds,
        "live_states": len(recording.lives),
    }


def dumps(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)
