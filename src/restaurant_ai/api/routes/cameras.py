"""Cameras, tables and the table layout (read-only; editing comes in Module 3.8)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from restaurant_ai.api.deps import Context
from restaurant_ai.api.models import ERRORS, CameraOut, SeatOut, TableOut
from restaurant_ai.camera.config import CameraConfig

router = APIRouter(prefix="/api", tags=["configuration"], responses=ERRORS)

CameraQuery = Annotated[str | None, Query(description="Limit to one camera")]


def _camera_out(context: Context, camera: CameraConfig) -> CameraOut:
    layout = context.layouts.get(camera.camera_id)
    service = context.services.get(camera.camera_id)
    h = service.health() if service is not None else {}
    return CameraOut(
        camera_id=camera.camera_id,
        name=camera.name,
        branch_id=camera.branch_id,
        enabled=camera.enabled,
        source_type=camera.source.type,  # never the URL or credentials
        processing_fps=camera.processing_fps,
        has_layout=layout is not None,
        tables=len(layout.tables) if layout is not None else 0,
        running=service is not None,
        status=h.get("status"),
        camera_status=h.get("camera_status"),
        measured_fps=h.get("camera_fps"),
        last_error=h.get("camera_last_error"),
    )


@router.get("/cameras", response_model=list[CameraOut], summary="Cameras and connection status")
def cameras(context: Context) -> list[CameraOut]:
    return [_camera_out(context, c) for c in context.cameras.cameras]


@router.get("/cameras/{camera_id}", response_model=CameraOut, summary="One camera")
def camera(context: Context, camera_id: str) -> CameraOut:
    return _camera_out(context, context.camera(camera_id))


@router.get("/tables", response_model=list[TableOut], summary="Table configuration")
def tables(context: Context, camera_id: CameraQuery = None) -> list[TableOut]:
    """Tables of every mapped camera (or one), with capacity and seats. Capacity is
    the layout's value or, if unset, the number of seats: nothing is assumed."""
    out = []
    for cid in context.camera_ids(camera_id):
        layout = context.layouts.get(cid)
        for t in layout.tables if layout is not None else ():
            out.append(
                TableOut(
                    camera_id=cid,
                    table_id=t.id,
                    label=t.label or t.id,
                    capacity=t.effective_capacity,
                    group=t.group,
                    seats=[SeatOut(id=s.id, type=s.type.value) for s in t.seats],
                )
            )
    return out


@router.get("/config/tables", summary="The camera's table layout (as drawn in Module 2.1)")
def layout(
    context: Context, camera_id: Annotated[str, Query(description="Camera id")]
) -> dict[str, Any]:
    """The full layout: tables, seats, tabletops and zones as normalised polygons, the
    reference frame and the content hash. Read-only; the browser editor (3.8) adds
    writing."""
    layout = context.layout(camera_id)
    return {"hash": layout.content_hash(), "layout": layout.model_dump(mode="json")}
