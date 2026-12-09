"""Live video in the browser (Module 3.4): MJPEG streams, snapshots, a viewer page.

MJPEG (``multipart/x-mixed-replace``) is the plan's choice: it works in a plain
``<img>`` tag and suits the ~3 FPS the pipeline produces. Every frame comes from the
service's render thread, which anonymises faces *before* drawing anything (I-16); if
anonymisation fails the frame is not published, so a stream can only ever carry
blurred frames.

Each part carries ``X-Frame-Timestamp`` (capture time) and ``X-Frame-Age-Ms`` (capture
to send), so stream latency can be measured from any client.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

import anyio
from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse

from restaurant_ai.api.context import ApiContext, ServiceLike
from restaurant_ai.api.deps import Context
from restaurant_ai.api.errors import ApiError
from restaurant_ai.api.models import ERRORS, ErrorResponse
from restaurant_ai.api.viewer import VIEWER_HTML
from restaurant_ai.pipeline.live import FrameBuffer, LiveFrame

router = APIRouter(tags=["live video"])

BOUNDARY = "frame"
WAIT_S = 1.0  # a viewer renews its lease and checks for disconnects at least this often
SNAPSHOT_WAIT_S = 5.0
SNAPSHOT_MAX_AGE_S = 2.0
STALE_S = 2.0  # a frame left from before this viewer connected is skipped if older

STREAM_ERRORS: dict[int | str, dict[str, object]] = {
    404: ERRORS[404],
    409: {"model": ErrorResponse, "description": "Camera not running or live frames off"},
    503: {"model": ErrorResponse, "description": "Too many viewers, or no frame yet"},
}


def _service(context: ApiContext, camera_id: str) -> ServiceLike:
    context.camera(camera_id)  # 404 for an unknown camera
    service = context.services.get(camera_id)
    if service is None:
        raise ApiError(409, "camera_not_live", f"Camera {camera_id!r} is not running")
    if not service.frames.enabled:
        raise ApiError(
            409, "live_frames_disabled", "Live frames are off (config/service.json live_frames)"
        )
    return service


def _age_ms(frame: LiveFrame) -> float | None:
    if frame.captured_perf is None:
        return None
    return round((time.perf_counter() - frame.captured_perf) * 1000, 1)


def _part(frame: LiveFrame, age_ms: float | None) -> bytes:
    headers = [
        f"--{BOUNDARY}",
        "Content-Type: image/jpeg",
        f"Content-Length: {len(frame.jpeg)}",
        f"X-Frame-Sequence: {frame.sequence}",
    ]
    if frame.timestamp is not None:
        headers.append(f"X-Frame-Timestamp: {frame.timestamp.isoformat()}")
    if age_ms is not None:
        headers.append(f"X-Frame-Age-Ms: {age_ms}")
    return ("\r\n".join(headers) + "\r\n\r\n").encode() + frame.jpeg + b"\r\n"


async def mjpeg(
    frames: FrameBuffer,
    token: int,
    is_disconnected: Callable[[], Awaitable[bool]],
    max_frames: int | None = None,
) -> AsyncIterator[bytes]:
    """Parts until the client leaves, the camera stops or ``max_frames`` are sent.
    Always releases the viewer lease."""
    last, sent = -1, 0
    try:
        # Rendering may have been off: the frame already in the buffer can be from a
        # previous viewer, seconds or minutes old. Start from a fresh one instead
        # (this viewer's lease turns rendering on; the next frame is one cycle away).
        leftover = frames.latest(-1, 0, viewer=token)
        if leftover is not None and ((age := _age_ms(leftover)) is None or age > STALE_S * 1000):
            last = leftover.sequence
        while max_frames is None or sent < max_frames:
            if await is_disconnected():
                break
            frame = await anyio.to_thread.run_sync(
                lambda: frames.latest(last, WAIT_S, viewer=token)  # noqa: B023
            )
            if frame is None:
                if frames.closed:
                    break
                continue
            last = frame.sequence
            age = _age_ms(frame)
            frames.record_sent(age)
            yield _part(frame, age)
            sent += 1
    finally:
        frames.close_viewer(token)


@router.get(
    "/stream/{camera_id}",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {f"multipart/x-mixed-replace; boundary={BOUNDARY}": {}},
            "description": "MJPEG stream of anonymised, annotated frames",
        },
        **STREAM_ERRORS,
    },
    summary="Live video (MJPEG, faces blurred)",
)
async def stream(
    request: Request,
    context: Context,
    camera_id: str,
    max_frames: Annotated[
        int | None, Query(ge=1, description="End the stream after this many frames")
    ] = None,
) -> StreamingResponse:
    """Use it as an image source: ``<img src="/stream/cam01">``. Frames arrive at the
    camera's processing rate (about 3 per second); a slow client skips frames rather
    than falling behind. Rendering runs only while somebody watches."""
    service = _service(context, camera_id)
    token = service.frames.open_viewer(service.max_viewers)
    if token is None:
        raise ApiError(
            503, "too_many_viewers", f"Camera {camera_id!r} already has the maximum of "
            f"{service.max_viewers} viewers",
        )  # fmt: skip
    return StreamingResponse(
        mjpeg(service.frames, token, request.is_disconnected, max_frames),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/stream/{camera_id}/snapshot.jpg",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}, **STREAM_ERRORS},
    summary="The latest frame as one JPEG (faces blurred)",
)
async def snapshot(
    context: Context,
    camera_id: str,
    clean: Annotated[
        bool,
        Query(
            description="Faces blurred but nothing drawn, full resolution: a reference "
            "picture for drawing the table layout"
        ),
    ] = False,
) -> Response:
    """The newest frame if it is under 2 s old; otherwise rendering is requested and
    the next frame returned (up to 5 s)."""
    frames = _service(context, camera_id).frames
    frames.request(clean=clean)
    current = frames.latest(-1, 0, clean=clean)
    if current is not None and (age := _age_ms(current)) is not None:
        fresh = age <= SNAPSHOT_MAX_AGE_S * 1000
    else:
        fresh = False
    frame = current if fresh else None
    if frame is None:
        after = -1 if current is None else current.sequence
        frame = await anyio.to_thread.run_sync(
            lambda: frames.latest(after, SNAPSHOT_WAIT_S, clean=clean)
        )
    if frame is None:
        raise ApiError(503, "no_frame", f"Camera {camera_id!r} has not produced a frame yet")
    headers = {"Cache-Control": "no-store", "X-Frame-Sequence": str(frame.sequence)}
    if frame.timestamp is not None:
        headers["X-Frame-Timestamp"] = frame.timestamp.isoformat()
    return Response(frame.jpeg, media_type="image/jpeg", headers=headers)


@router.get("/live", response_class=HTMLResponse, summary="Live viewer page")
def live_page() -> HTMLResponse:
    """All running cameras side by side with their table states (pushed over
    ``/ws/live``, polled every 2 s only while that is unavailable; 3.7 adds the
    dashboard)."""
    return HTMLResponse(VIEWER_HTML, headers={"Cache-Control": "no-store"})
