"""Module 3.16 — drills: the whole system recovers from outages with nothing lost.

Opt-in (needs the .NET SDK and SQL Server LocalDB):
``pytest -m integration tests/integration/test_system_drills.py``.

The real pipeline (camera service on a synthetic clip, the engine with a fake detector
whose guest can sit down and leave, the history database, the outbox and the bridge) sends
to the real ASP.NET Core server. Each drill breaks something, lets the system recover, and
ends with the comparison of the server with the pipeline's own history
(``restaurant_ai.contract.reconcile``), which must be exact: every message there, none twice,
sessions in their latest form.

* **server down** for a while — the pipeline keeps working; the backlog arrives after;
* **server killed** while batches are arriving — resent messages are recognised;
* **network loss** — a relay between the two is cut and restored: batches and live link
  recover by themselves; a lost-link alert is raised and cleared;
* **pipeline down** — the server shows the link lost (alert), the pipeline comes back on
  the same history;
* **camera stopped** — a camera-offline alert is raised and cleared, health records it.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.integration import test_aspnet_server as server_tests
from tests.integration.test_aspnet_server import (
    ADMIN,
    ADMIN_PASSWORD,
    KEY,
    PIPELINE,
    ServerProcess,
    free_port,
)
from tests.unit.service_fakes import SeatedGuest, camera, service_config, write_video

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.commands import CommandHandler
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.camera.sources import build_source
from restaurant_ai.contract.reconcile import (
    Comparison,
    compare,
    expected_messages,
    pending_changes,
    report,
    stored_messages,
)
from restaurant_ai.pipeline.service import CameraService

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

built = server_tests.built
FAST_ALERTS = {
    "Alerts__CheckIntervalSeconds": "0.5",
    "Alerts__LinkLostSeconds": "2",
    "Alerts__CameraOfflineSeconds": "2",
}


def wait_for(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, f"not reached in {timeout} s: {what}"
        time.sleep(0.2)


# ------------------------------------------------------------------ the pipeline


class Pipeline:
    """The real pipeline in this process: one camera service and the bridge."""

    def __init__(self, tmp: Path, server_url: str) -> None:
        from tests.unit.test_api import make_context
        from tests.unit.test_commands import base_layout

        self.tmp, self.db = tmp, tmp / "db.sqlite"
        self.guest = SeatedGuest()  # sits at T1; .present = False makes them leave
        self.video = write_video(tmp / "clip.avi", seconds=6)
        self.context = make_context(self.db, base_layout(), {"cam01": self._service()})
        self.handler = CommandHandler(
            self.context, start_service=lambda _: self._service(), overrides_dir=tmp / "o"
        )
        self.bridge_config = BridgeConfig.model_validate(
            {
                "version": 1,
                "enabled": True,
                "server_url": server_url,
                "pipeline_id": PIPELINE,
                "poll_interval_s": 0.05,
                "live_interval_s": 0.05,
                "refused_retry_s": 0.3,
                "max_backoff_s": 0.5,
                "link_max_backoff_s": 0.5,
                "heartbeat_s": 0.5,
            }
        )
        self.bridge: Bridge | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def _service(self) -> CameraService:
        from tests.unit.test_commands import base_layout

        cam = camera(self.video, loop=True, speed=1.0)
        return CameraService(
            cam,
            service_config(self.tmp, live_frames=True),
            layout=base_layout(),
            detector=self.guest,
            source=build_source(cam),
            privacy=PrivacyFilter(),
            timer_scale=0.1,
        ).start()

    def start_bridge(self) -> None:
        self.bridge = Bridge(
            self.bridge_config, self.context, KEY, timezone="UTC", commands=self.handler
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self.bridge.start(), self._loop).result(30)

    def stop_bridge(self) -> None:
        if self.bridge is not None and self._loop is not None and self._thread is not None:
            asyncio.run_coroutine_threadsafe(self.bridge.stop(), self._loop).result(30)
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(10)
        self.bridge = None

    def stop(self) -> None:
        """The whole pipeline goes away (camera service and bridge)."""
        self.stop_bridge()
        for service in list(self.context.services.values()):
            service.stop()

    def restart(self) -> None:
        self.context.services["cam01"] = self._service()
        self.start_bridge()

    def freeze(self) -> None:
        """No more history: the cameras stop (the bridge goes on delivering)."""
        for service in list(self.context.services.values()):
            service.stop()

    def pending(self) -> int:
        return pending_changes(self.db)

    def settled(self, timeout: float = 60) -> None:
        """Everything written so far has been confirmed by the server."""
        wait_for(lambda: self.pending() == 0, timeout, "the backlog delivered")


@contextmanager
def system(
    tmp: Path, dll: Path, relay: bool = False
) -> Iterator[tuple[ServerProcess, Pipeline, Relay | None]]:
    server = ServerProcess(tmp, dll, **FAST_ALERTS)
    server.start()
    hop = Relay(server.port) if relay else None
    pipeline = Pipeline(tmp, hop.url if hop else server.url)
    try:
        pipeline.start_bridge()
        yield server, pipeline, hop
    finally:
        pipeline.stop()
        if hop is not None:
            hop.close()
        server.close()


# ------------------------------------------------------------------ the server's side


@contextmanager
def admin(server: ServerProcess) -> Iterator[httpx.Client]:
    """A client signed in as the admin."""
    with httpx.Client(base_url=server.url, timeout=60) as client:
        r = client.post("/api/v1/auth/login", json={"user_name": ADMIN, "password": ADMIN_PASSWORD})
        assert r.status_code == 200, r.text
        yield client


def comparison(server: ServerProcess, pipeline: Pipeline) -> Comparison:
    # the pipeline's side first: what it has confirmed is then already on the server
    pending = pipeline.pending()
    expected = expected_messages(pipeline.db)
    with admin(server) as client:

        def fetch(path: str, params: dict[str, Any]) -> dict[str, Any]:
            r = client.get(path, params=params)
            r.raise_for_status()
            page: dict[str, Any] = r.json()
            return page

        stored = stored_messages(fetch, PIPELINE)
    return compare(expected, stored, pending)


def assert_exact(server: ServerProcess, pipeline: Pipeline) -> Comparison:
    """Everything there, in its latest form, nothing extra (so: nothing twice). The cameras
    stop first, so the whole history is delivered and compared (nothing still on its way)."""
    pipeline.freeze()
    pipeline.settled()
    result = comparison(server, pipeline)
    assert result.ok and result.settled, report(result)
    for r in result.results:
        assert r.extra == 0, report(result)  # the server holds nothing the pipeline does not
        if r.type != "camera":
            assert r.stored == r.expected, report(result)
    return result


def alerts(server: ServerProcess, kind: str) -> list[dict[str, Any]]:
    with admin(server) as client:
        rows: list[dict[str, Any]] = client.get("/api/v1/alerts?active=false&limit=1000").json()
    return [a for a in rows if a["type"] == kind]


def linked(server: ServerProcess) -> bool:
    with admin(server) as client:
        pipelines = client.get("/api/v1/pipelines").json()
    return any(p["pipeline_id"] == PIPELINE and p["linked"] for p in pipelines)


def toggle_guest(pipeline: Pipeline, seconds: float) -> None:
    """The guest leaves and comes back a few times: state changes, sessions, party sizes."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        pipeline.guest.present = not pipeline.guest.present
        time.sleep(min(1.5, max(0.0, deadline - time.monotonic())))
    pipeline.guest.present = True


# ------------------------------------------------------------------ a cuttable network


class Relay:
    """A TCP relay between the pipeline and the server that can be cut and restored."""

    def __init__(self, target_port: int) -> None:
        self.target = target_port
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self._sockets: set[socket.socket] = set()
        self._lock = threading.Lock()
        self._listener: socket.socket | None = None
        self.restore()

    def restore(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(64)
        self._listener = listener
        threading.Thread(target=self._accept, args=(listener,), daemon=True).start()

    def cut(self) -> None:
        """No connection works any more (open ones break, new ones are refused)."""
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._lock:
            for s in list(self._sockets):
                with suppress(OSError):
                    s.close()
            self._sockets.clear()

    def close(self) -> None:
        self.cut()

    def _accept(self, listener: socket.socket) -> None:
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return  # cut
            try:
                upstream = socket.create_connection(("127.0.0.1", self.target), timeout=5)
            except OSError:
                client.close()
                continue
            with self._lock:
                self._sockets |= {client, upstream}
            for a, b in ((client, upstream), (upstream, client)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    def _pump(self, source: socket.socket, sink: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        finally:
            for s in (source, sink):
                with suppress(OSError):
                    s.close()


# ------------------------------------------------------------------ the drills


def test_server_down_the_backlog_arrives_afterwards(built: Path, tmp_path: Path) -> None:
    with system(tmp_path, built) as (server, pipeline, _):
        pipeline.settled()
        before = sum(r.expected for r in comparison(server, pipeline).results)
        server.stop()
        toggle_guest(pipeline, 6)  # the pipeline keeps working meanwhile
        backlog = pipeline.pending()
        assert backlog > 0, "nothing happened during the outage"
        server.start()
        result = assert_exact(server, pipeline)
        assert pipeline.bridge is not None and pipeline.bridge.stats()["retries"] > 0
        assert sum(r.expected for r in result.results) > before  # written during the outage


def test_server_killed_while_batches_arrive(built: Path, tmp_path: Path) -> None:
    with system(tmp_path, built) as (server, pipeline, _):
        pipeline.settled()
        for _ in range(3):  # killed mid-stream three times
            pipeline.guest.present = not pipeline.guest.present
            time.sleep(0.7)  # batches every 50 ms: some are in flight now
            server.stop(kill=True)
            time.sleep(1.0)
            server.start()
        pipeline.guest.present = True
        assert_exact(server, pipeline)


def test_network_loss_both_channels_recover(built: Path, tmp_path: Path) -> None:
    with system(tmp_path, built, relay=True) as (server, pipeline, relay):
        assert relay is not None
        pipeline.settled()
        wait_for(lambda: linked(server), 20, "the live link up")
        relay.cut()
        toggle_guest(pipeline, 5)
        wait_for(lambda: not linked(server), 20, "the server notices the lost link")
        lost = wait_for(
            lambda: [a for a in alerts(server, "link_lost") if a["active"]], 20, "link_lost raised"
        )
        assert len(lost) == 1
        relay.restore()
        assert_exact(server, pipeline)
        wait_for(lambda: linked(server), 30, "the live link back by itself")
        wait_for(
            lambda: all(not a["active"] for a in alerts(server, "link_lost")),
            20,
            "link_lost cleared",
        )
        assert len(alerts(server, "link_lost")) == 1  # one outage, one alert


def test_pipeline_down_and_back_on_the_same_history(built: Path, tmp_path: Path) -> None:
    with system(tmp_path, built) as (server, pipeline, _):
        pipeline.settled()
        before = comparison(server, pipeline)
        pipeline.stop()
        wait_for(lambda: not linked(server), 20, "the server notices")
        wait_for(
            lambda: [a for a in alerts(server, "link_lost") if a["active"]], 20, "link_lost raised"
        )
        with admin(server) as client:  # the dashboard's data: the pipeline is shown as lost
            pipelines = client.get("/api/v1/pipelines").json()
        assert not next(p for p in pipelines if p["pipeline_id"] == PIPELINE)["linked"]
        pipeline.restart()
        toggle_guest(pipeline, 3)
        after = assert_exact(server, pipeline)
        wait_for(lambda: all(not a["active"] for a in alerts(server, "link_lost")), 20, "cleared")
        grew = {r.type: r.expected for r in after.results}
        assert grew["camera_health"] > {r.type: r.expected for r in before.results}["camera_health"]


def test_camera_stopped_and_started_through_the_server(built: Path, tmp_path: Path) -> None:
    with system(tmp_path, built) as (server, pipeline, _):
        pipeline.settled()
        with admin(server) as client:

            def health_reports() -> int:
                return len(client.get("/api/v1/cameras/cam01/health?limit=500").json())

            stop = client.post("/api/v1/cameras/cam01/commands", json={"name": "stop_camera"})
            assert stop.json()["status"] == "done", stop.text
            offline = wait_for(
                lambda: [a for a in alerts(server, "camera_offline") if a["active"]],
                20,
                "camera_offline raised",
            )
            assert offline[0]["camera_id"] == "cam01"
            stopped = health_reports()  # a stopped camera reports nothing
            start = client.post("/api/v1/cameras/cam01/commands", json={"name": "start_camera"})
            assert start.json()["status"] == "done", start.text
            wait_for(
                lambda: all(not a["active"] for a in alerts(server, "camera_offline")),
                30,
                "camera_offline cleared",
            )
            wait_for(lambda: health_reports() > stopped, 30, "health reported again")
        assert len(alerts(server, "camera_offline")) == 1
        assert_exact(server, pipeline)
