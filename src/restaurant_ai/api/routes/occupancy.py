"""Live occupancy from the running services (no database access).

``occupancy_now`` is shared by ``GET /api/occupancy/current`` and the WebSocket push
(``/ws/live``, Module 3.6), so the two can never disagree.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query

from restaurant_ai.api.context import ApiContext
from restaurant_ai.api.deps import Context
from restaurant_ai.api.errors import ApiError
from restaurant_ai.api.models import (
    ERRORS,
    CameraOccupancy,
    OccupancyResponse,
    TableLive,
    Totals,
)
from restaurant_ai.api.routes.cameras import layout_source
from restaurant_ai.pipeline.service import LiveState
from restaurant_ai.table_mapping.model import CameraLayout

router = APIRouter(prefix="/api/occupancy", tags=["occupancy"], responses=ERRORS)


def live_occupancy(
    live: LiveState,
    layout: CameraLayout | None,
    layout_hash: str | None,
    camera_status: str | None,
) -> CameraOccupancy:
    """One live camera's state (also used to build recordings for the contract kit)."""
    d = live.as_dict()
    return CameraOccupancy(
        camera_id=live.camera_id,
        status="live",
        camera_status=camera_status,
        layout_source=None if layout is None else layout_source(layout),
        layout_hash=layout_hash,
        timestamp=live.timestamp,
        people=d["people"],
        capacity=d["capacity"],
        totals=Totals(**d["totals"]),
        tables=[TableLive(camera_id=live.camera_id, **t) for t in d["tables"]],
    )


def camera_occupancy(context: ApiContext, camera_id: str) -> CameraOccupancy:
    service = context.services.get(camera_id)
    if service is None:
        return CameraOccupancy(camera_id=camera_id, status="not_running")
    camera_status = service.health().get("camera_status")
    live = service.live_state()
    if live is None:
        return CameraOccupancy(camera_id=camera_id, status="starting", camera_status=camera_status)
    # the layout of this snapshot, so that hash and tables always belong together
    layout = live.layout if live.layout is not None else context.current_layout(camera_id)
    return live_occupancy(live, layout, context.layout_hash(camera_id, layout), camera_status)


def occupancy_now(context: ApiContext, camera_id: str | None = None) -> OccupancyResponse:
    """Every requested camera now, with totals over the live ones (raises 404 for an
    unknown camera)."""
    cams = [camera_occupancy(context, cid) for cid in context.camera_ids(camera_id)]
    live = [c.totals for c in cams if c.totals is not None]
    totals = Totals(
        tables=sum(t.tables for t in live),
        in_use=sum(t.in_use for t in live),
        guests=sum(t.guests for t in live),
        unknown=sum(t.unknown for t in live),
    )
    return OccupancyResponse(time=datetime.now(UTC), totals=totals, cameras=cams)


@router.get(
    "/current",
    response_model=OccupancyResponse,
    summary="Live state of all tables, totals and capacity",
)
def current(
    context: Context,
    camera_id: Annotated[str | None, Query(description="Limit to one camera")] = None,
) -> OccupancyResponse:
    """What each camera shows now (updated after every processed frame, ~3 per
    second). A camera that is configured but not running is ``not_running``; one that
    has not processed a frame yet is ``starting``. Totals add up the live cameras.
    ``/ws/live`` pushes the same content when it changes."""
    return occupancy_now(context, camera_id)


@router.get(
    "/tables/{table_id}",
    response_model=TableLive,
    responses={409: {"description": "Camera not live yet"}},
    summary="One table: state, party size, durations",
)
def table(
    context: Context,
    table_id: str,
    camera_id: Annotated[
        str | None, Query(description="Needed only if several cameras have this table id")
    ] = None,
) -> TableLive:
    owner = context.find_table(table_id, camera_id)
    cam = camera_occupancy(context, owner)
    if cam.status != "live":
        raise ApiError(
            409, "camera_not_live", f"Camera {owner!r} is {cam.status.replace('_', ' ')}"
        )
    for t in cam.tables:
        if t.table == table_id:
            return t
    raise ApiError(409, "camera_not_live", f"Camera {owner!r} has not reported {table_id!r}")
