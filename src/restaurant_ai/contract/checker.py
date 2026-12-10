"""Contract checks against a server (Module 3.8; ``scripts/contract/check_contract.py``).

Probes the server side of ``docs/pipeline_contract.md`` the way a pipeline would and
reports, per check, whether the server answered as the contract requires. Every run
uses a new random camera id, so the checks can be repeated against the same server;
they add a handful of messages to its database (camera ``check-…``).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection, connect

from restaurant_ai.contract.export import T0, examples
from restaurant_ai.contract.v1 import (
    CLOSE_REPLACED,
    CLOSE_UNAUTHORIZED,
    CLOSE_UNSUPPORTED_CONTRACT,
    CONTRACT_VERSION,
    BatchResult,
    CameraInfo,
    CommandResult,
    EventBatch,
    Hello,
    Live,
    Welcome,
)


@dataclass
class CheckResult:
    id: str
    name: str
    ok: bool | None  # None: skipped
    detail: str
    required: bool = True


class CheckError(Exception):
    pass


def expect(condition: bool, detail: str) -> None:
    if not condition:
        raise CheckError(detail)


def _close_code(exc: ConnectionClosed) -> int | None:
    return exc.rcvd.code if exc.rcvd is not None else None


class ContractChecker:
    def __init__(
        self,
        base_url: str,
        key: str,
        pipeline_id: str,
        *,
        timeout: float = 10.0,
        wait_command_s: float = 0.0,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.key, self.pipeline_id = key, pipeline_id
        self.timeout, self.wait_command_s = timeout, wait_command_s
        self.camera = f"check-{uuid.uuid4().hex[:8]}"
        self.http = httpx.Client(base_url=self.base, timeout=timeout)

    # ------------------------------------------------------------------ helpers

    @property
    def ws_url(self) -> str:
        return (
            "wss" + self.base[5:] if self.base.startswith("https") else "ws" + self.base[4:]
        ) + "/pipeline/v1/link"

    def headers(self, key: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key if key is None else key}"}

    def messages(self, *, revision: datetime | None = None) -> list[dict[str, Any]]:
        """One message of each kind for this run's camera (fresh ids)."""
        batch = examples()["event-batch.json"]
        assert isinstance(batch, EventBatch)
        out = []
        for m in batch.messages:
            data = json.loads(m.model_dump_json())
            data["camera_id"] = self.camera
            data["id"] = str(uuid.uuid4())
            if "run_id" in data:  # unique per check run, as a real pipeline's runs are
                data["run_id"] = f"{self.camera}-run"
            if "layout" in data:
                data["layout"]["camera_id"] = self.camera
            out.append(data)
        return out

    def batch(self, messages: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
        body = {
            "contract": CONTRACT_VERSION,
            "pipeline_id": self.pipeline_id,
            "batch_id": str(uuid.uuid4()),
            "sent_at": datetime.now(UTC).isoformat(),
            "messages": messages,
        }
        return body | overrides

    def post(self, body: Any, key: str | None = None, raw: bytes | None = None) -> httpx.Response:
        headers = self.headers(key) | {"Content-Type": "application/json"}
        content = raw if raw is not None else json.dumps(body).encode()
        return self.http.post("/pipeline/v1/events", content=content, headers=headers)

    def result(self, response: httpx.Response) -> BatchResult:
        expect(response.status_code == 200, f"HTTP {response.status_code}: {response.text[:200]}")
        return BatchResult.model_validate(response.json())

    def link(self, key: str | None = None) -> ClientConnection:
        return connect(self.ws_url, additional_headers=self.headers(key), open_timeout=self.timeout)

    def hello(self, ws: ClientConnection, contract: str = CONTRACT_VERSION) -> None:
        info = CameraInfo(camera_id=self.camera, name="contract check", branch_id="check")
        hello = Hello(
            contract=contract,
            pipeline_id=self.pipeline_id,
            software_version="check",
            started_at=datetime.now(UTC),
            cameras=[info],
        )
        ws.send(hello.model_dump_json())

    def welcome(self, ws: ClientConnection) -> Welcome:
        try:
            data = json.loads(ws.recv(timeout=5))
        except TimeoutError:
            raise CheckError("no welcome within 5 s") from None
        except ConnectionClosed as exc:
            raise CheckError(f"closed ({_close_code(exc)}) instead of welcome") from None
        expect(data.get("type") == "welcome", f"expected welcome, got {data.get('type')!r}")
        welcome = Welcome.model_validate(data)
        expect(welcome.contract.split(".")[0] == "1", f"welcome contract {welcome.contract!r}")
        return welcome

    def closed_with(self, ws: ClientConnection, seconds: float = 5.0) -> int | None:
        """The close code the server sends within ``seconds`` (None: still open)."""
        try:
            while True:
                ws.recv(timeout=seconds)
        except TimeoutError:
            return None
        except ConnectionClosed as exc:
            return _close_code(exc)

    # ------------------------------------------------------------------ checks

    def check_wrong_key(self) -> str:
        r = self.post(self.batch(self.messages()[-1:]), key="wrong-" + uuid.uuid4().hex)
        expect(r.status_code == 401, f"expected 401, got {r.status_code}")
        return "401"

    def check_foreign_pipeline(self) -> str:
        r = self.post(self.batch(self.messages()[-1:], pipeline_id=f"other-{uuid.uuid4().hex[:6]}"))
        expect(r.status_code == 401, f"expected 401, got {r.status_code}")
        return "401"

    def check_store_and_resend(self) -> str:
        messages = self.messages()
        body = self.batch(messages)
        first = self.result(self.post(body))
        expect(not first.rejected, f"rejected: {[r.code for r in first.rejected]}")
        expect(
            first.stored == len(messages) and first.duplicates == 0,
            f"stored {first.stored}, duplicates {first.duplicates} (expected {len(messages)}, 0)",
        )
        again = self.result(self.post(body))  # the same batch, as after a lost answer
        expect(
            again.stored == 0 and again.duplicates == len(messages),
            f"resend: stored {again.stored}, duplicates {again.duplicates} "
            f"(expected 0, {len(messages)})",
        )
        return f"{first.stored} stored, then {again.duplicates} duplicates"

    def check_revisions(self) -> str:
        session = next(m for m in self.messages() if m["type"] == "session")
        session["table_id"] = "R1"  # a record of its own, not the one check E03 stored
        base = datetime.fromisoformat(session["revision"])

        def rev(minutes: int) -> dict[str, Any]:
            moment = (base + timedelta(minutes=minutes)).isoformat()
            return session | {"id": str(uuid.uuid4()), "revision": moment}

        newest = self.result(self.post(self.batch([rev(0)])))
        newer = self.result(self.post(self.batch([rev(10)])))
        older = self.result(self.post(self.batch([rev(5)])))
        expect(newest.stored == 1, f"first revision: stored {newest.stored}")
        expect(newer.stored == 1, f"newer revision: stored {newer.stored} (expected 1)")
        expect(
            older.stored == 0 and older.duplicates == 1,
            f"older revision after a newer one: stored {older.stored}, duplicates "
            f"{older.duplicates} (expected 0, 1)",
        )
        return "newer replaced, older ignored"

    def check_unknown_type(self) -> str:
        good = self.messages()[-1]  # camera_health
        unknown = {"type": "coffee_order", "id": str(uuid.uuid4()), "camera_id": self.camera}
        r = self.post(self.batch([good, unknown]))
        expect(
            r.status_code == 200,
            f"HTTP {r.status_code}: one unknown message must not fail the batch",
        )
        result = self.result(r)
        codes = {x.id: x.code for x in result.rejected}
        expect(codes == {unknown["id"]: "unknown_type"}, f"rejected {codes}")
        expect(result.stored == 1, f"the valid message: stored {result.stored}")
        return "rejected individually (unknown_type)"

    def check_invalid_message(self) -> str:
        bad = next(m for m in self.messages() if m["type"] == "state_change") | {
            "to_state": "dancing"
        }
        r = self.post(self.batch([bad]))
        if r.status_code == 400:
            return "400 for the batch (allowed)"
        result = self.result(r)
        expect([x.id for x in result.rejected] == [bad["id"]], f"rejected {result.rejected}")
        return f"rejected individually ({result.rejected[0].code})"

    def check_contract_version(self) -> str:
        r = self.post(self.batch(self.messages()[-1:], contract="2.0"))
        expect(r.status_code == 409, f"expected 409, got {r.status_code}")
        return "409"

    def check_not_json(self) -> str:
        r = self.post(None, raw=b"{this is not json")
        expect(r.status_code == 400, f"expected 400, got {r.status_code}")
        return "400"

    def check_too_large(self) -> str:
        health = self.messages()[-1]
        many = [health | {"id": str(uuid.uuid4())} for _ in range(501)]
        r = self.post(self.batch(many))
        expect(r.status_code == 413, f"expected 413, got {r.status_code}")
        return "413"

    def check_link_wrong_key(self) -> str:
        try:
            ws = self.link(key="wrong-" + uuid.uuid4().hex)
        except InvalidStatus as exc:
            status = exc.response.status_code
            expect(status in (401, 403), f"handshake refused with HTTP {status}")
            return f"handshake refused (HTTP {status})"
        with ws:
            try:
                self.hello(ws)
            except ConnectionClosed as exc:  # closed right after the handshake: also correct
                code = _close_code(exc)
            else:
                code = self.closed_with(ws)
            expect(code == CLOSE_UNAUTHORIZED, f"expected close {CLOSE_UNAUTHORIZED}, got {code}")
        return f"closed {CLOSE_UNAUTHORIZED}"

    def check_hello_welcome_live(self) -> str:
        with self.link() as ws:
            self.hello(ws)
            welcome = self.welcome(ws)
            live = examples()["link-live.json"]
            assert isinstance(live, Live)
            ws.send(live.model_dump_json())
            heartbeat = live.state.model_copy(update={"type": "heartbeat", "seq": 2})
            ws.send(Live(state=heartbeat).model_dump_json())
            code = self.closed_with(ws, 2.0)
            expect(code is None, f"closed ({code}) after live messages")
        return f"welcome (contract {welcome.contract}); live accepted"

    def check_hello_unsupported(self) -> str:
        with self.link() as ws:
            self.hello(ws, contract="2.0")
            code = self.closed_with(ws)
            expect(
                code == CLOSE_UNSUPPORTED_CONTRACT,
                f"expected close {CLOSE_UNSUPPORTED_CONTRACT}, got {code}",
            )
        return f"closed {CLOSE_UNSUPPORTED_CONTRACT}"

    def check_link_replaced(self) -> str:
        with self.link() as first:
            self.hello(first)
            self.welcome(first)
            with self.link() as second:
                self.hello(second)
                self.welcome(second)
                code = self.closed_with(first)
                expect(
                    code == CLOSE_REPLACED,
                    f"older link: expected close {CLOSE_REPLACED}, got {code}",
                )
        return f"older link closed {CLOSE_REPLACED}"

    def check_command(self) -> str:
        with self.link() as ws:
            self.hello(ws)
            self.welcome(ws)
            try:
                data = json.loads(ws.recv(timeout=self.wait_command_s))
            except TimeoutError:
                raise CheckError(f"no command within {self.wait_command_s:.0f} s") from None
            expect(data.get("type") == "command", f"got {data.get('type')!r}")
            result = CommandResult(
                command_id=str(data["command_id"]),
                status="refused",
                code="check",
                message="answered by check_contract",
            )
            ws.send(result.model_dump_json())
            self.closed_with(ws, 1.0)
        return f"command {data.get('name')!r} received and answered"

    def run(self, progress: Callable[[CheckResult], None] | None = None) -> list[CheckResult]:
        e, link = "Events:", "Link:"
        checks: list[tuple[str, str, Callable[[], str], bool]] = [
            ("E01", f"{e} wrong key refused", self.check_wrong_key, True),
            ("E02", f"{e} pipeline_id must match the key", self.check_foreign_pipeline, True),
            (
                "E03",
                f"{e} stored once; resent batch all duplicates",
                self.check_store_and_resend,
                True,
            ),
            ("E04", f"{e} newer revision replaces, older ignored", self.check_revisions, True),
            ("E05", f"{e} unknown type rejected alone", self.check_unknown_type, True),
            ("E06", f"{e} invalid message rejected", self.check_invalid_message, True),
            ("E07", f"{e} unsupported contract version -> 409", self.check_contract_version, True),
            ("E08", f"{e} body that is not JSON -> 400", self.check_not_json, True),
            ("E09", f"{e} more than 500 messages -> 413", self.check_too_large, True),
            ("L01", f"{link} wrong key refused", self.check_link_wrong_key, True),
            ("L02", f"{link} hello -> welcome; live accepted", self.check_hello_welcome_live, True),
            ("L03", f"{link} unsupported contract -> 4409", self.check_hello_unsupported, True),
            (
                "L04",
                f"{link} second link replaces the first (4410)",
                self.check_link_replaced,
                True,
            ),
            ("L05", f"{link} a command arrives and is answered", self.check_command, False),
        ]
        results = []
        for cid, name, fn, required in checks:
            if cid == "L05" and self.wait_command_s <= 0:
                res = CheckResult(cid, name, None, "skipped (use --wait-command)", required)
            else:
                try:
                    res = CheckResult(cid, name, True, fn(), required)
                except CheckError as exc:
                    res = CheckResult(cid, name, False, str(exc), required)
                except (httpx.HTTPError, OSError, ConnectionClosed, InvalidStatus) as exc:
                    res = CheckResult(cid, name, False, f"{type(exc).__name__}: {exc}", required)
            results.append(res)
            if progress is not None:
                progress(res)
        self.http.close()
        return results


def passed(results: list[CheckResult]) -> bool:
    return all(r.ok is not False for r in results if r.required)


def as_json(results: list[CheckResult], base_url: str) -> dict[str, Any]:
    return {
        "server": base_url,
        "checked_at": datetime.now(UTC).isoformat(),
        "contract": CONTRACT_VERSION,
        "passed": passed(results),
        "checks": [asdict(r) for r in results],
    }


__all__ = ["T0", "CheckResult", "ContractChecker", "as_json", "passed"]
