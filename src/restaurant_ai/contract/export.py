"""JSON Schemas and example messages of the contract, generated from the models
(``scripts/export/export_contract.py`` writes them to ``contracts/v1/``; a test checks the
files are current)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaMode
from pydantic_core import core_schema

from restaurant_ai.api.models import CameraOccupancy, LiveMessage, TableLive, Totals
from restaurant_ai.contract.convert import message_id
from restaurant_ai.contract.v1 import (
    CONTRACT_VERSION,
    BatchResult,
    CameraHealthMessage,
    CameraInfo,
    CameraMessage,
    Command,
    CommandResult,
    EventBatch,
    EventMessage,
    Hello,
    HourlyMetricsMessage,
    LayoutVersionMessage,
    LinkDown,
    LinkUp,
    Live,
    PartySizeChangeMessage,
    Rejected,
    RunMessage,
    SessionMessage,
    StateChangeMessage,
    Welcome,
)
from restaurant_ai.table_mapping.model import CameraLayout, ReferenceFrame, Seat, SeatType, Table

SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"


class _AllSent(GenerateJsonSchema):
    """What the pipeline sends: it always sends every field (``null`` when empty), so
    every field is required, including those with a default such as ``type``."""

    def field_is_required(
        self,
        field: core_schema.ModelField | core_schema.DataclassField | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        return True


def _schema(target: Any, title: str, description: str, *, sent: bool) -> dict[str, Any]:
    """``sent``: a message the pipeline sends (every field present); otherwise one the
    pipeline receives from the server (fields with a default may be left out)."""
    adapter = TypeAdapter(target)
    mode: JsonSchemaMode = "serialization" if sent else "validation"
    generator = _AllSent if sent else GenerateJsonSchema
    body: dict[str, Any] = adapter.json_schema(mode=mode, schema_generator=generator)
    for definition in body.get("$defs", {}).values():  # the kind of message is never optional
        if "const" in definition.get("properties", {}).get("type", {}):
            required = definition.setdefault("required", [])
            if "type" not in required:
                required.insert(0, "type")
    return {"$schema": SCHEMA_URI, "title": title, "description": description, **body}


def schemas() -> dict[str, dict[str, Any]]:
    """File name → JSON Schema."""
    return {
        "event-batch.schema.json": _schema(
            EventBatch,
            "EventBatch",
            "POST /pipeline/v1/events: body sent by the pipeline",
            sent=True,
        ),
        "batch-result.schema.json": _schema(
            BatchResult,
            "BatchResult",
            "POST /pipeline/v1/events: answer of the server",
            sent=False,
        ),
        "link-up.schema.json": _schema(
            LinkUp, "LinkUp", "WebSocket /pipeline/v1/link: pipeline to server", sent=True
        ),
        "link-down.schema.json": _schema(
            LinkDown, "LinkDown", "WebSocket /pipeline/v1/link: server to pipeline", sent=False
        ),
    }


# ------------------------------------------------------------------ examples

T0 = datetime(2026, 12, 9, 13, 0, tzinfo=UTC)
CAM, RUN = "cam01", "a0133022da654f199fc71dca32466fb1"


def _layout() -> CameraLayout:
    square = [(0.40, 0.40), (0.60, 0.40), (0.60, 0.60), (0.40, 0.60)]
    seat = [(0.40, 0.60), (0.50, 0.60), (0.50, 0.70), (0.40, 0.70)]
    return CameraLayout(
        version=1,
        camera_id=CAM,
        reference=ReferenceFrame(width=1280, height=720, source="auto"),
        tables=(
            Table(
                id="A1",
                polygon=square,  # type: ignore[arg-type]
                seats=(Seat(id="A1-S1", type=SeatType.CHAIR, polygon=seat),),  # type: ignore[arg-type]
                capacity=2,
            ),
        ),
    )


def _example_messages() -> list[EventMessage]:
    layout = _layout()
    lh = layout.content_hash()
    t = T0.isoformat()
    return [
        CameraMessage(
            id=message_id("camera", CAM, t),
            camera_id=CAM,
            branch_id="b1",
            name="Main room",
            timezone="Asia/Karachi",
            source_type="rtsp",
            processing_fps=3.0,
            revision=T0,
        ),
        LayoutVersionMessage(
            id=message_id("layout_version", CAM, lh),
            camera_id=CAM,
            layout_hash=lh,
            created_at=T0,
            source="automatic",
            layout=layout,
        ),
        RunMessage(
            id=message_id("run", RUN, t),
            camera_id=CAM,
            run_id=RUN,
            started_at=T0,
            ended_at=None,
            last_seen_at=T0,
            resumed_from=None,
            layout_hash=lh,
            revision=T0,
        ),
        StateChangeMessage(
            id=message_id("state_change", CAM, "A1", t, "occupied", 1),
            camera_id=CAM,
            table_id="A1",
            at=T0 + timedelta(minutes=3),
            since=T0 + timedelta(minutes=2),
            from_state="empty",
            to_state="occupied",
            reason="guests seated",
            session_no=1,
            base=True,
            shown=True,
            run_id=RUN,
            layout_hash=lh,
        ),
        PartySizeChangeMessage(
            id=message_id("party_size_change", CAM, "A1", t),
            camera_id=CAM,
            table_id="A1",
            at=T0 + timedelta(minutes=3),
            from_count=0,
            to_count=2,
            reason="new session",
            session_no=1,
            run_id=RUN,
            layout_hash=lh,
        ),
        SessionMessage(
            id=message_id("session", CAM, "A1", t, t),
            camera_id=CAM,
            table_id="A1",
            session_no=1,
            started_at=T0 + timedelta(minutes=2),
            ended_at=T0 + timedelta(minutes=50),
            cleared_at=T0 + timedelta(minutes=55),
            status="completed",
            duration_seconds=2880.0,
            away_seconds=120.0,
            unobserved_seconds=0.0,
            peak_count=2,
            avg_count=1.9,
            needed_cleaning=True,
            cleaning_delay_seconds=300.0,
            short=False,
            revision=T0 + timedelta(minutes=55),
        ),
        HourlyMetricsMessage(
            id=message_id("hourly_metrics", CAM, "A1", t, t),
            camera_id=CAM,
            table_id="A1",
            hour=T0,
            in_use_seconds=2880.0,
            unobserved_seconds=0.0,
            sessions_started=1,
            guest_seconds=5472.0,
            seat_utilisation=0.76,
            revision=T0 + timedelta(hours=1),
        ),
        CameraHealthMessage(
            id=message_id("camera_health", CAM, t),
            camera_id=CAM,
            at=T0,
            status="connected",
            fps=3.0,
            latency_ms=109.0,
        ),
    ]


def _live_state() -> LiveMessage:
    table = TableLive(
        camera_id=CAM,
        table="A1",
        state="occupied",
        state_seconds=754.2,
        party=2,
        seated_now=2,
        capacity=2,
        items=True,
        session=1,
        session_start=T0 + timedelta(minutes=2),
    )
    totals = Totals(tables=1, in_use=1, guests=2, unknown=0)
    cam = CameraOccupancy(
        camera_id=CAM,
        status="live",
        camera_status="connected",
        layout_source="automatic",
        layout_hash=_layout().content_hash(),
        timestamp=T0 + timedelta(minutes=15),
        people={"raw": 2, "smoothed": 2},
        capacity={
            "count": 2,
            "capacity": 2,
            "available": 0,
            "over_by": 0,
            "percent": 100.0,
            "status": "full",
        },
        totals=totals,
        tables=[table],
    )
    return LiveMessage(
        type="update",
        seq=7,
        changed=[CAM],
        time=T0 + timedelta(minutes=15),
        totals=totals,
        cameras=[cam],
    )


def examples() -> dict[str, Any]:
    """File name → example message (each validates against its schema)."""
    messages = _example_messages()
    batch = EventBatch(
        pipeline_id="restaurant-01",
        batch_id="9a4f5c0e-3a59-4d43-9a1c-0c1d0e5b7e11",
        sent_at=T0 + timedelta(hours=1),
        messages=messages,
    )
    result = BatchResult(
        stored=7,
        duplicates=0,
        rejected=[
            Rejected(id=messages[-1].id, code="unknown_camera", message="cam01 is not registered")
        ],
    )
    hello = Hello(
        pipeline_id="restaurant-01",
        software_version="0.3.6",
        started_at=T0,
        cameras=[CameraInfo(camera_id=CAM, name="Main room", branch_id="b1")],
    )
    command = Command(
        command_id="c-0001",
        name="reset_auto_layout",
        camera_id=CAM,
        issued_at=T0,
        expires_at=T0 + timedelta(minutes=1),
    )
    done = CommandResult(command_id="c-0001", status="done", result={"layout_hash": None})
    refused = CommandResult(
        command_id="c-0002",
        status="refused",
        code="invalid_layout",
        message="table A1: polygon has fewer than 3 points",
    )
    return {
        "event-batch.json": batch,
        "batch-result.json": result,
        "link-hello.json": hello,
        "link-welcome.json": Welcome(contract=CONTRACT_VERSION, server_time=T0),
        "link-live.json": Live(state=_live_state()),
        "link-command.json": command,
        "link-command-result-done.json": done,
        "link-command-result-refused.json": refused,
    }


EXAMPLE_SCHEMA = {
    "event-batch.json": "event-batch.schema.json",
    "batch-result.json": "batch-result.schema.json",
    "link-hello.json": "link-up.schema.json",
    "link-live.json": "link-up.schema.json",
    "link-command-result-done.json": "link-up.schema.json",
    "link-command-result-refused.json": "link-up.schema.json",
    "link-welcome.json": "link-down.schema.json",
    "link-command.json": "link-down.schema.json",
}


def render(value: Any) -> str:
    data = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def files() -> dict[str, str]:
    """Relative path → file content, for everything under ``contracts/v1/``."""
    out = {name: render(s) for name, s in schemas().items()}
    out |= {f"examples/{name}": render(m) for name, m in examples().items()}
    return out


def write(directory: Path) -> list[Path]:
    written = []
    for name, text in files().items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written
