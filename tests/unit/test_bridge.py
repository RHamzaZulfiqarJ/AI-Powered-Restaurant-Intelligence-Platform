"""Module 3.9 — the bridge to the ASP.NET Core server (outbox and live link).

The history comes from a real engine run (the 3.3 fixture: a guest sits at T1,
leaves, comes back). The server is the contract's reference server over real
sockets. Checked: the change log (migration 2), complete delivery, resuming from the
confirmed position, outages, a refused key, new events while running, the live link,
commands, pruning, and the app's start-up.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from restaurant_ai.api import create_app
from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.bridge.outbox import TABLES, Outbox
from restaurant_ai.contract.reference_server import ReferenceServer, running
from restaurant_ai.contract.v1 import APPEND_ONLY, Command
from restaurant_ai.database import Repository
from restaurant_ai.database.connection import connect
from restaurant_ai.database.schema import MIGRATIONS
from restaurant_ai.pipeline.service import LiveState
from restaurant_ai.table_mapping.model import CameraLayout
from tests.unit import test_api
from tests.unit.test_api import FakeService, make_context

history = test_api.history  # the 3.3 fixtures: a real history database, the cam01 layout
layout = test_api.layout

KEY, PIPELINE = "bridge-key", "restaurant-01"
FAST = {
    "poll_interval_s": 0.05,
    "live_interval_s": 0.05,
    "refused_retry_s": 0.2,
    "max_backoff_s": 0.2,
    "link_max_backoff_s": 0.2,
    "heartbeat_s": 0.3,
}


def config(url: str, **kw: Any) -> BridgeConfig:
    return BridgeConfig.model_validate(
        {"version": 1, "enabled": True, "server_url": url, "pipeline_id": PIPELINE} | FAST | kw
    )


@pytest.fixture
def db(history: tuple[Path, LiveState], tmp_path: Path) -> Path:
    """A copy of the 3.3 run's database (the bridge writes its position into it)."""
    copy = tmp_path / "history.sqlite"
    shutil.copy(history[0], copy)
    return copy


@pytest.fixture
def context(db: Path, history: tuple[Path, LiveState], layout: CameraLayout) -> Any:
    return make_context(db, layout, {"cam01": FakeService("cam01", history[1])})


@pytest.fixture
def server() -> ReferenceServer:
    return ReferenceServer({KEY: PIPELINE})


@pytest.fixture
def url(server: ReferenceServer) -> Iterator[str]:
    with running(server.app) as base:
        yield base


def rows(db: Path) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in TABLES}
    finally:
        conn.close()


def run_bridge(
    bridge: Bridge, until: Callable[[Bridge], Awaitable[bool]] | None = None, timeout: float = 20
) -> None:
    async def main() -> None:
        await bridge.start()
        try:
            if until is None:
                assert await bridge.wait_idle(timeout), bridge.stats()
            else:
                deadline = asyncio.get_running_loop().time() + timeout
                while not await until(bridge):
                    assert asyncio.get_running_loop().time() < deadline, bridge.stats()
                    await asyncio.sleep(0.05)
        finally:
            await bridge.stop()

    asyncio.run(main())


def expected(db: Path) -> tuple[int, int]:
    """(append-only rows, upsert records) the server must end up with (+1 camera)."""
    r = rows(db)
    appended = sum(
        len(r[t]) for t in ("config_versions", "occupancy_events", "count_events", "camera_health")
    )
    upserts = len(r["runs"]) + len(r["occupancy_sessions"]) + len(r["hourly_metrics"]) + 1
    return appended, upserts


def add_health(db: Path, seconds: int = 0) -> None:
    repo = Repository.open(db)
    try:
        repo.record_health(
            "cam01",
            datetime(2027, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds),
            "connected",
            fps=3.0,
            latency_ms=90.0,
        )
    finally:
        repo.close()


# ------------------------------------------------------------------ change log


class TestChangeLog:
    def test_every_history_row_is_queued(self, db: Path) -> None:
        r = rows(db)
        outbox = Outbox(db)
        try:
            read = outbox.read(10_000)
            assert len(read.messages) == sum(len(v) for v in r.values())  # one per row
            assert outbox.position() == 0 and outbox.backlog() >= len(read.messages)
            kinds = [m.type for m in read.messages]
            assert kinds.index("layout_version") < kinds.index("state_change")  # history order
        finally:
            outbox.close()

    def test_updates_are_queued_again(self, db: Path) -> None:
        outbox = Outbox(db)
        try:
            outbox.confirm(outbox.read(10_000).last_seq or 0)
            assert outbox.backlog() == 0
            conn = connect(db)
            conn.execute(
                "UPDATE occupancy_sessions SET updated_at = ? WHERE rowid = "
                "(SELECT MIN(rowid) FROM occupancy_sessions)",
                ("2027-01-01T00:00:00.000000+00:00",),
            )
            conn.close()
            read = outbox.read(100)
            assert [m.type for m in read.messages] == ["session"]
            assert read.messages[0].revision == datetime(2027, 1, 1, tzinfo=UTC)  # type: ignore[union-attr]
        finally:
            outbox.close()

    def test_existing_history_is_queued_by_the_migration(self, tmp_path: Path) -> None:
        old = tmp_path / "v1.sqlite"
        conn = sqlite3.connect(old)
        conn.executescript(f"BEGIN;\n{MIGRATIONS[0]}\nPRAGMA user_version = 1;\nCOMMIT;")
        conn.executescript("""
            INSERT INTO branches VALUES ('b1', 'B', 'UTC');
            INSERT INTO cameras VALUES ('cam01', 'b1', 'c', NULL, NULL);
            INSERT INTO camera_health VALUES ('cam01', '2026-12-01T00:00:00.000000+00:00',
                                              'connected', 3.0, NULL);
            INSERT INTO camera_health VALUES ('cam01', '2026-12-01T00:00:10.000000+00:00',
                                              'connected', 3.0, NULL);
        """)
        conn.close()
        outbox = Outbox(old)  # opening migrates to version 2
        try:
            assert [m.type for m in outbox.read(100).messages] == ["camera_health"] * 2
        finally:
            outbox.close()

    def test_deleted_rows_are_skipped(self, db: Path) -> None:
        outbox = Outbox(db)
        try:
            outbox.confirm(outbox.read(10_000).last_seq or 0)
            add_health(db)
            conn = connect(db)
            conn.execute("DELETE FROM camera_health WHERE ts LIKE '2027%'")  # pruned meanwhile
            conn.close()
            read = outbox.read(100)
            assert read.messages == [] and read.skipped == 1 and read.last_seq is not None
        finally:
            outbox.close()


# ------------------------------------------------------------------ delivery


class TestDelivery:
    def test_everything_reaches_the_server(
        self, db: Path, context: Any, server: ReferenceServer, url: str
    ) -> None:
        bridge = Bridge(config(url, batch_size=7), context, KEY, timezone="Asia/Karachi")
        run_bridge(bridge)
        store = server.store(PIPELINE)
        appended, upserts = expected(db)
        assert (len(store.appended), len(store.upserts)) == (appended, upserts)
        stats = bridge.stats()
        assert stats["rejected"] == 0 and stats["batches"] >= 3  # several batches of 7
        outbox = Outbox(db)
        try:
            assert outbox.backlog() == 0  # position confirmed up to the end
        finally:
            outbox.close()
        camera = store.upserts[("camera", "cam01")]
        assert camera.timezone == "Asia/Karachi" and camera.source_type == "rtsp"

    def test_resumes_where_the_server_stopped(
        self, db: Path, context: Any, server: ReferenceServer, url: str
    ) -> None:
        outbox = Outbox(db)
        first = outbox.read(5)
        assert first.last_seq is not None
        outbox.confirm(first.last_seq)  # as if a previous run delivered these
        outbox.close()
        run_bridge(Bridge(config(url), context, KEY, timezone="UTC"))
        store = server.store(PIPELINE)
        appended, _ = expected(db)
        delivered_before = {m.id for m in first.messages if m.type in APPEND_ONLY}
        assert delivered_before.isdisjoint(store.appended)  # not sent again
        assert len(store.appended) == appended - len(delivered_before)

    def test_nothing_is_lost_while_the_server_is_down(self, db: Path, context: Any) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        bridge = Bridge(config(f"http://127.0.0.1:{port}"), context, KEY, timezone="UTC")
        server = ReferenceServer({KEY: PIPELINE})

        async def main() -> None:
            await bridge.start()
            for _ in range(300):  # nobody listening: retries (a refused connection takes ~2 s)
                if bridge.stats()["retries"] >= 2:
                    break
                await asyncio.sleep(0.05)
            assert bridge.stats()["position"] == 0 and bridge.stats()["retries"] >= 2
            with running(server.app, port=port):
                assert await bridge.wait_idle(20), bridge.stats()
                for _ in range(100):  # the link reconnects too
                    if server.store(PIPELINE).live is not None:
                        break
                    await asyncio.sleep(0.05)
            await bridge.stop()

        asyncio.run(main())
        appended, upserts = expected(db)
        store = server.store(PIPELINE)
        assert (len(store.appended), len(store.upserts)) == (appended, upserts)
        assert store.live is not None

    def test_a_refused_key_keeps_everything_queued(self, db: Path, context: Any, url: str) -> None:
        bridge = Bridge(config(url), context, "wrong-key", timezone="UTC")

        async def refused(b: Bridge) -> bool:
            s = b.stats()
            return bool(s["events"] == "refused (401)" and str(s["link"]).startswith("refused"))

        run_bridge(bridge, refused)
        assert bridge.stats()["position"] == 0 and bridge.stats()["refusals"] >= 1

    def test_new_events_are_sent_while_running(
        self, db: Path, context: Any, server: ReferenceServer, url: str
    ) -> None:
        bridge = Bridge(config(url, prune_every=1), context, KEY, timezone="UTC")

        async def main() -> None:
            await bridge.start()
            assert await bridge.wait_idle(20)
            before = len(server.store(PIPELINE).appended)
            await asyncio.to_thread(add_health, db, 1)
            await asyncio.to_thread(add_health, db, 2)
            assert await bridge.wait_idle(20)
            await asyncio.sleep(0.2)
            assert len(server.store(PIPELINE).appended) == before + 2
            await bridge.stop()

        asyncio.run(main())
        conn = connect(db)
        left = conn.execute("SELECT COUNT(*) FROM outbox_changes").fetchone()[0]
        conn.close()
        assert left <= 2  # confirmed changes are pruned


# ------------------------------------------------------------------ live link and commands


class TestLink:
    def test_live_state_and_commands(self, context: Any, server: ReferenceServer, url: str) -> None:
        bridge = Bridge(config(url), context, KEY, timezone="UTC")
        results: list[Any] = []

        async def main() -> None:
            await bridge.start()
            try:
                for _ in range(200):
                    if PIPELINE in server.links and server.store(PIPELINE).live is not None:
                        break
                    await asyncio.sleep(0.05)
                now = datetime.now(UTC)
                for command in (
                    Command(command_id="s1", name="status", issued_at=now),
                    Command(command_id="s2", name="status", camera_id="nope", issued_at=now),
                    Command(
                        command_id="r1", name="reset_auto_layout", camera_id="cam01", issued_at=now
                    ),
                    Command(command_id="s1", name="stop_camera", camera_id="cam01", issued_at=now),
                ):
                    # sent from the server's side (its own event loop, thread-safe)
                    results.append(await asyncio.to_thread(server.command, PIPELINE, command, 10))
                await asyncio.sleep(0.8)  # heartbeats
            finally:
                await bridge.stop()

        asyncio.run(main())
        status, unknown, reset, repeated = results
        assert status.status == "done" and status.result is not None
        assert status.result["cameras"][0]["camera_id"] == "cam01"
        assert unknown.code == "unknown_camera"
        assert reset.status == "refused" and reset.code == "not_supported"  # a fake service
        assert repeated == status  # at most once per command_id
        store = server.store(PIPELINE)
        assert store.live is not None and store.live.cameras[0].camera_id == "cam01"
        assert store.live_count >= 2 and store.hellos == 1
        assert bridge.stats()["commands"] == 3


# ------------------------------------------------------------------ app


class TestApp:
    def test_the_app_starts_the_bridge_and_reports_it(
        self, context: Any, server: ReferenceServer, url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RAI_SERVER_KEY", KEY)
        with TestClient(create_app(context, bridge=config(url))) as c:
            bridge = c.app.state.bridge  # type: ignore[attr-defined]
            assert bridge is not None
            for _ in range(200):
                stats = c.get("/api/metrics/performance").json()["bridge"]
                if stats.get("backlog") == 0 and stats.get("batches", 0) > 0:
                    break
                asyncio.run(asyncio.sleep(0.05))
            assert stats["backlog"] == 0 and stats["server"] == url
        assert len(server.store(PIPELINE).appended) > 0

    def test_a_missing_key_is_reported_not_fatal(
        self, context: Any, url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("RAI_SERVER_KEY", raising=False)
        monkeypatch.setattr("restaurant_ai.core.secrets._dotenv", lambda: {})  # no .env either
        with TestClient(create_app(context, bridge=config(url))) as c:
            stats = c.get("/api/metrics/performance").json()["bridge"]
        assert stats["enabled"] is False and "RAI_SERVER_KEY" in stats["error"]

    def test_config_validation(self) -> None:
        with pytest.raises(ValueError, match="server_url"):
            BridgeConfig(version=1, enabled=True)
        with pytest.raises(ValueError, match="http"):
            BridgeConfig(version=1, server_url="ftp://x")
        assert BridgeConfig(version=1).enabled is False


@pytest.mark.parametrize(
    "module",
    ["restaurant_ai.bridge.bridge", "restaurant_ai.bridge.config", "restaurant_ai.bridge.outbox",
     "restaurant_ai.contract", "restaurant_ai.contract.simulator", "restaurant_ai.api"],
)  # fmt: skip
def test_modules_import_first_in_a_fresh_process(module: str) -> None:
    """The API and the bridge import each other's parts: no import order may break."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    done = subprocess.run([sys.executable, "-c", f"import {module}"], env=env,
                          capture_output=True, text=True, timeout=120)  # fmt: skip
    assert done.returncode == 0, done.stderr[-500:]
