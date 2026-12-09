"""Health, performance metrics and automatic checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from restaurant_ai.api.deps import Context
from restaurant_ai.api.models import (
    CameraHealthSummary,
    ChecksResponse,
    ErrorResponse,
    HealthResponse,
)
from restaurant_ai.database import check_consistency

router = APIRouter(prefix="/api", tags=["system"])

_DOWN = {"stopped", "failed", "not_running"}


def _summaries(context: Context) -> list[CameraHealthSummary]:
    out = []
    for camera_id in context.camera_ids(None):
        service = context.services.get(camera_id)
        if service is None:
            out.append(CameraHealthSummary(camera=camera_id, running=False, status="not_running"))
            continue
        h = service.health()
        out.append(
            CameraHealthSummary(
                camera=camera_id,
                running=True,
                status=h["status"],
                camera_status=h.get("camera_status"),
                processing_fps=h.get("processing_fps"),
                target_fps=h.get("target_fps"),
                checks=h.get("checks", []),
            )
        )
    return out


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "Pipeline down"}},
    summary="Service and camera status",
)
def health(context: Context) -> JSONResponse:
    """``ok`` when every running camera is healthy; ``degraded`` when any check is
    raised; ``down`` (HTTP 503) when no camera runs or one has stopped or failed.
    Cameras that are configured but not started by this process are reported as
    ``not_running`` and do not make the system down on their own."""
    cameras = _summaries(context)
    running = [c for c in cameras if c.running]
    status: Literal["ok", "degraded", "down"]
    if not running or any(c.status in _DOWN for c in running):
        status = "down"
    elif any(c.status == "degraded" or c.checks for c in running):
        status = "degraded"
    else:
        status = "ok"
    now = datetime.now(UTC)
    body = HealthResponse(
        status=status,
        time=now,
        api_uptime_s=round((now - context.started_at).total_seconds(), 1),
        pipeline=bool(context.services),
        database=context.db_path.is_file(),
        cameras=cameras,
    )
    return JSONResponse(body.model_dump(mode="json"), status_code=503 if status == "down" else 200)


@router.get(
    "/metrics/performance",
    summary="FPS, latencies, memory, database queue per running camera",
)
def performance(context: Context, request: Request) -> dict[str, Any]:
    """The full health report of every running camera service (Module 3.2): frames
    per second against the target, stage latencies, live-frame rendering, process,
    private and GPU memory with the memory-growth trend, database queue and failures.
    ``push``: the ``/ws/live`` connections and messages sent (Module 3.6).
    ``bridge``: sending to the ASP.NET Core server: link, backlog, errors (Module 3.9)."""
    hub = getattr(request.app.state, "push", None)
    bridge = getattr(request.app.state, "bridge", None)
    error = getattr(request.app.state, "bridge_error", None)
    return {
        "time": datetime.now(UTC).isoformat(),
        "cameras": {cid: s.health() for cid, s in context.services.items()},
        "push": None if hub is None else hub.stats(),
        "bridge": bridge.stats() if bridge is not None else {"enabled": False, "error": error},
    }


@router.get(
    "/checks",
    response_model=ChecksResponse,
    responses={503: {"model": ErrorResponse, "description": "No database (with verify)"}},
    summary="Automatic checks (live and history consistency)",
)
def checks(
    context: Context,
    verify: Annotated[
        bool, Query(description="Also run the history consistency checks now (read-only)")
    ] = False,
) -> ChecksResponse:
    """The automatic acceptance checks (decision 2026-12-07): the live checks of each
    running camera (camera, rate, failed frames, database, memory growth) and its
    latest periodic history check (every 5 minutes). ``verify=true`` also checks the
    whole history database now."""
    cameras: dict[str, dict[str, Any]] = {}
    ok = True
    for camera_id, service in context.services.items():
        h = service.health()
        report = h.get("database_checks")
        cameras[camera_id] = {"live": h.get("checks", []), "history": report}
        ok = ok and not h.get("checks") and (report is None or bool(report.get("ok", True)))
    history = None
    if verify:
        for repo in context.open_repository():
            history = check_consistency(repo).as_dict()
        ok = ok and history is not None and bool(history["ok"])
    return ChecksResponse(ok=ok, cameras=cameras, history=history)
