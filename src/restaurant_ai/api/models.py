"""Response models: they define the OpenAPI document (``/docs``, ``docs/openapi.json``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str = Field(examples=["table_not_found"])
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


ERRORS: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request (e.g. ambiguous table id)"},
    404: {"model": ErrorResponse, "description": "Camera, table or layout not found"},
    422: {"model": ErrorResponse, "description": "Invalid parameters"},
    503: {"model": ErrorResponse, "description": "History database not available yet"},
}


# ------------------------------------------------------------------ system


class CameraHealthSummary(BaseModel):
    camera: str
    running: bool
    status: str = Field(
        description="running / degraded / stopping / stopped / failed / not_running"
    )
    camera_status: str | None = None
    processing_fps: float | None = None
    target_fps: float | None = None
    checks: list[dict[str, str]] = []


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded", "down"]
    time: datetime
    api_uptime_s: float
    pipeline: bool = Field(description="Whether camera services run in this process")
    database: bool = Field(description="Whether the history database exists")
    cameras: list[CameraHealthSummary]


class ChecksResponse(BaseModel):
    ok: bool
    cameras: dict[str, dict[str, Any]] = Field(
        description="Per running camera: live checks and the latest periodic history check"
    )
    history: dict[str, Any] | None = Field(
        default=None, description="Consistency check run now (only with ?verify=true)"
    )


# ------------------------------------------------------------------ cameras / tables


class CameraOut(BaseModel):
    camera_id: str
    name: str
    branch_id: str
    enabled: bool
    source_type: Literal["file", "rtsp", "webcam"]
    processing_fps: float
    has_layout: bool
    layout_source: Literal["hand-drawn", "automatic"] | None = Field(
        default=None, description="Where the table layout comes from (None: no tables yet)"
    )
    tables: int
    running: bool
    status: str | None = None
    camera_status: str | None = None
    measured_fps: float | None = None
    last_error: str | None = None


class SeatOut(BaseModel):
    id: str
    type: str


class TableOut(BaseModel):
    camera_id: str
    table_id: str
    label: str
    capacity: int
    group: str | None
    seats: list[SeatOut]


# ------------------------------------------------------------------ occupancy


class TableLive(BaseModel):
    camera_id: str
    table: str
    state: str = Field(description="empty / occupied / away / needs_cleaning / unknown ...")
    state_seconds: float = Field(description="How long the displayed state has lasted")
    party: int | None = Field(description="Locked party size while in use")
    seated_now: int = Field(description="Seated people seen in the latest frame")
    capacity: int
    items: bool | None
    session: int | None
    session_start: datetime | None


class Totals(BaseModel):
    tables: int
    in_use: int
    guests: int
    unknown: int


class CameraOccupancy(BaseModel):
    camera_id: str
    status: Literal["live", "starting", "not_running"]
    camera_status: str | None = None
    layout_source: Literal["hand-drawn", "automatic"] | None = Field(
        default=None, description="Where the tables come from (None: no tables yet)"
    )
    layout_hash: str | None = Field(
        default=None,
        description="Content hash of the layout in use; it changes when an automatic "
        "layout changes (then fetch /api/config/tables again)",
    )
    timestamp: datetime | None = Field(default=None, description="Capture time of the frame")
    people: dict[str, int] | None = None
    capacity: dict[str, Any] | None = None
    totals: Totals | None = None
    tables: list[TableLive] = []


class OccupancyResponse(BaseModel):
    time: datetime
    totals: Totals = Field(description="Over the cameras that are live")
    cameras: list[CameraOccupancy]


class LiveMessage(OccupancyResponse):
    """One message of ``/ws/live`` (Module 3.6): always the complete live state, with
    the same fields as ``GET /api/occupancy/current``."""

    type: Literal["snapshot", "update", "heartbeat"] = Field(
        description="snapshot: the first message; update: a shown value changed; "
        "heartbeat: nothing changed for heartbeat_s"
    )
    seq: int = Field(description="Message number on this connection, from 1")
    changed: list[str] = Field(
        default=[], description="Cameras whose shown values changed (updates only)"
    )


# ------------------------------------------------------------------ history


class Page(BaseModel):
    count: int
    limit: int
    truncated: bool = Field(
        description="More rows exist: repeat with 'from' set after the last row's time"
    )


class SessionOut(BaseModel):
    camera_id: str
    table_id: str
    session_no: int
    status: Literal["open", "completed", "abandoned"]
    started_at: datetime
    ended_at: datetime | None
    cleared_at: datetime | None
    duration_seconds: float | None
    away_seconds: float
    unobserved_seconds: float
    peak_count: int
    avg_count: float | None
    needed_cleaning: bool
    cleaning_delay_seconds: float | None
    short: bool
    updated_at: datetime


class SessionPage(Page):
    items: list[SessionOut]


class EventOut(BaseModel):
    camera_id: str
    table_id: str
    ts: datetime
    from_state: str
    to_state: str
    reason: str
    session_no: int | None
    since: datetime | None
    base: bool = Field(description="A change of the dining cycle (False: Unknown overlay)")
    shown: bool = Field(description="The displayed state changed")


class EventPage(Page):
    items: list[EventOut]


class CountOut(BaseModel):
    camera_id: str
    table_id: str
    ts: datetime
    from_count: int | None
    to_count: int | None
    reason: str
    session_no: int | None


class CountPage(Page):
    items: list[CountOut]


class HourMetricOut(BaseModel):
    camera_id: str
    table_id: str
    hour: datetime = Field(description="UTC hour start")
    in_use_seconds: float
    unobserved_seconds: float
    sessions_started: int
    guest_seconds: float
    seat_utilisation: float | None


class MetricPage(Page):
    items: list[HourMetricOut]
