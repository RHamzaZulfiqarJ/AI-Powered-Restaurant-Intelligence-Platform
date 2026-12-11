"""A simulated pipeline (Module 3.8; ``scripts/contract/simulate_pipeline.py``).

Plays a ``Recording`` against a server exactly as a pipeline would, following
``docs/pipeline_contract.md``:

* **events** — sent in time order, in batches, to ``POST /pipeline/v1/events``; a batch
  that fails is sent again unchanged, with backoff; nothing is skipped;
* **link** — ``hello`` → ``welcome``, a ``live`` snapshot, an update at every recorded
  change and a heartbeat every 5 s; reconnects with backoff when the link drops;
* **commands** — answered like a pipeline (layout override, reset, reference
  picture, camera start/stop, status), at most once per ``command_id``.

Scenarios (``SCENARIOS``) add the situations a server must handle; the report says
whether the server answered each one as the contract requires.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import cv2
import httpx
import numpy as np
from pydantic import ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from restaurant_ai import __version__
from restaurant_ai.api.models import CameraOccupancy, LiveMessage, Totals
from restaurant_ai.camera import address
from restaurant_ai.contract import convert
from restaurant_ai.contract.recording import Entry, Recording
from restaurant_ai.contract.v1 import (
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    CLOSE_UNSUPPORTED_CONTRACT,
    CONTRACT_VERSION,
    BatchResult,
    Command,
    CommandResult,
    Hello,
    Live,
    Welcome,
)
from restaurant_ai.table_mapping.model import CameraLayout

logger = logging.getLogger(__name__)

SCENARIOS = {
    "normal": "The recording as it happened",
    "duplicates": "Every batch sent twice (as after a lost answer): the second is all duplicates",
    "reverse": "At the end, everything again newest first: all duplicates, newest revisions kept",
    "outage": "No connection from 30 % to 50 % of the recording, then the backlog is caught up",
    "offline": "The camera reconnects from 30 % to 50 % of the recording (status and health)",
    "invalid": "One message of an unknown type in the first batch: rejected alone",
}
LiveKind = Literal["snapshot", "update", "heartbeat"]
WINDOW = (0.3, 0.5)  # outage / offline, as fractions of the recording


NETWORK_ID = "ipcam"  # the simulated network camera (SimulatorConfig.network_camera)
NETWORK_URL = "rtsp://sim:not-a-password@192.168.1.23:554/stream1"


@dataclass
class SimulatorConfig:
    base_url: str
    key: str
    pipeline_id: str
    speed: float = 1.0  # recording seconds per real second
    scenario: str = "normal"
    batch_size: int = 100
    heartbeat_s: float = 5.0
    max_backoff_s: float = 30.0
    linger_s: float = 0.0  # keep the link open this long after the end (for commands)
    # 3.17: also report a stopped network camera "ipcam" whose address can be changed
    # (camera_sources / set_camera_address); 192.0.2.x addresses give no picture
    network_camera: bool = False


@dataclass
class Report:
    scenario: str
    batches: int = 0
    messages: int = 0
    stored: int = 0
    duplicates: int = 0
    rejected: list[dict[str, str]] = field(default_factory=list)
    retries: int = 0
    resent: int = 0  # messages sent again on purpose (scenarios)
    resent_duplicates: int = 0
    links: int = 0
    live: dict[str, int] = field(
        default_factory=lambda: {"snapshot": 0, "update": 0, "heartbeat": 0}
    )
    commands: dict[str, int] = field(default_factory=dict)
    fatal: str | None = None
    expectations: list[dict[str, Any]] = field(default_factory=list)

    def expect(self, what: str, ok: bool, detail: str) -> None:
        self.expectations.append({"expectation": what, "ok": ok, "detail": detail})

    @property
    def ok(self) -> bool:
        return self.fatal is None and all(e["ok"] for e in self.expectations)


class FatalError(Exception):
    """The server refused us for good (key, contract version): stop."""


class Simulator:
    def __init__(
        self,
        recording: Recording,
        config: SimulatorConfig,
        *,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        if config.scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {config.scenario!r}; one of {sorted(SCENARIOS)}")
        self.cfg = config
        self.progress = progress or (lambda message: logger.info(message))
        self.recording = _apply_scenario(recording, config.scenario)
        self.duration = recording.header.duration_s
        self.report = Report(config.scenario)
        self.events = [e for e in self.recording.entries if e.event is not None]
        self.lives = [e for e in self.recording.entries if e.live is not None]
        self.extra: list[dict[str, Any]] = []  # events made while running (layout overrides)
        self.network_url = NETWORK_URL  # the simulated network camera's address (3.17)
        self.sent_upto = 0
        self.events_done = asyncio.Event()
        self.finished = asyncio.Event()
        self._started = 0.0
        # simulated pipeline state for commands
        cams = recording.header.cameras
        self.camera_status = {c.camera_id: "connected" for c in cams}
        self.overrides: dict[str, CameraLayout] = {}
        self.answers: dict[str, CommandResult] = {}
        self.live_dirty = asyncio.Event()

    # ------------------------------------------------------------------ time

    def now(self) -> float:
        """Recording seconds since the start."""
        return (time.monotonic() - self._started) * self.cfg.speed

    def pipeline_time(self) -> datetime:
        return self.recording.header.start + timedelta(seconds=min(self.now(), self.duration))

    def in_outage(self) -> bool:
        if self.cfg.scenario != "outage":
            return False
        t = self.now() / max(self.duration, 1e-9)
        return WINDOW[0] <= t < WINDOW[1]

    async def run(self) -> Report:
        self._started = time.monotonic()
        headers = {"Authorization": f"Bearer {self.cfg.key}"}
        async with httpx.AsyncClient(
            base_url=self.cfg.base_url, headers=headers, timeout=30
        ) as http:
            link = asyncio.create_task(self._link_loop())
            try:
                await self._send_events(http)
                if self.report.fatal is None and self.cfg.scenario == "reverse":
                    await self._resend_reversed(http)
                remaining = self.duration - self.now()
                if remaining > 0:
                    await asyncio.sleep(remaining / self.cfg.speed)
                await asyncio.sleep(self.cfg.linger_s)
            except FatalError as exc:
                self.report.fatal = str(exc)
            finally:
                self.finished.set()
                link.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await link
        self._judge()
        return self.report

    # ------------------------------------------------------------------ events

    def _due(self) -> list[dict[str, Any]]:
        now = self.now()
        return [_dump(e) for e in self.events[self.sent_upto :] if e.t <= now]

    async def _send_events(self, http: httpx.AsyncClient) -> None:
        size = self.cfg.batch_size
        first = True
        while self.sent_upto < len(self.events) or self.extra:
            if self.in_outage():
                await asyncio.sleep(0.05)
                continue
            due = self.extra[:size] if self.extra else self._due()[:size]
            if not due:
                await asyncio.sleep(0.05)
                continue
            from_extra = bool(self.extra)
            messages = list(due)
            injected: str | None = None
            if first and self.cfg.scenario == "invalid":
                injected = str(uuid.uuid4())
                messages.append(
                    {
                        "type": "coffee_order",
                        "id": injected,
                        "camera_id": self.recording.header.cameras[0].camera_id,
                    }
                )
            first = False
            body = self._batch(messages)
            result, size = await self._post(http, body, size)
            if result is None:  # 413: smaller batches, nothing counted as sent
                continue
            if injected is not None:
                rejected = {r["id"]: r["code"] for r in self.report.rejected}
                self.report.expect(
                    "unknown message type rejected alone",
                    rejected.get(injected) == "unknown_type"
                    and result.stored + result.duplicates == len(due),
                    f"rejected {rejected}, stored {result.stored} of {len(due)}",
                )
            if self.cfg.scenario == "duplicates":
                again, _ = await self._post(http, body, size, count=False)
                if again is not None:
                    self.report.resent += len(due)
                    self.report.resent_duplicates += again.duplicates
            if from_extra:
                del self.extra[: len(due)]
            else:
                self.sent_upto += len(due)
        self.events_done.set()

    def _batch(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "contract": CONTRACT_VERSION,
            "pipeline_id": self.cfg.pipeline_id,
            "batch_id": str(uuid.uuid4()),
            "sent_at": datetime.now(UTC).isoformat(),
            "messages": messages,
        }

    async def _post(
        self, http: httpx.AsyncClient, body: dict[str, Any], size: int, *, count: bool = True
    ) -> tuple[BatchResult | None, int]:
        """Send until the server answers 200 (backoff on failures). Returns the result
        and the batch size to use from now on."""
        delay = 1.0
        while True:
            r: httpx.Response | None = None
            try:
                r = await http.post("/pipeline/v1/events", json=body)
            except httpx.HTTPError as exc:
                self.progress(f"events: {type(exc).__name__}; retry in {delay:.0f} s")
            status = None if r is None else r.status_code
            if r is not None and status == 200:
                result = BatchResult.model_validate(r.json())
                if count:
                    n = len(body["messages"])
                    self.report.batches += 1
                    self.report.messages += n
                    self.report.stored += result.stored
                    self.report.duplicates += result.duplicates
                    self.report.rejected += [x.model_dump() for x in result.rejected]
                return result, size
            if status in (400, 401, 409):
                detail = r.text[:200] if r is not None else ""
                raise FatalError(f"events refused: HTTP {status} {detail}")
            if status == 413:
                return None, max(1, size // 2)
            self.report.retries += 1
            wait = delay
            if r is not None and (after := r.headers.get("retry-after")):
                with contextlib.suppress(ValueError):
                    wait = float(after)
            await asyncio.sleep(wait)
            delay = min(delay * 2, self.cfg.max_backoff_s)

    async def _resend_reversed(self, http: httpx.AsyncClient) -> None:
        everything = [_dump(e) for e in reversed(self.events)]
        for i in range(0, len(everything), self.cfg.batch_size):
            chunk = everything[i : i + self.cfg.batch_size]
            result, _ = await self._post(http, self._batch(chunk), self.cfg.batch_size, count=False)
            if result is not None:
                self.report.resent += len(chunk)
                self.report.resent_duplicates += result.duplicates

    # ------------------------------------------------------------------ live link

    @property
    def ws_url(self) -> str:
        base = self.cfg.base_url.rstrip("/")
        scheme = "wss" if base.startswith("https") else "ws"
        return scheme + base[base.index(":") :] + "/pipeline/v1/link"

    async def _link_loop(self) -> None:
        delay = 1.0
        while not self.finished.is_set():
            if self.in_outage():
                await asyncio.sleep(0.05)
                continue
            try:
                await self._link_once()
                delay = 1.0
            except FatalError as exc:
                self.report.fatal = str(exc)
                return
            except (OSError, ConnectionClosed, InvalidStatus, TimeoutError) as exc:
                self.progress(f"link: {type(exc).__name__}: {exc}; reconnect in {delay:.0f} s")
            if self.finished.is_set():
                return
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.cfg.max_backoff_s)

    async def _link_once(self) -> None:
        headers = {"Authorization": f"Bearer {self.cfg.key}"}
        try:
            ws = await connect(self.ws_url, additional_headers=headers, open_timeout=10)
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise FatalError(f"link refused: HTTP {exc.response.status_code}") from None
            raise
        async with ws:
            hello = Hello(
                pipeline_id=self.cfg.pipeline_id,
                software_version=__version__,
                started_at=self.recording.header.start,
                cameras=self.recording.header.cameras,
            )
            await ws.send(hello.model_dump_json())
            try:
                welcome = Welcome.model_validate_json(await asyncio.wait_for(ws.recv(), 5))
            except ConnectionClosed as exc:
                self._closed(exc)
                raise
            self.report.links += 1
            self.progress(f"link: connected (server contract {welcome.contract})")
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

    def _closed(self, exc: ConnectionClosed) -> None:
        code = exc.rcvd.code if exc.rcvd is not None else None
        if code == CLOSE_UNAUTHORIZED:
            raise FatalError("link closed: unauthorised (4401)") from None
        if code == CLOSE_UNSUPPORTED_CONTRACT:
            raise FatalError("link closed: unsupported contract (4409)") from None
        if code == CLOSE_REPLACED:
            raise FatalError("link closed: replaced by another connection (4410)") from None

    def _current(self) -> CameraOccupancy | None:
        latest = None
        for e in self.lives:
            if e.t > self.now():
                break
            latest = e.live
        if latest is None:
            return None
        cid = latest.camera_id
        update: dict[str, Any] = {}
        if self.camera_status.get(cid) == "stopped":
            update["camera_status"] = "stopped"
        if cid in self.overrides:
            update |= {
                "layout_source": "hand-drawn",
                "layout_hash": self.overrides[cid].content_hash(),
            }
        return latest.model_copy(update=update) if update else latest

    async def _send_live(self, ws: ClientConnection) -> None:
        seq, last_key, last_sent = 0, None, 0.0
        while not self.finished.is_set():
            if self.in_outage():
                await ws.close(1001)
                return
            cam = self._current()
            if cam is not None:
                key = cam.model_dump_json(exclude={"timestamp"})
                kind: LiveKind | None = None
                if seq == 0:
                    kind = "snapshot"
                elif key != last_key:
                    kind = "update"
                elif time.monotonic() - last_sent >= self.cfg.heartbeat_s:
                    kind = "heartbeat"
                if kind is not None:
                    seq += 1
                    totals = cam.totals or Totals(tables=0, in_use=0, guests=0, unknown=0)
                    state = LiveMessage(
                        type=kind,
                        seq=seq,
                        changed=[cam.camera_id] if kind == "update" else [],
                        time=self.pipeline_time(),
                        totals=totals,
                        cameras=[cam],
                    )
                    await ws.send(Live(state=state).model_dump_json())
                    self.report.live[kind] += 1
                    last_key, last_sent = key, time.monotonic()
            self.live_dirty.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.live_dirty.wait(), 0.05)

    async def _receive(self, ws: ClientConnection) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("type") == "command":
                result = self.handle(data)
                await ws.send(result.model_dump_json())

    # ------------------------------------------------------------------ commands

    def handle(self, data: dict[str, Any]) -> CommandResult:
        """Carry out one command like a pipeline would (at most once per id)."""
        cid = str(data.get("command_id", ""))
        if cid in self.answers:
            return self.answers[cid]
        try:
            command = Command.model_validate(data)
        except ValidationError as exc:
            return CommandResult(
                command_id=cid, status="refused", code="invalid_command", message=str(exc)[:200]
            )
        result = self._carry_out(command)
        self.answers[cid] = result
        self.report.commands[command.name] = self.report.commands.get(command.name, 0) + 1
        self.live_dirty.set()
        return result

    def _network_cameras(self) -> list[dict[str, Any]]:
        if not self.cfg.network_camera:
            return []
        branch = self.recording.header.cameras[0].branch_id
        return [
            {
                "camera_id": NETWORK_ID,
                "name": "Phone camera",
                "branch_id": branch,
                "running": False,
                "camera_status": None,
                "address": address.shown(self.network_url).text,
                "scheme": "rtsp",
            }
        ]

    def _set_address(
        self,
        c: Command,
        done: Callable[..., CommandResult],
        refused: Callable[[str, str], CommandResult],
    ) -> CommandResult:
        typed = c.args.get("address")
        try:
            url = address.resolve(typed if isinstance(typed, str) else "", self.network_url)
        except address.AddressError as exc:
            return refused("invalid_address", str(exc))
        where = address.shown(url)
        if c.args.get("test", True) is not False and where.host.startswith("192.0.2."):
            return refused("no_picture", f"No picture from {where.text}.")
        self.network_url = url
        return done(address=where.text, restarted=False, started=False, camera_status=None)

    def _carry_out(self, c: Command) -> CommandResult:
        def done(**result: Any) -> CommandResult:
            return CommandResult(command_id=c.command_id, status="done", result=result)

        def refused(code: str, message: str) -> CommandResult:
            return CommandResult(
                command_id=c.command_id, status="refused", code=code, message=message
            )

        if c.expires_at is not None and datetime.now(UTC) > c.expires_at:
            return refused("expired", "The command arrived after expires_at")
        cams = {x.camera_id for x in self.recording.header.cameras}
        if c.name == "status":
            current = self._current()
            return done(
                cameras=[
                    {
                        "camera_id": cid,
                        "status": "live",
                        "camera_status": self.camera_status[cid],
                        "layout_hash": current.layout_hash
                        if current and current.camera_id == cid
                        else None,
                        "processing_fps": 3.0,
                    }
                    for cid in sorted(cams)
                    if c.camera_id in (None, cid)
                ]
            )
        if c.name == "camera_sources":
            return done(cameras=self._network_cameras())
        if c.name == "set_camera_address" and self.cfg.network_camera and c.camera_id == NETWORK_ID:
            return self._set_address(c, done, refused)
        if c.camera_id not in cams:
            return refused("unknown_camera", f"No camera {c.camera_id!r} on this pipeline")
        camera = c.camera_id
        assert camera is not None
        if c.name == "set_layout_override":
            try:
                layout = CameraLayout.model_validate(c.args.get("layout"))
            except ValidationError as exc:
                return refused("invalid_layout", str(exc)[:300])
            if layout.camera_id != camera:
                return refused("invalid_layout", f"layout is for {layout.camera_id!r}")
            self.overrides[camera] = layout
            at = self.pipeline_time()
            row = {
                "camera_id": camera,
                "hash": layout.content_hash(),
                "created_at": at.isoformat(),
                "content_json": layout.model_dump_json(),
            }
            self.extra.append(json.loads(convert.layout_version_message(row).model_dump_json()))
            return done(layout_hash=layout.content_hash())
        if c.name == "clear_layout_override":
            self.overrides.pop(camera, None)
            current = self._current()
            return done(layout_hash=current.layout_hash if current else None)
        if c.name == "reset_auto_layout":
            current = self._current()
            if current is not None and current.layout_source == "hand-drawn":
                return refused("not_automatic", "This camera uses a hand-drawn layout")
            return done(layout_hash=None)
        if c.name == "reference_picture":
            return done(**_picture(self.pipeline_time()))
        if c.name == "set_camera_address":
            return refused("not_network_camera", f"{camera} is not a network camera")
        if c.name in ("start_camera", "stop_camera"):
            self.camera_status[camera] = "connected" if c.name == "start_camera" else "stopped"
            return done(camera_status=self.camera_status[camera])
        return refused("unknown_command", c.name)

    # ------------------------------------------------------------------ verdict

    def _judge(self) -> None:
        r = self.report
        if r.fatal is not None:
            return
        expected = len(self.events)
        r.expect(
            "every recorded event delivered",
            r.messages >= expected,
            f"{r.messages} sent of {expected}",
        )
        if self.cfg.scenario in ("duplicates", "reverse"):
            r.expect(
                "messages sent again are all duplicates",
                r.resent_duplicates == r.resent,
                f"{r.resent_duplicates} duplicates of {r.resent} resent",
            )
        if self.cfg.scenario != "invalid":
            r.expect("nothing rejected", not r.rejected, f"{len(r.rejected)} rejected")
        r.expect(
            "link established",
            r.links >= (2 if self.cfg.scenario == "outage" else 1),
            f"{r.links} connection(s)",
        )


def _dump(entry: Entry) -> dict[str, Any]:
    assert entry.event is not None
    data: dict[str, Any] = json.loads(entry.event.model_dump_json())
    return data


def _apply_scenario(recording: Recording, scenario: str) -> Recording:
    if scenario != "offline":
        return recording
    start, end = (f * recording.header.duration_s for f in WINDOW)
    entries: list[Entry] = []
    for e in recording.entries:
        inside = start <= e.t < end
        if inside and e.live is not None:
            e = e.model_copy(
                update={"live": e.live.model_copy(update={"camera_status": "reconnecting"})}
            )
        elif inside and e.event is not None and e.event.type == "camera_health":
            e = e.model_copy(
                update={"event": e.event.model_copy(update={"status": "reconnecting", "fps": 0.0})}
            )
        entries.append(e)
    return recording.model_copy(update={"entries": entries})


def _picture(at: datetime) -> dict[str, Any]:
    """A synthetic reference picture: the simulator has no camera."""
    image = np.full((360, 640, 3), 90, np.uint8)
    cv2.putText(
        image, "SIMULATED PIPELINE", (110, 190), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (230, 230, 230), 2
    )
    ok, buf = cv2.imencode(".jpg", image)
    assert ok
    return {
        "jpeg_base64": base64.b64encode(buf.tobytes()).decode(),
        "width": 640,
        "height": 360,
        "captured_at": at.isoformat(),
    }


__all__ = ["SCENARIOS", "Report", "Simulator", "SimulatorConfig"]
