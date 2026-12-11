"""Commands from the ASP.NET Core server (Module 3.10, contract §8).

Carried out on the running camera services:

* ``status``: each camera's status, connection, layout hash and processing rate;
* ``set_layout_override``: the layout is validated (the 2.1 model), saved to
  ``data/layout_overrides/`` and applied between two frames; automatic discovery
  keeps learning but no longer changes the layout; kept after a restart;
* ``clear_layout_override``: back to the hand-drawn file or the automatic layout;
* ``reset_auto_layout``: the learned tables are forgotten and learned again
  (automatic layouts only);
* ``reference_picture``: a fresh frame, faces blurred, nothing drawn, at most
  1280 px wide, as base64 JPEG;
* ``stop_camera`` / ``start_camera``: graceful stop (final history written) / a new
  camera service (the models are loaded);
* ``camera_sources`` (Module 3.17): the network cameras of ``config/cameras.json``,
  running or not, with what may be shown of their address (host and port only);
* ``set_camera_address`` (Module 3.17): a new address for a network camera; tried
  first (one frame), then written to ``.env`` and the camera restarted (or started,
  with ``start``). A full address never appears in a result, a message or the log.

Layout changes run on the camera's processor thread (``run_in_processor``), so they
never interrupt a frame. Slow work runs in worker threads; the event loop never waits.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from pydantic import ValidationError

from restaurant_ai.api.context import ApiContext, ServiceLike
from restaurant_ai.api.errors import ApiError
from restaurant_ai.camera import address
from restaurant_ai.camera.config import RtspSourceConfig
from restaurant_ai.contract.v1 import Command, CommandResult
from restaurant_ai.layout_discovery import AUTO_SOURCE
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.table_mapping.overrides import clear_override, save_override

logger = logging.getLogger(__name__)

PICTURE_MAX_WIDTH = 1280
PICTURE_QUALITY = 85
PICTURE_WAIT_S = 5.0
FRESH_S = 2.0
SERVER_SOURCE = "set by the server"
PROBE_TIMEOUT_S = 10.0


class Refusal(Exception):  # noqa: N818  # an answer, not a failure
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


ServiceFactory = Callable[[str], ServiceLike]


class CommandHandler:
    def __init__(
        self,
        context: ApiContext,
        *,
        start_service: ServiceFactory | None = None,
        overrides_dir: Path | None = None,
        probe: address.Probe | None = None,
        env_file: Path | None = None,
    ) -> None:
        """``start_service(camera_id)`` builds and starts a camera service (default: the
        factory, which loads the models); ``overrides_dir`` defaults to
        ``data/layout_overrides``; ``probe(url, timeout_s)`` tries a camera address
        (default: read one frame); ``env_file`` defaults to the project's ``.env``."""
        self.context = context
        self.start_service = start_service or _start_with_factory(context)
        self.overrides_dir = overrides_dir
        self.probe = probe or address.probe
        self.env_file = env_file
        self._address_lock = asyncio.Lock()

    async def handle(self, c: Command) -> CommandResult:
        if c.expires_at is not None and datetime.now(UTC) > c.expires_at:
            return _refused(c, "expired", "The command arrived after expires_at")
        try:
            result = await self._carry_out(c)
        except Refusal as r:
            return _refused(c, r.code, r.message)
        except Exception as exc:
            logger.exception("command %s %s failed", c.name, c.command_id)
            return CommandResult(
                command_id=c.command_id,
                status="failed",
                code="error",
                message=f"{type(exc).__name__}: {exc}"[:300],
            )
        logger.info("command %s (%s) done", c.name, c.camera_id or "all cameras")
        return CommandResult(command_id=c.command_id, status="done", result=result)

    # ------------------------------------------------------------------ helpers

    def _camera(self, c: Command) -> str:
        if c.camera_id is None:
            raise Refusal("unknown_camera", f"{c.name!r} needs a camera_id")
        try:
            return self.context.camera(c.camera_id).camera_id
        except ApiError:
            raise Refusal("unknown_camera", f"No camera {c.camera_id!r}") from None

    def _running(self, camera_id: str) -> ServiceLike:
        service = self.context.services.get(camera_id)
        if service is None or service.health().get("status") in ("stopped", "failed", "stopping"):
            raise Refusal("camera_not_running", f"Camera {camera_id!r} is not running")
        return service

    @staticmethod
    async def _in_processor(service: ServiceLike, fn: Callable[[Any], Any]) -> Any:
        run = getattr(service, "run_in_processor", None)
        if run is None:
            raise Refusal("not_supported", "This camera service cannot take commands")
        try:
            return await asyncio.to_thread(run, fn)
        except RuntimeError as exc:
            raise Refusal("camera_not_running", str(exc)) from None

    # ------------------------------------------------------------------ commands

    async def _carry_out(self, c: Command) -> dict[str, Any]:
        if c.name == "status":
            return {"cameras": self._status(c)}
        if c.name == "camera_sources":
            return {"cameras": self._sources()}
        camera_id = self._camera(c)
        if c.name == "set_camera_address":
            async with self._address_lock:
                return await self._set_address(camera_id, c.args)
        if c.name == "set_layout_override":
            return await self._set_override(camera_id, c.args)
        if c.name == "clear_layout_override":
            return await self._clear_override(camera_id)
        if c.name == "reset_auto_layout":
            return await self._reset(camera_id)
        if c.name == "reference_picture":
            return await asyncio.to_thread(
                self._picture, camera_id, bool(c.args.get("clean", True))
            )
        if c.name == "stop_camera":
            return await self._stop(camera_id)
        if c.name == "start_camera":
            return await self._start(camera_id)
        raise Refusal("unknown_command", c.name)

    def _status(self, c: Command) -> list[dict[str, Any]]:
        cams = self.context.camera_ids(None) if c.camera_id is None else [self._camera(c)]
        out = []
        for cid in cams:
            service = self.context.services.get(cid)
            health = service.health() if service is not None else {}
            out.append(
                {
                    "camera_id": cid,
                    "status": health.get("status", "not_running"),
                    "camera_status": health.get("camera_status"),
                    "layout_hash": self.context.layout_hash(cid) if service is not None else None,
                    "processing_fps": health.get("processing_fps"),
                }
            )
        return out

    def _sources(self) -> list[dict[str, Any]]:
        out = []
        for cam in self.context.cameras.cameras:
            if not isinstance(cam.source, RtspSourceConfig):
                continue
            url = address.current(cam.source.url_env)
            service = self.context.services.get(cam.camera_id)
            health = service.health() if service is not None else {}
            status = health.get("status", "not_running")
            shown = address.shown(url) if url is not None else None
            out.append(
                {
                    "camera_id": cam.camera_id,
                    "name": cam.name,
                    "branch_id": cam.branch_id,
                    "running": status not in ("not_running", "stopped", "failed"),
                    "camera_status": health.get("camera_status"),
                    "address": None if shown is None else shown.text,
                    "scheme": None if shown is None else shown.scheme,
                }
            )
        return out

    async def _set_address(self, camera_id: str, args: dict[str, Any]) -> dict[str, Any]:
        source = self.context.camera(camera_id).source
        if not isinstance(source, RtspSourceConfig):
            raise Refusal("not_network_camera", f"{camera_id} is not a network camera")
        typed = args.get("address")
        if not isinstance(typed, str):
            raise Refusal("invalid_address", "Enter the camera's address")
        try:
            url = address.resolve(typed, address.current(source.url_env))
        except address.AddressError as exc:
            raise Refusal("invalid_address", str(exc)) from None
        where = address.shown(url).text
        if args.get("test", True) is not False:
            # the transport the camera service uses (sources.py), so the test is like the real thing
            os.environ.setdefault(
                "OPENCV_FFMPEG_CAPTURE_OPTIONS", f"rtsp_transport;{source.transport}"
            )
            ok = await asyncio.to_thread(self.probe, url, PROBE_TIMEOUT_S)
            if not ok:
                raise Refusal(
                    "no_picture",
                    f"No picture from {where}. Check that the camera is on, on the same "
                    "network, and that the address is right.",
                )
        await asyncio.to_thread(address.store, source.url_env, url, self.env_file)
        logger.info("%s: camera address changed to %s by the server", camera_id, where)
        service = self.context.services.get(camera_id)
        running = service is not None and service.health().get("status") not in (
            "stopped",
            "failed",
        )
        restarted = started = False
        if running:
            await self._stop(camera_id)
            await self._start(camera_id)
            restarted = True
        elif args.get("start") is True:
            await self._start(camera_id)
            started = True
        new = self.context.services.get(camera_id)
        status = new.health().get("camera_status") if new is not None else None
        return {
            "address": where,
            "restarted": restarted,
            "started": started,
            "camera_status": status,
        }

    async def _set_override(self, camera_id: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            layout = CameraLayout.model_validate(args.get("layout"))
        except ValidationError as exc:
            raise Refusal("invalid_layout", _short(exc)) from None
        if layout.camera_id != camera_id:
            raise Refusal(
                "invalid_layout", f"layout is for {layout.camera_id!r}, not {camera_id!r}"
            )
        if layout.reference.source == AUTO_SOURCE:  # it is the server's layout now
            ref = layout.reference.model_copy(update={"source": SERVER_SOURCE})
            layout = layout.model_copy(update={"reference": ref})
        await asyncio.to_thread(save_override, layout, self.overrides_dir)
        service = self.context.services.get(camera_id)
        applied = False
        if service is not None:
            with _suppress_not_running():
                at = datetime.now(UTC)
                await self._in_processor(
                    service, lambda e: e.set_layout_override(layout, e.last_at or at)
                )
                applied = True
        return {"layout_hash": layout.content_hash(), "applied": applied}

    async def _clear_override(self, camera_id: str) -> dict[str, Any]:
        removed = await asyncio.to_thread(clear_override, camera_id, self.overrides_dir)
        service = self.context.services.get(camera_id)
        layout_hash = None
        if service is not None:
            with _suppress_not_running():
                at = datetime.now(UTC)
                layout_hash = await self._in_processor(
                    service, lambda e: e.clear_layout_override(e.last_at or at)
                )
        return {"layout_hash": layout_hash, "removed": removed}

    async def _reset(self, camera_id: str) -> dict[str, Any]:
        service = self._running(camera_id)
        at = datetime.now(UTC)

        def reset(engine: Any) -> None:
            try:
                engine.reset_auto_layout(engine.last_at or at)
            except ValueError as exc:
                raise Refusal("not_automatic", str(exc)) from None

        await self._in_processor(service, reset)
        return {"layout_hash": None}

    def _picture(self, camera_id: str, clean: bool) -> dict[str, Any]:
        frames = getattr(self._running(camera_id), "frames", None)
        if frames is None or not frames.enabled:
            raise Refusal("no_frame", "Live frames are off (config/service.json live_frames)")
        frames.request(clean=clean)
        current = frames.latest(-1, 0, clean=clean)
        fresh = (
            current is not None
            and current.captured_perf is not None
            and time.perf_counter() - current.captured_perf <= FRESH_S
        )
        frame = current if fresh else None
        if frame is None:
            after = -1 if current is None else current.sequence
            frame = frames.latest(after, PICTURE_WAIT_S, clean=clean)
        if frame is None:
            raise Refusal("no_frame", f"Camera {camera_id!r} has not produced a frame")
        image = cv2.imdecode(np.frombuffer(frame.jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError("the frame could not be decoded")
        h, w = image.shape[:2]
        if w > PICTURE_MAX_WIDTH:
            scale = PICTURE_MAX_WIDTH / w
            image = cv2.resize(
                image, (PICTURE_MAX_WIDTH, round(h * scale)), interpolation=cv2.INTER_AREA
            )
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, PICTURE_QUALITY])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        captured = frame.timestamp.isoformat() if frame.timestamp is not None else None
        return {
            "jpeg_base64": base64.b64encode(buf.tobytes()).decode(),
            "width": image.shape[1],
            "height": image.shape[0],
            "captured_at": captured,
            "faces_blurred": True,
        }

    async def _stop(self, camera_id: str) -> dict[str, Any]:
        service = self.context.services.get(camera_id)
        if service is not None and service.health().get("status") not in ("stopped", "failed"):
            stop = getattr(service, "stop", None)
            if stop is None:
                raise Refusal("not_supported", "This camera service cannot be stopped")
            await asyncio.to_thread(stop)
            logger.info("%s: stopped by the server", camera_id)
        return {"camera_status": "stopped"}

    async def _start(self, camera_id: str) -> dict[str, Any]:
        service = self.context.services.get(camera_id)
        if service is not None and service.health().get("status") not in ("stopped", "failed"):
            return {"camera_status": service.health().get("camera_status"), "already_running": True}
        new = await asyncio.to_thread(self.start_service, camera_id)
        self.context.services[camera_id] = new
        logger.info("%s: started by the server", camera_id)
        return {"camera_status": new.health().get("camera_status"), "already_running": False}


def _refused(c: Command, code: str, message: str) -> CommandResult:
    return CommandResult(command_id=c.command_id, status="refused", code=code, message=message)


def _short(exc: ValidationError) -> str:
    errors = exc.errors()[:3]
    parts = [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in errors]
    return "; ".join(parts)[:300]


class _suppress_not_running:  # noqa: N801  # a context manager, used like contextlib.suppress
    """A camera stopped meanwhile: the saved override is used when it starts again."""

    def __enter__(self) -> None:
        return None

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: object
    ) -> bool:
        return isinstance(exc, Refusal) and exc.code == "camera_not_running"


def _start_with_factory(context: ApiContext) -> ServiceFactory:
    def start(camera_id: str) -> ServiceLike:
        from restaurant_ai.pipeline.factory import build_service  # loads the models

        service = build_service(camera_id, auto_layout_only=context.config.auto_layout_only)
        service.start()
        return service

    return start
