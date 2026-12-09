"""``/ws/live``: the live state pushed to the browser (Module 3.6).

Messages (JSON text, ``LiveMessage``):

* ``snapshot`` right after connecting;
* ``update`` when a shown value changes (checked every ``push_interval_s``);
* ``heartbeat`` after ``push_heartbeat_s`` without a change (it corrects durations
  and tells the browser the connection is alive).

Each one is the complete state, as ``GET /api/occupancy/current`` returns it.
Refusals are one ``{"type": "error", "error": {"code", "message"}}`` message and a
close: 1008 for an unknown camera, 1013 when ``push_max_clients`` are connected,
1001 when the server shuts down. Messages from the client are read and ignored.

A slow client only ever gets the newest state (nothing queues up), and one that
cannot take a message within ``push_send_timeout_s`` is disconnected; neither the
pipeline nor other clients wait for it.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Annotated

import anyio
from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from starlette.types import ASGIApp

from restaurant_ai.api.context import ApiContext
from restaurant_ai.api.errors import ApiError, error_body
from restaurant_ai.api.models import LiveMessage
from restaurant_ai.api.push import LivePush, change_key

logger = logging.getLogger(__name__)

router = APIRouter()

CLOSE_GOING_AWAY = 1001
CLOSE_INVALID = 1008
CLOSE_TRY_LATER = 1013


def live_push(app: ASGIApp) -> LivePush:
    hub: LivePush = app.state.push  # type: ignore[attr-defined]
    return hub


async def _refuse(websocket: WebSocket, code: str, message: str, close_code: int) -> None:
    await websocket.send_json({"type": "error", **error_body(code, message)})
    await websocket.close(close_code)


async def _push(
    websocket: WebSocket, context: ApiContext, hub: LivePush, camera_id: str | None
) -> None:
    """Send until the server shuts down, the client is gone or too slow."""
    last: dict[str, str] | None = None
    last_sent, seq = 0.0, 0
    while not hub.closed:
        state = hub.current(context, camera_id)
        key, now = change_key(state), hub.clock()
        changed: list[str] = []
        if last is None:
            kind: str | None = "snapshot"
        elif key != last:
            kind = "update"
            changed = [cid for cid, value in key.items() if last.get(cid) != value]
        elif now - last_sent >= hub.heartbeat_s:
            kind = "heartbeat"
        else:
            kind = None
        if kind is not None:
            seq += 1
            message = LiveMessage(
                type=kind, seq=seq, changed=changed,  # type: ignore[arg-type]
                time=state.time, totals=state.totals, cameras=state.cameras,
            )  # fmt: skip
            try:
                with anyio.fail_after(hub.send_timeout_s):
                    await websocket.send_text(message.model_dump_json())
            except TimeoutError:
                hub.dropped_slow()
                logger.warning("live push: client slower than %ss, dropped", hub.send_timeout_s)
                return
            hub.sent(kind)
            last, last_sent = key, now
        await anyio.sleep(hub.interval_s)
    with anyio.move_on_after(1):
        await websocket.close(CLOSE_GOING_AWAY)


@router.websocket("/ws/live")
async def live(
    websocket: WebSocket,
    camera_id: Annotated[str | None, Query(description="Limit to one camera")] = None,
) -> None:
    context: ApiContext = websocket.app.state.context
    hub = live_push(websocket.app)
    await websocket.accept()
    try:
        context.camera_ids(camera_id)  # unknown camera: refused
    except ApiError as exc:
        await _refuse(websocket, exc.code, exc.message, CLOSE_INVALID)
        return
    if not hub.join():
        if hub.closed:
            await _refuse(websocket, "shutting_down", "The server is stopping", CLOSE_GOING_AWAY)
        else:
            await _refuse(
                websocket, "too_many_clients",
                f"The maximum of {hub.max_clients} live connections is reached; retry later",
                CLOSE_TRY_LATER,
            )  # fmt: skip
        return
    logger.info("live push: client connected (%d open)", hub.stats()["clients"])
    try:
        async with anyio.create_task_group() as tg:

            async def drain() -> None:
                """Read (and ignore) client messages; end everything on disconnect."""
                try:
                    while (await websocket.receive())["type"] != "websocket.disconnect":
                        pass
                finally:
                    tg.cancel_scope.cancel()

            tg.start_soon(drain)
            with contextlib.suppress(WebSocketDisconnect, OSError):  # gone during a send
                await _push(websocket, context, hub, camera_id)
            tg.cancel_scope.cancel()
    finally:
        hub.leave()
        logger.info("live push: client disconnected (%d open)", hub.stats()["clients"])
