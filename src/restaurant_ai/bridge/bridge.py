"""The bridge to the ASP.NET Core server (Module 3.9, contract ``docs/pipeline_contract.md``).

Runs inside the API process (its event loop), next to the camera services:

* **Events** — the outbox's changes are sent in order to ``POST /pipeline/v1/events``.
  The confirmed position moves only after the server's answer, so after a restart,
  a crash or an outage the pipeline continues where the server stopped (at least
  once; the server recognises duplicates). Error handling as in contract §4:
  backoff (``Retry-After`` honoured), smaller batches after 413, a pause after
  400/401/409 (refused) and a health warning.
* **Link** — the pipeline opens ``/pipeline/v1/link``: ``hello`` → ``welcome``, the
  live state of every camera as a snapshot, on every shown change and every 5 s;
  reconnects with backoff. Commands are answered; ``status`` is carried out, the
  others arrive with Module 3.10 (refused as ``not_available`` until then).

The pipeline never waits for the bridge: the camera services write to the local
database as before, and the bridge only reads it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from restaurant_ai import __version__
from restaurant_ai.api.context import ApiContext
from restaurant_ai.api.models import LiveMessage
from restaurant_ai.api.push import change_key
from restaurant_ai.api.routes.occupancy import occupancy_now
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.bridge.outbox import Outbox
from restaurant_ai.contract import convert
from restaurant_ai.contract.v1 import (
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    CLOSE_UNSUPPORTED_CONTRACT,
    CONTRACT_VERSION,
    BatchResult,
    CameraInfo,
    Command,
    CommandResult,
    EventMessage,
    Hello,
    Live,
    Welcome,
)
from restaurant_ai.core.venue import load_venue_settings

logger = logging.getLogger(__name__)

LiveKind = Literal["snapshot", "update", "heartbeat"]


class Refused(Exception):  # noqa: N818  # a state, not an error of ours
    """The server refused us for a reason that waiting will not fix by itself."""


class Bridge:
    def __init__(
        self,
        config: BridgeConfig,
        context: ApiContext,
        key: str,
        *,
        db_path: Path | None = None,
        timezone: str | None = None,
    ) -> None:
        if not config.server_url:
            raise ValueError("server_url is not set")
        self.cfg, self.context, self.key = config, context, key
        self.base = config.server_url.rstrip("/")
        self.db_path = db_path or context.db_path
        self.timezone = timezone or load_venue_settings().timezone
        self.outbox: Outbox | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()
        self.started_at = datetime.now(UTC)
        self._cameras_sent = False
        self._answers: dict[str, CommandResult] = {}
        self.state: dict[str, Any] = {
            "events": "starting",
            "link": "starting",
            "batches": 0,
            "sent": 0,
            "stored": 0,
            "duplicates": 0,
            "rejected": 0,
            "skipped": 0,
            "retries": 0,
            "refusals": 0,
            "last_error": None,
            "last_sent_at": None,
            "links": 0,
            "live_sent": 0,
            "commands": 0,
        }

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self.outbox = await asyncio.to_thread(Outbox, self.db_path)
        self._tasks = [
            asyncio.create_task(self._events_loop(), name="bridge-events"),
            asyncio.create_task(self._link_loop(), name="bridge-link"),
        ]
        logger.info("bridge: sending to %s as %s", self.base, self.cfg.pipeline_id)

    async def stop(self, timeout: float = 3.0) -> None:
        """Stop sending; whatever is not confirmed stays in the outbox for next time."""
        self._stopping.set()
        for task in self._tasks:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*self._tasks, return_exceptions=True), timeout)
        if self.outbox is not None:
            with contextlib.suppress(Exception):  # keep the last known position in the stats
                self.state["position"] = self.outbox.position()
                self.state["backlog"] = self.outbox.backlog()
            self.outbox.close()
            self.outbox = None
        self.state["events"] = self.state["link"] = "stopped"

    def stats(self) -> dict[str, Any]:
        out = dict(self.state)
        out |= {"server": self.base, "pipeline_id": self.cfg.pipeline_id}
        if self.outbox is not None:
            try:
                out["backlog"] = self.outbox.backlog()
                out["position"] = self.outbox.position()
            except Exception as exc:  # a stats call never fails the health route
                out["backlog"] = None
                out["position_error"] = str(exc)
        return out

    async def wait_idle(self, timeout: float = 30.0) -> bool:
        """Until nothing is waiting to be sent (tests, shutdown); True if reached."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.outbox is not None and self._cameras_sent:
                backlog = await asyncio.to_thread(self.outbox.backlog)
                if backlog == 0:
                    return True
            await asyncio.sleep(0.05)
        return False

    # ------------------------------------------------------------------ events

    def _camera_messages(self) -> list[EventMessage]:
        out: list[EventMessage] = []
        for cid in sorted(self.context.services):
            camera = self.context.camera(cid)
            out.append(convert.camera_message(camera, self.timezone, self.started_at))
        return out

    async def _events_loop(self) -> None:
        assert self.outbox is not None
        outbox = self.outbox
        size, delay = self.cfg.batch_size, 1.0
        headers = {"Authorization": f"Bearer {self.key}"}
        async with httpx.AsyncClient(base_url=self.base, headers=headers, timeout=30) as http:
            while not self._stopping.is_set():
                read = await asyncio.to_thread(outbox.read, size)
                messages = list(read.messages)
                cameras = not self._cameras_sent
                if cameras:  # every start: the cameras first (contract §4 order)
                    messages = self._camera_messages() + messages
                if not messages:
                    if read.last_seq is not None:  # only rows that no longer exist
                        await asyncio.to_thread(outbox.confirm, read.last_seq)
                        self.state["skipped"] += read.skipped
                        continue
                    self.state["events"] = "idle"
                    await self._sleep(self.cfg.poll_interval_s)
                    continue
                body = self._batch(messages)
                try:
                    status, result, retry_after = await self._post(http, body)
                except httpx.HTTPError as exc:
                    status, result, retry_after = None, None, None
                    self._error(f"events: {type(exc).__name__}: {exc}")
                if result is not None:
                    if read.last_seq is not None:
                        await asyncio.to_thread(outbox.confirm, read.last_seq)
                    self._cameras_sent = True
                    self._count(result, len(messages), read.skipped)
                    delay = 1.0
                    if self.state["batches"] % self.cfg.prune_every == 0:
                        await asyncio.to_thread(outbox.prune)
                    continue
                if status == 413:
                    size = max(1, size // 2)
                    continue
                if status in (400, 401, 409):
                    self.state["events"] = f"refused ({status})"
                    self.state["refusals"] += 1
                    await self._sleep(self.cfg.refused_retry_s)
                    continue
                self.state["events"] = "retrying"
                self.state["retries"] += 1
                await self._sleep(retry_after if retry_after is not None else delay)
                delay = min(delay * 2, self.cfg.max_backoff_s)

    def _batch(self, messages: list[EventMessage]) -> dict[str, Any]:
        return {
            "contract": CONTRACT_VERSION,
            "pipeline_id": self.cfg.pipeline_id,
            "batch_id": str(uuid.uuid4()),
            "sent_at": datetime.now(UTC).isoformat(),
            "messages": [json.loads(m.model_dump_json()) for m in messages],
        }

    async def _post(
        self, http: httpx.AsyncClient, body: dict[str, Any]
    ) -> tuple[int, BatchResult | None, float | None]:
        r = await http.post("/pipeline/v1/events", json=body)
        if r.status_code == 200:
            try:
                return 200, BatchResult.model_validate(r.json()), None
            except (ValueError, ValidationError) as exc:
                self._error(f"events: unreadable answer ({exc})")
                return 502, None, None
        self._error(f"events: HTTP {r.status_code} {r.text[:200]}")
        retry_after = None
        with contextlib.suppress(TypeError, ValueError):
            retry_after = float(r.headers.get("retry-after"))
        return r.status_code, None, retry_after

    def _count(self, result: BatchResult, sent: int, skipped: int) -> None:
        s = self.state
        s["events"] = "sending"
        s["batches"] += 1
        s["sent"] += sent
        s["stored"] += result.stored
        s["duplicates"] += result.duplicates
        s["rejected"] += len(result.rejected)
        s["skipped"] += skipped
        s["last_sent_at"] = datetime.now(UTC).isoformat()
        for r in result.rejected:
            logger.warning("bridge: server rejected %s (%s: %s)", r.id, r.code, r.message)

    def _error(self, message: str) -> None:
        self.state["last_error"] = message
        logger.warning("bridge: %s", message)

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stopping.wait(), seconds)

    # ------------------------------------------------------------------ link

    @property
    def ws_url(self) -> str:
        scheme = "wss" if self.base.startswith("https") else "ws"
        return scheme + self.base[self.base.index(":") :] + "/pipeline/v1/link"

    async def _link_loop(self) -> None:
        delay = 1.0
        while not self._stopping.is_set():
            try:
                await self._link_once()
                delay = 1.0
            except Refused as exc:
                self.state["link"] = f"refused ({exc})"
                self._error(f"link: {exc}")
                await self._sleep(self.cfg.refused_retry_s)
                continue
            except (OSError, ConnectionClosed, InvalidStatus, TimeoutError, ValidationError) as exc:
                self.state["link"] = "reconnecting"
                self._error(f"link: {type(exc).__name__}: {exc}")
            await self._sleep(delay)
            delay = min(delay * 2, self.cfg.link_max_backoff_s)

    async def _link_once(self) -> None:
        headers = {"Authorization": f"Bearer {self.key}"}
        self.state["link"] = "connecting"
        try:
            ws = await connect(self.ws_url, additional_headers=headers, open_timeout=10)
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise Refused(f"HTTP {exc.response.status_code}") from None
            raise
        async with ws:
            cameras = [
                CameraInfo(
                    camera_id=cid,
                    name=self.context.camera(cid).name,
                    branch_id=self.context.camera(cid).branch_id,
                )
                for cid in sorted(self.context.services)
            ]
            hello = Hello(
                pipeline_id=self.cfg.pipeline_id,
                software_version=__version__,
                started_at=self.started_at,
                cameras=cameras,
            )
            await ws.send(hello.model_dump_json())
            try:
                welcome = Welcome.model_validate_json(await asyncio.wait_for(ws.recv(), 10))
            except ConnectionClosed as exc:
                self._closed(exc)
                raise
            self.state["links"] += 1
            self.state["link"] = "connected"
            logger.info("bridge: link connected (server contract %s)", welcome.contract)
            receiver = asyncio.create_task(self._receive(ws))
            try:
                await self._send_live(ws)
            except ConnectionClosed as exc:
                self._closed(exc)
                raise
            finally:
                receiver.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await receiver

    @staticmethod
    def _closed(exc: ConnectionClosed) -> None:
        code = exc.rcvd.code if exc.rcvd is not None else None
        reasons = {
            CLOSE_UNAUTHORIZED: "unauthorised (4401)",
            CLOSE_UNSUPPORTED_CONTRACT: "unsupported contract (4409)",
            CLOSE_REPLACED: "replaced by another connection (4410)",
        }
        if code in reasons:
            raise Refused(reasons[code]) from None

    async def _send_live(self, ws: ClientConnection) -> None:
        seq, last_key, last_sent = 0, None, 0.0
        while not self._stopping.is_set():
            state = occupancy_now(self.context)
            key = change_key(state)
            kind: LiveKind | None = None
            if seq == 0:
                kind = "snapshot"
            elif key != last_key:
                kind = "update"
            elif time.monotonic() - last_sent >= self.cfg.heartbeat_s:
                kind = "heartbeat"
            if kind is not None:
                seq += 1
                changed = (
                    [cid for cid, v in key.items() if last_key is None or last_key.get(cid) != v]
                    if kind == "update"
                    else []
                )
                message = LiveMessage(
                    type=kind,
                    seq=seq,
                    changed=changed,
                    time=state.time,
                    totals=state.totals,
                    cameras=state.cameras,
                )
                await ws.send(Live(state=message).model_dump_json())
                self.state["live_sent"] += 1
                last_key, last_sent = key, time.monotonic()
            await self._sleep(self.cfg.live_interval_s)
        await ws.close(1001)

    async def _receive(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("type") == "command":
                await ws.send(self.answer(data).model_dump_json())

    # ------------------------------------------------------------------ commands

    def answer(self, data: dict[str, Any]) -> CommandResult:
        """Carry out a command at most once per ``command_id`` (contract §8)."""
        cid = str(data.get("command_id", ""))
        if cid in self._answers:
            return self._answers[cid]
        try:
            command = Command.model_validate(data)
        except ValidationError as exc:
            return CommandResult(
                command_id=cid, status="refused", code="invalid_command", message=str(exc)[:200]
            )
        result = self._carry_out(command)
        self._answers[cid] = result
        self.state["commands"] += 1
        return result

    def _carry_out(self, c: Command) -> CommandResult:
        if c.expires_at is not None and datetime.now(UTC) > c.expires_at:
            return CommandResult(
                command_id=c.command_id,
                status="refused",
                code="expired",
                message="The command arrived after expires_at",
            )
        if c.name == "status":
            cameras = []
            for cid in sorted(self.context.services):
                if c.camera_id not in (None, cid):
                    continue
                service = self.context.services[cid]
                cameras.append(
                    {
                        "camera_id": cid,
                        "status": "live" if service.live_state() else "starting",
                        "camera_status": service.health().get("camera_status"),
                        "layout_hash": self.context.layout_hash(cid),
                        "processing_fps": self.context.camera(cid).processing_fps,
                    }
                )
            if c.camera_id is not None and not cameras:
                return CommandResult(
                    command_id=c.command_id,
                    status="refused",
                    code="unknown_camera",
                    message=f"No camera {c.camera_id!r}",
                )
            return CommandResult(
                command_id=c.command_id, status="done", result={"cameras": cameras}
            )
        return CommandResult(
            command_id=c.command_id,
            status="refused",
            code="not_available",
            message=f"{c.name!r} arrives with Module 3.10",
        )
