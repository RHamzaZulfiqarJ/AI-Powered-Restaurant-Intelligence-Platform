"""A reference implementation of the server side of the contract (Module 3.8).

In-memory and small on purpose: it shows each server rule of
``docs/pipeline_contract.md`` in code, and it is what the simulator and the checker
are tested against. It is **not** the production server (that is the ASP.NET Core
application); nothing here is persisted.

``faults`` plants specific mistakes (for testing that ``check_contract`` finds them):

* ``no_auth`` — accepts any key;
* ``no_dedup`` — stores a resent append-only message again;
* ``accept_stale`` — replaces an upsert with an older revision;
* ``reject_batch_on_unknown_type`` — answers 400 instead of rejecting one message;
* ``ignore_contract_version`` — accepts major version 2;
* ``no_size_limit`` — accepts more than 500 messages;
* ``keep_old_link`` — does not close the older of two links of one pipeline;
* ``accept_bad_hello`` — answers ``welcome`` to an unsupported contract version.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError

from restaurant_ai.api.models import LiveMessage
from restaurant_ai.contract.v1 import (
    APPEND_ONLY,
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    CLOSE_UNSUPPORTED_CONTRACT,
    CONTRACT_VERSION,
    MAJOR,
    UPSERT,
    BatchResult,
    Command,
    CommandResult,
    EventMessage,
    Hello,
    Rejected,
    Welcome,
)

EVENT: TypeAdapter[Any] = TypeAdapter(EventMessage)
MAX_BATCH = 500
HELLO_TIMEOUT_S = 5.0
KEYS = {  # natural key of each upsert type
    "camera": ("camera_id",),
    "run": ("run_id",),
    "session": ("camera_id", "table_id", "started_at"),
    "hourly_metrics": ("camera_id", "table_id", "hour"),
}
FAULTS = frozenset(
    {
        "no_auth",
        "no_dedup",
        "accept_stale",
        "reject_batch_on_unknown_type",
        "ignore_contract_version",
        "no_size_limit",
        "keep_old_link",
        "accept_bad_hello",
    }
)


def major(version: object) -> int | None:
    try:
        return int(str(version).split(".", 1)[0])
    except ValueError:
        return None


@dataclass
class PipelineStore:
    """What the server keeps per pipeline."""

    appended: dict[str, Any] = field(default_factory=dict)  # id -> message
    upserts: dict[tuple[Any, ...], Any] = field(default_factory=dict)  # (type, *key) -> message
    live: LiveMessage | None = None
    live_count: int = 0
    hellos: int = 0
    batches: int = 0


class ReferenceServer:
    def __init__(self, keys: dict[str, str], *, faults: Iterable[str] = frozenset()) -> None:
        """``keys``: pipeline key → pipeline id."""
        unknown = set(faults) - FAULTS
        if unknown:
            raise ValueError(f"unknown faults: {sorted(unknown)}")
        self.keys, self.faults = dict(keys), frozenset(faults)
        self.stores: dict[str, PipelineStore] = {}
        self.links: dict[str, WebSocket] = {}
        self._results: dict[str, asyncio.Future[CommandResult]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.unavailable = 0  # answer 503 to this many more event batches (retry tests)
        self.app = self._build()

    def store(self, pipeline_id: str) -> PipelineStore:
        return self.stores.setdefault(pipeline_id, PipelineStore())

    def _pipeline(self, authorization: str | None) -> str | None:
        if "no_auth" in self.faults:
            return "*"
        if not authorization or not authorization.startswith("Bearer "):
            return None
        return self.keys.get(authorization.removeprefix("Bearer ").strip())

    # ------------------------------------------------------------------ events

    def accept(self, pipeline_id: str, raw: list[Any]) -> BatchResult | JSONResponse:
        store = self.store(pipeline_id)
        stored = duplicates = 0
        rejected: list[Rejected] = []
        for item in raw:
            mid = str(item.get("id", "")) if isinstance(item, dict) else ""
            kind = item.get("type") if isinstance(item, dict) else None
            if kind not in APPEND_ONLY and kind not in UPSERT:
                if "reject_batch_on_unknown_type" in self.faults:
                    return _error(400, "invalid", f"unknown message type {kind!r}")
                rejected.append(Rejected(id=mid, code="unknown_type", message=f"{kind!r}"))
                continue
            try:
                message = EVENT.validate_python(item)
            except ValidationError as exc:
                rejected.append(Rejected(id=mid, code="invalid", message=str(exc)[:200]))
                continue
            if message.type in APPEND_ONLY:
                if message.id in store.appended and "no_dedup" not in self.faults:
                    duplicates += 1
                else:
                    store.appended[message.id] = message
                    stored += 1
            else:
                key = (message.type, *(str(getattr(message, k)) for k in KEYS[message.type]))
                old = store.upserts.get(key)
                newer = old is None or _revision(message) > _revision(old)
                if newer or "accept_stale" in self.faults:
                    store.upserts[key] = message
                    stored += 1
                else:
                    duplicates += 1
        store.batches += 1
        return BatchResult(stored=stored, duplicates=duplicates, rejected=rejected)

    # ------------------------------------------------------------------ commands

    async def send_command(
        self, pipeline_id: str, command: Command, timeout: float = 30.0
    ) -> CommandResult:
        """Send a command over the pipeline's link and wait for its result."""
        ws = self.links.get(pipeline_id)
        if ws is None:
            raise LookupError(f"pipeline {pipeline_id!r} has no link")
        future: asyncio.Future[CommandResult] = asyncio.get_running_loop().create_future()
        self._results[command.command_id] = future
        await ws.send_text(command.model_dump_json())
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self._results.pop(command.command_id, None)

    def command(self, pipeline_id: str, command: Command, timeout: float = 30.0) -> CommandResult:
        """``send_command`` from another thread (tests, scripts)."""
        assert self.loop is not None, "server not running"
        future = asyncio.run_coroutine_threadsafe(
            self.send_command(pipeline_id, command, timeout), self.loop
        )
        return future.result(timeout + 5)

    # ------------------------------------------------------------------ app

    def _build(self) -> FastAPI:
        app = FastAPI(title="Pipeline contract reference server", version=CONTRACT_VERSION)

        @app.post("/pipeline/v1/events", response_model=None)
        async def events(request: Request) -> Any:
            self.loop = asyncio.get_running_loop()
            if self.unavailable > 0:
                self.unavailable -= 1
                return JSONResponse(
                    {"error": {"code": "unavailable", "message": "Try again"}},
                    status_code=503,
                    headers={"Retry-After": "0"},
                )
            pipeline = self._pipeline(request.headers.get("authorization"))
            if pipeline is None:
                return _error(401, "unauthorized", "Unknown or missing pipeline key")
            try:
                body = json.loads(await request.body())
            except ValueError:
                return _error(400, "invalid", "Body is not JSON")
            if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
                return _error(400, "invalid", "Not an EventBatch")
            if (
                major(body.get("contract")) != MAJOR
                and "ignore_contract_version" not in self.faults
            ):
                return _error(409, "unsupported_contract", f"Contract {body.get('contract')!r}")
            if pipeline != "*" and body.get("pipeline_id") != pipeline:
                return _error(401, "unauthorized", "pipeline_id does not match the key")
            if len(body["messages"]) > MAX_BATCH and "no_size_limit" not in self.faults:
                return _error(413, "too_large", f"At most {MAX_BATCH} messages per batch")
            result = self.accept(str(body.get("pipeline_id")), body["messages"])
            return result

        # test helpers (not part of the contract): send a command, see what arrived
        @app.post("/reference/{pipeline_id}/command", response_model=None)
        async def command(pipeline_id: str, body: Command) -> Any:
            try:
                return await self.send_command(pipeline_id, body, timeout=60)
            except LookupError as exc:
                return _error(409, "no_link", str(exc))
            except TimeoutError:
                return _error(504, "timeout", "No answer within 60 s")

        @app.get("/reference/{pipeline_id}")
        async def summary(pipeline_id: str) -> dict[str, Any]:
            store = self.store(pipeline_id)
            kinds: dict[str, int] = {}
            for m in [*store.appended.values(), *store.upserts.values()]:
                kinds[m.type] = kinds.get(m.type, 0) + 1
            return {
                "linked": pipeline_id in self.links,
                "messages": kinds,
                "batches": store.batches,
                "hellos": store.hellos,
                "live_messages": store.live_count,
                "live": None if store.live is None else store.live.model_dump(mode="json"),
            }

        @app.websocket("/pipeline/v1/link")
        async def link(ws: WebSocket) -> None:
            self.loop = asyncio.get_running_loop()
            pipeline = self._pipeline(ws.headers.get("authorization"))
            await ws.accept()
            if pipeline is None:
                await ws.close(CLOSE_UNAUTHORIZED)
                return
            try:
                raw = await asyncio.wait_for(ws.receive_text(), HELLO_TIMEOUT_S)
                hello = Hello.model_validate_json(raw)
            except (TimeoutError, ValidationError, WebSocketDisconnect):
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await ws.close(1008)
                return
            if major(hello.contract) != MAJOR and "accept_bad_hello" not in self.faults:
                await ws.close(CLOSE_UNSUPPORTED_CONTRACT)
                return
            if pipeline != "*" and hello.pipeline_id != pipeline:
                await ws.close(CLOSE_UNAUTHORIZED)
                return
            pid = hello.pipeline_id
            old = self.links.get(pid)
            self.links[pid] = ws
            if old is not None and "keep_old_link" not in self.faults:
                with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                    await old.close(CLOSE_REPLACED)
            store = self.store(pid)
            store.hellos += 1
            welcome = Welcome(contract=CONTRACT_VERSION, server_time=datetime.now(UTC))
            await ws.send_text(welcome.model_dump_json())
            try:
                while True:
                    data = json.loads(await ws.receive_text())
                    kind = data.get("type") if isinstance(data, dict) else None
                    if kind == "live":
                        store.live = LiveMessage.model_validate(data["state"])
                        store.live_count += 1
                    elif kind == "command_result":
                        result = CommandResult.model_validate(data)
                        future = self._results.get(result.command_id)
                        if future is not None and not future.done():
                            future.set_result(result)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                if self.links.get(pid) is ws:
                    del self.links[pid]

        return app


def _revision(message: Any) -> datetime:
    value: datetime = message.revision
    return value


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@contextlib.contextmanager
def running(app: FastAPI, host: str = "127.0.0.1", port: int = 0) -> Iterator[str]:
    """Serve ``app`` with uvicorn in a background thread; yields its base URL."""
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("server did not start")
        time.sleep(0.02)
    sock = server.servers[0].sockets[0]
    bound = sock.getsockname()[1]
    try:
        yield f"http://{host}:{bound}"
    finally:
        server.should_exit = True
        thread.join(10)
