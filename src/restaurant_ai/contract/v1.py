"""Pipeline contract, version 1 (Module 3.7): what the Python pipeline and the
ASP.NET Core server exchange. ``docs/pipeline_contract.md`` explains it;
``contracts/v1/*.schema.json`` are generated from these models
(``scripts/export/export_contract.py``), so the documents cannot drift from the code.

Two connections, both opened by the pipeline (D-15):

* **Events** — ``POST {server}/pipeline/v1/events`` with an ``EventBatch``; the
  server answers with a ``BatchResult``. Delivery is at least once: a batch may arrive
  again, so the server must recognise messages it already has (rules below).
* **Link** — a WebSocket at ``{server}/pipeline/v1/link``. Up (pipeline → server):
  ``hello``, ``live``, ``command_result``. Down (server → pipeline): ``welcome``,
  ``command``.

**Idempotency.** Every message has an ``id`` that is the same each time the same
content is sent (a UUID derived from the record's natural key, ``ids.py``).

* *Append-only* messages (``state_change``, ``party_size_change``, ``camera_health``,
  ``layout_version``): store once per ``id``; a known ``id`` is a duplicate.
* *Upsert* messages (``camera``, ``run``, ``session``, ``hourly_metrics``): the
  record is identified by its key fields and replaced when ``revision`` is newer than
  the stored one; an equal or older revision is a duplicate.

Times are UTC, ISO 8601 with an offset. Unknown fields must be ignored (minor
versions add optional fields).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.api.models import LiveMessage
from restaurant_ai.table_mapping.model import CameraLayout

CONTRACT_VERSION = "1.1"  # 1.1: camera_sources, set_camera_address
MAJOR = 1

TableStateName = Literal[
    "empty", "occupied", "away", "needs_cleaning", "unknown", "needs_verification"
]
CameraStatus = Literal["starting", "connected", "reconnecting", "ended", "failed", "stopped"]


class _Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    # first in every message: System.Text.Json (.NET 8) reads the kind of a polymorphic
    # message only from its first property; each message type narrows it to a constant
    type: str
    id: str = Field(description="Stable message id: the same on every resend of this content")
    camera_id: str


# ------------------------------------------------------------------ events (HTTP)


class CameraMessage(_Message):
    """Upsert by ``camera_id``. Sent when the pipeline starts a camera."""

    type: Literal["camera"] = "camera"
    branch_id: str
    name: str
    timezone: str = Field(description="IANA time zone of the venue, e.g. Asia/Karachi")
    source_type: Literal["file", "rtsp", "webcam"] = Field(
        description="Kind of video source; never the address or credentials"
    )
    processing_fps: float
    revision: datetime


class RunMessage(_Message):
    """Upsert by ``run_id``: one continuous period of processing a camera."""

    type: Literal["run"] = "run"
    run_id: str
    started_at: datetime
    ended_at: datetime | None = Field(description="None while the run is going on")
    last_seen_at: datetime
    resumed_from: datetime | None = Field(
        description="Time of the saved state the run continued from (after a restart)"
    )
    layout_hash: str | None
    revision: datetime = Field(description="Equals last_seen_at (or ended_at)")


class LayoutVersionMessage(_Message):
    """Append-only, one per (camera, layout_hash): a table layout that came into use.
    Sent before any message that refers to its ``layout_hash``."""

    type: Literal["layout_version"] = "layout_version"
    layout_hash: str = Field(description="SHA-256 of the layout's content")
    created_at: datetime
    source: Literal["automatic", "hand-drawn"]
    layout: CameraLayout = Field(
        description="Tables, seats, tabletops and zones as polygons in image fractions"
    )


class StateChangeMessage(_Message):
    """Append-only: a table's state changed."""

    type: Literal["state_change"] = "state_change"
    table_id: str
    at: datetime
    since: datetime | None = Field(
        description="When the condition behind the change began (decisions are delayed)"
    )
    from_state: TableStateName
    to_state: TableStateName
    reason: str
    session_no: int | None
    base: bool = Field(description="A change of the dining cycle (False: Unknown overlay)")
    shown: bool = Field(description="The displayed state changed")
    run_id: str | None
    layout_hash: str | None


class PartySizeChangeMessage(_Message):
    """Append-only: the locked party size of a table changed."""

    type: Literal["party_size_change"] = "party_size_change"
    table_id: str
    at: datetime
    from_count: int | None
    to_count: int | None
    reason: str
    session_no: int | None
    run_id: str | None
    layout_hash: str | None


class SessionMessage(_Message):
    """Upsert by (camera_id, table_id, started_at): a dining session. Sent while open
    (refreshed) and when it ends."""

    type: Literal["session"] = "session"
    table_id: str
    session_no: int
    started_at: datetime
    ended_at: datetime | None
    cleared_at: datetime | None
    status: Literal["open", "completed", "abandoned"]
    duration_seconds: float | None
    away_seconds: float
    unobserved_seconds: float
    peak_count: int
    avg_count: float | None
    needed_cleaning: bool
    cleaning_delay_seconds: float | None
    short: bool = Field(description="Shorter than the minimum meal (likely not a real meal)")
    revision: datetime = Field(description="When the pipeline last updated the session")


class HourlyMetricsMessage(_Message):
    """Upsert by (camera_id, table_id, hour): figures for one table and UTC hour,
    refreshed while the hour is current."""

    type: Literal["hourly_metrics"] = "hourly_metrics"
    table_id: str
    hour: datetime = Field(description="Start of the UTC hour")
    in_use_seconds: float
    unobserved_seconds: float
    sessions_started: int
    guest_seconds: float
    seat_utilisation: float | None
    revision: datetime = Field(description="When the figures were computed")


class CameraHealthMessage(_Message):
    """Append-only: the camera's status, about every 10 s."""

    type: Literal["camera_health"] = "camera_health"
    at: datetime
    status: CameraStatus
    fps: float | None
    latency_ms: float | None


EventMessage = Annotated[
    CameraMessage
    | RunMessage
    | LayoutVersionMessage
    | StateChangeMessage
    | PartySizeChangeMessage
    | SessionMessage
    | HourlyMetricsMessage
    | CameraHealthMessage,
    Field(discriminator="type"),
]

APPEND_ONLY = ("layout_version", "state_change", "party_size_change", "camera_health")
UPSERT = ("camera", "run", "session", "hourly_metrics")


class EventBatch(BaseModel):
    """``POST /pipeline/v1/events``. Messages of one camera are in the order they
    happened; a batch that failed is sent again unchanged (same ``batch_id``)."""

    model_config = ConfigDict(frozen=True)

    contract: str = Field(default=CONTRACT_VERSION, examples=[CONTRACT_VERSION])
    pipeline_id: str
    batch_id: str
    sent_at: datetime
    messages: list[EventMessage] = Field(min_length=1, max_length=500)


class Rejected(BaseModel):
    id: str
    code: str = Field(examples=["unknown_type", "invalid", "unknown_camera"])
    message: str


class BatchResult(BaseModel):
    """Answer to a batch (HTTP 200). Every message not listed in ``rejected`` counts as
    stored (new or duplicate). Rejected messages are not sent again."""

    stored: int = Field(description="New messages stored")
    duplicates: int = Field(description="Messages the server already had")
    rejected: list[Rejected] = []


# ------------------------------------------------------------------ link (WebSocket)


class CameraInfo(BaseModel):
    camera_id: str
    name: str
    branch_id: str


class Hello(BaseModel):
    """First message from the pipeline after connecting."""

    type: Literal["hello"] = "hello"
    contract: str = CONTRACT_VERSION
    pipeline_id: str
    software_version: str
    started_at: datetime
    cameras: list[CameraInfo]


class Live(BaseModel):
    """The live state: sent on connecting, on every shown change and as a heartbeat
    every 5 s (exactly the ``/ws/live`` message of Module 3.6 in ``state``). No live
    message for 15 s means the link is lost."""

    type: Literal["live"] = "live"
    state: LiveMessage


CommandName = Literal[
    "status",
    "set_layout_override",
    "clear_layout_override",
    "reset_auto_layout",
    "reference_picture",
    "start_camera",
    "stop_camera",
    "camera_sources",
    "set_camera_address",
]


class Command(BaseModel):
    """Server → pipeline. Carried out at most once per ``command_id``; ``args`` per
    command are described in the contract document (implemented in Module 3.10)."""

    type: Literal["command"] = "command"
    command_id: str
    name: CommandName
    camera_id: str | None = None
    args: dict[str, Any] = {}
    issued_at: datetime
    expires_at: datetime | None = Field(
        default=None, description="Not carried out after this time (refused as expired)"
    )


class CommandResult(BaseModel):
    """Pipeline → server: one per command."""

    type: Literal["command_result"] = "command_result"
    command_id: str
    status: Literal["done", "refused", "failed"]
    code: str | None = Field(
        default=None, examples=["invalid_layout", "unknown_camera", "expired", "duplicate"]
    )
    message: str | None = None
    result: dict[str, Any] | None = None


class Welcome(BaseModel):
    """Server → pipeline, the answer to ``hello``. ``contract`` is the newest version
    the server understands; the pipeline sends nothing newer."""

    type: Literal["welcome"] = "welcome"
    contract: str
    server_time: datetime


LinkUp = Annotated[Hello | Live | CommandResult, Field(discriminator="type")]
LinkDown = Annotated[Welcome | Command, Field(discriminator="type")]

# WebSocket close codes used on the link (besides 1000 / 1001 / 1011)
CLOSE_UNAUTHORIZED = 4401
CLOSE_UNSUPPORTED_CONTRACT = 4409
CLOSE_REPLACED = 4410  # another connection with the same pipeline_id took over
