"""Module 3.6 — live push over a WebSocket (``/ws/live``).

The live state comes from fake services (the 3.3 history fixture's last state, then
changed by the tests), and once from a real ``CameraService`` on a synthetic video:
every message must carry exactly the pipeline's values and the REST endpoint's.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.api import create_app
from restaurant_ai.api.app import end_live_streams
from restaurant_ai.api.config import ApiConfig
from restaurant_ai.api.models import LiveMessage
from restaurant_ai.api.push import LivePush, change_key
from restaurant_ai.api.routes.occupancy import occupancy_now
from restaurant_ai.api.routes.push import _push
from restaurant_ai.camera.sources import build_source
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.live import FrameBuffer
from restaurant_ai.pipeline.service import CameraService, LiveState
from restaurant_ai.table_mapping.model import CameraLayout
from tests.unit import test_api
from tests.unit.service_fakes import SeatedGuest, camera, service_config, write_video
from tests.unit.test_api import FakeService, make_context

history = test_api.history  # the 3.3 fixtures: a real history database, the cam01 layout
layout = test_api.layout

FAST = {"push_interval_s": 0.02, "push_heartbeat_s": 0.4}


def push_config(**kw: Any) -> ApiConfig:
    return ApiConfig.model_validate({"version": 1, **FAST, **kw})


def app_for(
    history: tuple[Path, LiveState], layout: CameraLayout, services: dict[str, Any], **kw: Any
) -> FastAPI:
    ctx = make_context(history[0], layout, services)
    ctx.config = push_config(**kw)
    return create_app(ctx)


@pytest.fixture
def fake(history: tuple[Path, LiveState]) -> FakeService:
    return FakeService("cam01", history[1])


@pytest.fixture
def client(
    history: tuple[Path, LiveState], layout: CameraLayout, fake: FakeService
) -> Iterator[TestClient]:
    with TestClient(app_for(history, layout, {"cam01": fake})) as c:
        yield c


def receive(ws: WebSocketTestSession) -> dict[str, Any]:
    body: dict[str, Any] = ws.receive_json()
    LiveMessage.model_validate(body)  # every message has the documented shape
    return body


def without_time(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k not in ("time", "type", "seq", "changed")}


def table(body: dict[str, Any], table_id: str, camera_id: str = "cam01") -> dict[str, Any]:
    cam = next(c for c in body["cameras"] if c["camera_id"] == camera_id)
    return next(t for t in cam["tables"] if t["table"] == table_id)


def as_pipeline(t: dict[str, Any]) -> dict[str, Any]:
    """A pushed table in the pipeline's ``as_dict`` form (times parsed, no camera)."""
    out = {k: v for k, v in t.items() if k != "camera_id"}
    if out["session_start"] is not None:
        out["session_start"] = datetime.fromisoformat(out["session_start"])
    return out


def now(fake: FakeService) -> LiveState:
    assert fake._live is not None
    return fake._live


def change_t1(live: LiveState, **changes: Any) -> LiveState:
    tables = tuple(replace(t, **changes) if t.table_id == "T1" else t for t in live.tables)
    return replace(live, tables=tables)


class TestMessages:
    def test_snapshot_is_the_rest_state(self, client: TestClient) -> None:
        with client.websocket_connect("/ws/live") as ws:
            first = receive(ws)
        rest = client.get("/api/occupancy/current").json()
        assert first["type"] == "snapshot" and first["seq"] == 1 and first["changed"] == []
        assert without_time(first) == without_time(rest)
        t1 = table(first, "T1")
        assert t1["state"] == "occupied" and t1["party"] == 1
        cam01 = first["cameras"][0]
        assert cam01["layout_source"] == "hand-drawn" and len(cam01["layout_hash"]) == 64

    def test_update_when_a_table_changes(self, client: TestClient, fake: FakeService) -> None:
        with client.websocket_connect("/ws/live") as ws:
            receive(ws)
            fake._live = change_t1(now(fake), state=TableState.AWAY)
            msg = receive(ws)
            assert msg["type"] == "update" and msg["seq"] == 2 and msg["changed"] == ["cam01"]
            assert table(msg, "T1")["state"] == "away"
            rest = client.get("/api/occupancy/current").json()
            assert without_time(msg) == without_time(rest)

    def test_counters_alone_send_only_heartbeats(
        self, client: TestClient, fake: FakeService
    ) -> None:
        with client.websocket_connect("/ws/live") as ws:
            receive(ws)
            started = time.monotonic()
            live = now(fake)
            raw_up = replace(live, people_raw=live.people_raw + 3)
            fake._live = change_t1(raw_up, state_seconds=999.0)
            msg = receive(ws)  # durations and raw counts: no update
            assert msg["type"] == "heartbeat" and msg["changed"] == []
            assert time.monotonic() - started >= 0.3
            assert table(msg, "T1")["state_seconds"] == 999.0  # but the values are current

    def test_people_count_and_camera_status_are_pushed(
        self, client: TestClient, fake: FakeService
    ) -> None:
        with client.websocket_connect("/ws/live") as ws:
            receive(ws)
            fake._health = fake._health | {"camera_status": "reconnecting"}
            msg = receive(ws)
            assert msg["type"] == "update" and msg["cameras"][0]["camera_status"] == "reconnecting"
            fake._live = replace(now(fake), people_smoothed=now(fake).people_smoothed + 1)
            msg = receive(ws)
            assert msg["type"] == "update"
            assert msg["cameras"][0]["people"]["smoothed"] == now(fake).people_smoothed

    def test_layout_change_is_pushed(
        self, client: TestClient, fake: FakeService, layout: CameraLayout
    ) -> None:
        with client.websocket_connect("/ws/live") as ws:
            before = receive(ws)["cameras"][0]["layout_hash"]
            fake.layout = layout.model_copy(update={"tables": layout.tables[:1]})  # type: ignore[assignment]
            msg = receive(ws)
            assert msg["type"] == "update"
            assert msg["cameras"][0]["layout_hash"] not in (before, None)

    def test_camera_filter_and_status(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        services: dict[str, Any] = {"cam01": FakeService("cam01", history[1])}
        app = app_for(history, layout, services)
        with TestClient(app) as c:
            with c.websocket_connect("/ws/live") as ws:
                cams = {x["camera_id"]: x["status"] for x in receive(ws)["cameras"]}
            assert cams == {"cam01": "live", "cam09": "not_running"}
            with c.websocket_connect("/ws/live?camera_id=cam09") as ws:
                msg = receive(ws)
            assert [x["camera_id"] for x in msg["cameras"]] == ["cam09"]
            assert msg["totals"] == {"tables": 0, "in_use": 0, "guests": 0, "unknown": 0}


class TestConnections:
    def test_unknown_camera_is_refused(self, client: TestClient) -> None:
        with client.websocket_connect("/ws/live?camera_id=nope") as ws:
            body = ws.receive_json()
            assert body["type"] == "error" and body["error"]["code"] == "camera_not_found"
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
        assert closed.value.code == 1008

    def test_client_limit(
        self, history: tuple[Path, LiveState], layout: CameraLayout, fake: FakeService
    ) -> None:
        app = app_for(history, layout, {"cam01": fake}, push_max_clients=1)
        with TestClient(app) as c:
            with c.websocket_connect("/ws/live") as first:
                receive(first)
                with c.websocket_connect("/ws/live") as second:
                    assert second.receive_json()["error"]["code"] == "too_many_clients"
                    with pytest.raises(WebSocketDisconnect) as closed:
                        second.receive_json()
                assert closed.value.code == 1013
                receive(first)  # the first one is not affected
            stats = c.get("/api/metrics/performance").json()["push"]
            assert stats["refused"] == 1 and stats["max_clients"] == 1
            with c.websocket_connect("/ws/live") as again:  # its place is free again
                assert receive(again)["type"] == "snapshot"

    def test_shutdown_closes_connections(
        self, history: tuple[Path, LiveState], layout: CameraLayout, fake: FakeService
    ) -> None:
        frames = fake.frames = FrameBuffer()  # type: ignore[assignment]  # as in a real service
        app = app_for(history, layout, {"cam01": fake})
        with TestClient(app) as c, c.websocket_connect("/ws/live") as ws:
            receive(ws)
            started = time.monotonic()
            end_live_streams(app)  # what Ctrl+C calls
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    receive(ws)
            assert closed.value.code == 1001 and time.monotonic() - started < 1.0
            assert frames.closed  # the video streams end too
            with c.websocket_connect("/ws/live") as late:
                assert late.receive_json()["error"]["code"] == "shutting_down"

    def test_stats(self, client: TestClient, fake: FakeService) -> None:
        with client.websocket_connect("/ws/live") as ws:
            receive(ws)
            fake._live = change_t1(now(fake), state=TableState.AWAY)
            receive(ws)
            assert client.get("/api/metrics/performance").json()["push"]["clients"] == 1
        deadline = time.monotonic() + 2
        while (stats := client.get("/api/metrics/performance").json()["push"])["clients"]:
            assert time.monotonic() < deadline, "the connection was never released"
            time.sleep(0.02)
        assert stats["messages"]["snapshot"] == 1 and stats["messages"]["update"] == 1
        assert stats["connections"] == 1 and stats["peak_clients"] == 1

    def test_client_messages_are_ignored(self, client: TestClient) -> None:
        with client.websocket_connect("/ws/live") as ws:
            receive(ws)
            ws.send_text("hello")
            ws.send_json({"type": "ping"})
            assert receive(ws)["type"] == "heartbeat"


class SlowSocket:
    """Stands in for a WebSocket: each send takes ``delay`` seconds (or forever)."""

    def __init__(self, delay: float | None) -> None:
        self.delay = delay
        self.sent: list[dict[str, Any]] = []
        self.closed: int | None = None

    async def send_text(self, text: str) -> None:
        await anyio.sleep(self.delay if self.delay is not None else 3600)
        self.sent.append(LiveMessage.model_validate_json(text).model_dump(mode="json"))

    async def close(self, code: int = 1000) -> None:
        self.closed = code


class TestSlowClients:
    def test_a_slow_client_gets_only_the_newest_state(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        fake = FakeService("cam01", history[1])
        ctx = make_context(history[0], layout, {"cam01": fake})
        hub = LivePush(push_config())
        socket = SlowSocket(0.2)  # 10x slower than the state changes

        async def run() -> None:
            async with anyio.create_task_group() as tg:
                tg.start_soon(_push, cast(WebSocket, socket), ctx, hub, None)
                for party in range(2, 22):  # 20 changes in 0.4 s
                    fake._live = change_t1(now(fake), locked=party)
                    await anyio.sleep(0.02)
                await anyio.sleep(0.5)
                hub.close()

        anyio.run(run)
        parties = [table(m, "T1")["party"] for m in socket.sent]
        assert len(socket.sent) <= 6  # nothing queued up: about one per send time
        assert parties[-1] == 21  # and the last one is the newest state
        assert parties == sorted(parties)
        assert socket.closed == 1001

    def test_a_stuck_client_is_dropped(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        ctx = make_context(history[0], layout, {"cam01": FakeService("cam01", history[1])})
        hub = LivePush(push_config(push_send_timeout_s=0.2))
        socket = SlowSocket(None)
        started = time.monotonic()
        anyio.run(_push, cast(WebSocket, socket), ctx, hub, None)
        assert time.monotonic() - started < 1.0
        assert hub.stats()["slow_dropped"] == 1 and socket.sent == []


class TestHub:
    def test_state_is_shared_within_half_an_interval(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        now = [0.0]
        ctx = make_context(history[0], layout, {"cam01": FakeService("cam01", history[1])})
        hub = LivePush(push_config(push_interval_s=1.0), clock=lambda: now[0])
        first = hub.current(ctx, None)
        now[0] = 0.4
        assert hub.current(ctx, None) is first
        assert hub.current(ctx, "cam01") is not first  # another filter: its own state
        now[0] = 0.6
        assert hub.current(ctx, None) is not first

    def test_change_key_ignores_only_per_frame_values(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        fake = FakeService("cam01", history[1])
        ctx = make_context(history[0], layout, {"cam01": fake})
        base = change_key(occupancy_now(ctx))
        live = now(fake)
        fake._live = change_t1(replace(live, people_raw=99, frame_sequence=7), seated=5,
                               state_seconds=1.0)  # fmt: skip
        assert change_key(occupancy_now(ctx)) == base
        for changes in ({"locked": 4}, {"capacity": 9}, {"session_id": 77}, {"items": False}):
            fake._live = change_t1(live, **changes)
            assert change_key(occupancy_now(ctx)) != base, changes


class TestRealService:
    def test_messages_match_a_running_service(self, tmp_path: Path, layout: CameraLayout) -> None:
        """Integration: the camera service on a synthetic video (a guest sits at T1);
        every message is valid, and once the video has ended the pushed values are
        exactly the pipeline's state and the REST endpoint's."""
        cam = camera(write_video(tmp_path / "clip.avi"))
        service = CameraService(
            cam, service_config(tmp_path), layout=layout, detector=SeatedGuest(),
            source=build_source(cam), privacy=PrivacyFilter(), timer_scale=0.1,
        )  # fmt: skip
        ctx = make_context(tmp_path / "db.sqlite", layout, {"cam01": service})
        ctx.config = push_config()
        service.start()
        try:
            with TestClient(create_app(ctx)) as c, c.websocket_connect("/ws/live") as ws:
                messages = [receive(ws)]
                while not service.wait(timeout=0):
                    messages.append(receive(ws))
                deadline = time.monotonic() + 5
                while (last := receive(ws))["type"] != "heartbeat":  # settled after the end
                    assert time.monotonic() < deadline
                rest = c.get("/api/occupancy/current", params={"camera_id": "cam01"}).json()
                state = service.live_state()
                assert state is not None
                expected = state.as_dict()
                (cam01,) = (x for x in last["cameras"] if x["camera_id"] == "cam01")
                assert cam01["totals"] == expected["totals"]
                assert [as_pipeline(t) for t in cam01["tables"]] == [
                    as_pipeline(t) for t in expected["tables"]
                ]
                assert cam01["people"] == expected["people"]
                assert cam01["capacity"] == expected["capacity"]
                assert without_time(rest)["cameras"][0] == cam01
                assert table(last, "T1")["state"] == "occupied"
            assert [m["seq"] for m in messages] == list(range(1, len(messages) + 1))
            kinds = {m["type"] for m in messages}
            assert messages[0]["type"] == "snapshot" and "update" in kinds
        finally:
            service.stop()
