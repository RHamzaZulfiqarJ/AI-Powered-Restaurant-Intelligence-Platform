"""FastAPI application (Module 3.3).

``create_app()`` with no context is the production app: its lifespan loads the
configuration, starts one ``CameraService`` per camera (``config/api.json``) and stops
them gracefully on shutdown (final history writes first). ``create_app(context)``
serves a ready-made context (tests, or an API over existing history only).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from restaurant_ai import __version__
from restaurant_ai.api.config import ApiConfig, load_api_config
from restaurant_ai.api.context import ApiContext, ServiceLike
from restaurant_ai.api.errors import install_error_handlers
from restaurant_ai.api.push import LivePush
from restaurant_ai.api.routes import cameras, history, occupancy, push, stream, system
from restaurant_ai.bridge.config import KEY_ENV, BridgeConfig, load_bridge_config
from restaurant_ai.camera.catalog import select_cameras
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.core.secrets import MissingSecretError, get_secret
from restaurant_ai.pipeline.config import load_service_config
from restaurant_ai.pipeline.service import CameraService
from restaurant_ai.table_mapping import find_layout

logger = logging.getLogger(__name__)

DESCRIPTION = """
Live table occupancy and history from the restaurant cameras.

* **Live** (`/api/occupancy/...`, `/api/health`, `/api/metrics/performance`): snapshots
  of the running pipeline, updated after every processed frame.
* **Push** (`/ws/live`, WebSocket): the same live state sent when it changes, with a
  heartbeat every 5 s (WebSocket routes are not listed below; see `docs/api.md`).
* **History** (`/api/history/...`): read-only queries of the history database; times
  are UTC, ranges are `[from, to)`, results oldest first with a `limit`.
* **Errors** always look like `{"error": {"code": "...", "message": "..."}}`.

No authentication in the MVP: serve it on this machine or the local network only.
"""


def build_context(config: ApiConfig) -> ApiContext:
    """Configuration, layouts and database path; services are added by the lifespan."""
    cams = load_cameras_config()
    layouts = {
        c.camera_id: layout
        for c in cams.cameras
        if (layout := find_layout(c.camera_id)) is not None
    }
    return ApiContext(
        config=config,
        cameras=cams,
        layouts=layouts,
        db_path=load_service_config().database_path(),
    )


def _start_services(context: ApiContext) -> list[CameraService]:
    from restaurant_ai.pipeline.factory import build_service  # loads the models

    ids = select_cameras(context.cameras, context.config.cameras)
    started: list[CameraService] = []
    try:
        for camera_id in ids:
            service = build_service(camera_id, auto_layout_only=context.config.auto_layout_only)
            service.start()
            started.append(service)
            context.services[camera_id] = service
    except BaseException:
        _stop_services(started)
        raise
    return started


def _stop_services(services: list[CameraService]) -> None:
    for service in reversed(services):
        try:
            report = service.stop()
            logger.info("%s stopped: %s", service.camera_id, report.as_dict() if report else None)
        except Exception:
            logger.exception("%s: stop failed", service.camera_id)


def end_live_streams(app: FastAPI) -> int:
    """Close every camera's frame buffer so open MJPEG streams finish within a second,
    and close the live push (``/ws/live`` connections end within one interval).

    Called when shutdown begins (Ctrl+C): the server waits for open responses before
    the application shutdown stops the cameras, and a live stream never ends on its
    own. Returns the number of cameras whose streams were ended."""
    hub: LivePush | None = getattr(app.state, "push", None)
    if hub is not None:
        hub.close()
    context: ApiContext | None = getattr(app.state, "context", None)
    if context is None:
        return 0
    for service in context.services.values():
        service.frames.close()
    return len(context.services)


async def start_bridge(app: FastAPI, ctx: ApiContext, config: BridgeConfig | None) -> None:
    """Start the bridge to the ASP.NET Core server when ``config/bridge.json`` enables it
    (Module 3.9). A missing key is reported, never fatal: the pipeline keeps running and
    its events wait in the outbox."""
    config = config if config is not None else load_bridge_config()
    app.state.bridge, app.state.bridge_error = None, None
    if not config.enabled:
        return
    try:
        key = get_secret(KEY_ENV)
    except MissingSecretError:
        app.state.bridge_error = f"{KEY_ENV} is not set: events wait in the outbox"
        logger.error("bridge: %s", app.state.bridge_error)
        return
    from restaurant_ai.bridge.bridge import Bridge  # here: the bridge imports the API

    bridge = Bridge(config, ctx, key)
    await bridge.start()
    app.state.bridge = bridge


async def stop_bridge(app: FastAPI) -> None:
    bridge: Any = getattr(app.state, "bridge", None)
    if bridge is not None:
        await bridge.stop()


def create_app(
    context: ApiContext | None = None,
    *,
    config: ApiConfig | None = None,
    bridge: BridgeConfig | None = None,
) -> FastAPI:
    """``bridge``: settings of the bridge to the ASP.NET Core server (default
    ``config/bridge.json``; with a ready-made ``context`` only if given)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if context is not None:
            app.state.context = context
            app.state.bridge = None
            if bridge is not None:
                await start_bridge(app, context, bridge)
            try:
                yield
            finally:
                await stop_bridge(app)
            return
        ctx = build_context(config or load_api_config())
        app.state.context = ctx
        app.state.push = LivePush(ctx.config)
        services = _start_services(ctx) if ctx.config.start_pipeline else []
        await start_bridge(app, ctx, bridge)
        logger.info("API ready; cameras running: %s", ", ".join(ctx.services) or "none")
        try:
            yield
        finally:
            app.state.push.close()
            await stop_bridge(app)  # unsent events stay in the outbox
            # every camera now in the context: commands may have started others (3.10)
            running = list(dict.fromkeys([*services, *ctx.services.values()]))
            _stop_services([s for s in running if isinstance(s, CameraService)])

    app = FastAPI(
        title="Restaurant Intelligence API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    if context is not None:
        app.state.context = context  # also available without running the lifespan
        app.state.push = LivePush(context.config)
    install_error_handlers(app)
    for module in (system, occupancy, cameras, history, stream, push):
        app.include_router(module.router)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    return app


__all__ = ["ApiContext", "ServiceLike", "build_context", "create_app", "end_live_streams"]
