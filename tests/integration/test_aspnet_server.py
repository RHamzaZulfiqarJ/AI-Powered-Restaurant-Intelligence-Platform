"""Module 3.11 — acceptance of the ASP.NET Core server (``server/``) against the contract.

Opt-in (needs the .NET SDK): ``pytest -m integration tests/integration/test_aspnet_server.py``.

Each test starts the real server (the built DLL, a throwaway SQL Server database on
LocalDB or the server named in RAI_TEST_SQLSERVER, a test key)
and drives it with the 3.8 tools and the 3.9/3.10 bridge:

* ``check_contract`` — all 14 checks, the command check included;
* the simulator — every scenario; the server's database must then hold exactly the
  recording's data (append-only ids, newest revision per key);
* the real pipeline — a camera service and the bridge send to the server; a layout
  command from the server reaches the live state.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.commands import CommandHandler
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.contract.checker import CheckResult, ContractChecker, passed
from restaurant_ai.contract.recording import Recording
from restaurant_ai.contract.simulator import SCENARIOS, Simulator, SimulatorConfig
from restaurant_ai.contract.v1 import APPEND_ONLY
from restaurant_ai.core.paths import project_root

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

KEY, PIPELINE = "acceptance-key", "restaurant-01"
SERVER = project_root() / "server"
PROJECT = SERVER / "RestaurantServer"
ADMIN, ADMIN_PASSWORD = "admin", "Acceptance-pass-1!"
RECORDING = project_root() / "contracts" / "recordings" / "stock_4385.jsonl"
APPEND_TABLES = {
    "layout_version": "LayoutVersions",
    "state_change": "StateChanges",
    "party_size_change": "PartySizeChanges",
    "camera_health": "CameraHealth",
}
UPSERT_TABLES = {
    "camera": "Cameras",
    "run": "Runs",
    "session": "Sessions",
    "hourly_metrics": "HourlyMetrics",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The server built into a folder of its own (a server you are running keeps its
    files locked in server/RestaurantServer/bin)."""
    if shutil.which("dotnet") is None:
        pytest.skip("the .NET SDK is not installed")
    artifacts = tmp_path_factory.mktemp("aspnet-build")
    done = subprocess.run(
        [
            "dotnet",
            "build",
            str(SERVER / "RestaurantServer.slnx"),
            "-v",
            "q",
            "--artifacts-path",
            str(artifacts),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    dll = artifacts / "bin" / "RestaurantServer" / "debug" / "RestaurantServer.dll"
    assert dll.exists()
    return dll


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


SQL_SERVER = os.environ.get("RAI_TEST_SQLSERVER") or r"(localdb)\MSSQLLocalDB"


@dataclass(frozen=True)
class ServerDb:
    """The test server's database: its name, and its stored rows (dev route, any SQL Server)."""

    url: str
    name: str

    def rows(self, table: str, pipeline: str | None = PIPELINE) -> list[dict[str, Any]]:
        params = {"pipeline_id": pipeline} if pipeline else {}
        r = httpx.get(f"{self.url}/api/dev/tables/{table}", params=params, timeout=30)
        r.raise_for_status()
        rows: list[dict[str, Any]] = r.json()
        return rows


def connection_string(database: str) -> str:
    return (
        f"Server={SQL_SERVER};Database={database};"
        "Trusted_Connection=True;TrustServerCertificate=True"
    )


def drop_database(database: str) -> None:
    """Drop a test database (with sqlcmd; left in place, harmlessly, without it)."""
    sqlcmd = shutil.which("sqlcmd")
    if sqlcmd is None:
        return
    subprocess.run(
        [
            sqlcmd,
            "-S",
            SQL_SERVER,
            "-E",
            "-Q",
            f"IF DB_ID(N'{database}') IS NOT NULL BEGIN ALTER DATABASE [{database}] "
            f"SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [{database}]; END",
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )


class ServerProcess:
    """The built server as a process, on a fixed port and database, so it can be stopped
    (killed, as a crash would) and started again with everything it had (3.16 drills)."""

    def __init__(self, tmp: Path, dll: Path, **settings: str) -> None:
        self.tmp, self.dll = tmp, dll
        self.port, self.name = free_port(), f"RestaurantTest_{uuid.uuid4().hex}"
        self.url = f"http://127.0.0.1:{self.port}"
        self.db = ServerDb(self.url, self.name)
        self.env = (
            os.environ
            | {
                "ASPNETCORE_ENVIRONMENT": "Testing",  # not Development: no developer user secrets
                "Server__EnableDevApi": "true",
                "ASPNETCORE_URLS": self.url,
                f"Pipelines__{PIPELINE}__Key": KEY,
                "ConnectionStrings__Restaurant": connection_string(self.name),
                "Bootstrap__AdminUser": ADMIN,
                "Bootstrap__AdminPassword": ADMIN_PASSWORD,
            }
            | settings
        )
        self.proc: subprocess.Popen[bytes] | None = None
        self.starts = 0

    @property
    def log_path(self) -> Path:
        return self.tmp / "server.log"

    def start(self) -> None:
        self.starts += 1
        log = self.log_path.open("a", encoding="utf-8")
        log.write(f"\n===== start {self.starts}\n")
        log.flush()
        self.proc = subprocess.Popen(
            ["dotnet", str(self.dll)], cwd=PROJECT, env=self.env, stdout=log, stderr=log
        )
        log.close()  # the process keeps its own handle
        deadline = time.monotonic() + 60
        while True:
            assert self.proc.poll() is None, self.log_path.read_text(encoding="utf-8")
            try:
                if httpx.get(f"{self.url}/account/login", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.2)

    def stop(self, kill: bool = True) -> None:
        """Stop the process (on Windows ``terminate`` is a kill too: no clean shutdown)."""
        if self.proc is None or self.proc.poll() is not None:
            return
        if kill:
            self.proc.kill()
        else:
            self.proc.terminate()
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def close(self) -> None:
        self.stop()
        drop_database(self.name)


@contextmanager
def aspnet(tmp: Path, dll: Path, **settings: str) -> Iterator[tuple[str, ServerDb]]:
    """The server on a free port with a fresh database; yields (url, its database)."""
    server = ServerProcess(tmp, dll, **settings)
    try:
        server.start()
        yield server.url, server.db
    finally:
        server.close()


def stored(db: ServerDb) -> tuple[set[str], dict[str, set[str]]]:
    """Append-only message ids, and the message id of each upsert record, per type."""
    appended = {r["MessageId"] for t in APPEND_TABLES.values() for r in db.rows(t)}
    upserts = {kind: {r["MessageId"] for r in db.rows(t)} for kind, t in UPSERT_TABLES.items()}
    return appended, upserts


def expected(recording: Recording) -> tuple[set[str], dict[str, set[str]]]:
    keys = {
        "camera": ("camera_id",),
        "run": ("run_id",),
        "session": ("camera_id", "table_id", "started_at"),
        "hourly_metrics": ("camera_id", "table_id", "hour"),
    }
    appended: set[str] = set()
    newest: dict[tuple[Any, ...], Any] = {}
    for e in recording.events:
        m = e.event
        assert m is not None
        if m.type in APPEND_ONLY:
            appended.add(m.id)
            continue
        key = (m.type, *(str(getattr(m, k)) for k in keys[m.type]))
        if key not in newest or m.revision > newest[key].revision:  # type: ignore[union-attr]
            newest[key] = m
    upserts: dict[str, set[str]] = {kind: set() for kind in UPSERT_TABLES}
    for (kind, *_), m in newest.items():
        upserts[kind].add(m.id)
    return appended, upserts


# ------------------------------------------------------------------ the checker


def test_all_contract_checks_pass(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        first = ContractChecker(url, KEY, PIPELINE).run()
        assert passed(first), [(r.id, r.detail) for r in first if r.ok is False]
        again = ContractChecker(url, KEY, PIPELINE).run()  # repeatable on the same database
        assert passed(again), [(r.id, r.detail) for r in again if r.ok is False]

        # L05: the server sends a command (dev route) while the checker waits for one
        checker = ContractChecker(url, KEY, PIPELINE, wait_command_s=30)
        at_l05 = threading.Event()
        results: list[CheckResult] = []

        def progress(r: CheckResult) -> None:
            if r.id == "L04":
                at_l05.set()

        thread = threading.Thread(target=lambda: results.extend(checker.run(progress=progress)))
        thread.start()
        assert at_l05.wait(120)
        answer: dict[str, Any] = {}
        for _ in range(100):
            r = httpx.post(
                f"{url}/api/dev/pipelines/{PIPELINE}/commands", json={"name": "status"}, timeout=60
            )
            answer = r.json()
            if r.status_code == 200:
                break
            time.sleep(0.1)
        thread.join(60)
        l05 = next(r for r in results if r.id == "L05")
        assert l05.ok is True, l05.detail
        assert answer["status"] == "refused" and answer["code"] == "check"  # the checker's answer


# ------------------------------------------------------------------ the simulator


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_simulator_scenarios_leave_exactly_the_recording(
    built: Path, tmp_path: Path, scenario: str
) -> None:
    recording = Recording.load(RECORDING)
    with aspnet(tmp_path, built) as (url, db):
        config = SimulatorConfig(url, KEY, PIPELINE, speed=60, scenario=scenario)
        report = asyncio.run(Simulator(recording, config, progress=lambda _: None).run())
        assert report.ok, (report.fatal, report.expectations)
        live = httpx.get(f"{url}/api/dev/pipelines/{PIPELINE}/live", timeout=5)
        assert (
            live.status_code == 200 and live.json()["state"]["cameras"][0]["camera_id"] == "cam01"
        )
        got_appended, got_upserts = stored(db)
    want_appended, want_upserts = expected(recording)
    assert got_appended == want_appended  # nothing lost, nothing doubled
    assert got_upserts == want_upserts  # the newest revision of every record


# ------------------------------------------------------------------ the real pipeline


def test_real_pipeline_to_the_server(built: Path, tmp_path: Path) -> None:
    """A camera service (fake detector, synthetic video) and the bridge send to the
    server; a layout command from the server reaches the pipeline's live state."""
    from tests.unit.test_api import make_context
    from tests.unit.test_commands import base_layout, make_service, one_table, wait_for

    service = make_service(tmp_path)
    ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})  # the service's
    new = one_table(base_layout())
    try:
        wait_for(lambda: service.live_state() is not None)
        with aspnet(tmp_path, built) as (url, db):
            cfg = BridgeConfig(
                version=1,
                enabled=True,
                server_url=url,
                pipeline_id=PIPELINE,
                poll_interval_s=0.05,
                live_interval_s=0.05,
            )
            bridge = Bridge(
                cfg,
                ctx,
                KEY,
                timezone="UTC",
                commands=CommandHandler(ctx, overrides_dir=tmp_path / "overrides"),
            )
            answer: dict[str, Any] = {}

            async def main() -> None:
                await bridge.start()
                try:
                    assert await bridge.wait_idle(30), bridge.stats()
                    body = {
                        "name": "set_layout_override",
                        "camera_id": "cam01",
                        "args": {"layout": json.loads(new.model_dump_json())},
                    }
                    for _ in range(100):
                        r = await asyncio.to_thread(
                            httpx.post,
                            f"{url}/api/dev/pipelines/{PIPELINE}/commands",
                            json=body,
                            timeout=60,
                        )
                        answer.update(r.json())
                        if r.status_code == 200:
                            break
                        await asyncio.sleep(0.1)
                    for _ in range(200):  # the live state follows
                        live = (
                            await asyncio.to_thread(
                                httpx.get, f"{url}/api/dev/pipelines/{PIPELINE}/live", timeout=5
                            )
                        ).json()
                        cam = live.get("state", {}).get("cameras", [{}])[0]
                        if cam.get("layout_hash") == new.content_hash():
                            break
                        await asyncio.sleep(0.05)
                    assert await bridge.wait_idle(30)
                finally:
                    await bridge.stop()

            asyncio.run(main())
            pipelines = httpx.get(f"{url}/api/dev/pipelines", timeout=5).json()
            live = httpx.get(f"{url}/api/dev/pipelines/{PIPELINE}/live", timeout=5).json()
            hashes = {r["LayoutHash"] for r in db.rows("LayoutVersions")}  # while it runs
        assert answer["status"] == "done", answer
        assert answer["result"]["layout_hash"] == new.content_hash()
        cam = live["state"]["cameras"][0]
        assert cam["layout_hash"] == new.content_hash() and len(cam["tables"]) == 1
        counts = next(p for p in pipelines if p["pipeline_id"] == PIPELINE)["stored"]
        assert counts["camera"] == 1 and counts["layout_version"] >= 2  # the override's version too
        assert new.content_hash() in hashes
        assert bridge.stats()["rejected"] == 0
    finally:
        service.stop()


# ------------------------------------------------------------------ Module 3.12


def test_public_api_and_video_with_the_real_pipeline(built: Path, tmp_path: Path) -> None:
    """The real pipeline (camera service, its local API for video, the bridge) and the
    server: login, branch-filtered live state and history, video behind the login with
    faces blurred by the pipeline."""
    from tests.unit.test_api import make_context
    from tests.unit.test_commands import base_layout, make_service, wait_for

    from restaurant_ai.api import create_app
    from restaurant_ai.contract.reference_server import running

    service = make_service(tmp_path)
    ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
    try:
        wait_for(lambda: service.live_state() is not None)
        wait_for(lambda: _state_changes(tmp_path / "db.sqlite") > 0, 60)  # the guest sat down
        with (
            running(create_app(ctx)) as local_api,
            aspnet(tmp_path, built, **{f"Pipelines__{PIPELINE}__VideoUrl": local_api}) as (url, _),
        ):
            cfg = BridgeConfig(
                version=1,
                enabled=True,
                server_url=url,
                pipeline_id=PIPELINE,
                poll_interval_s=0.05,
                live_interval_s=0.05,
            )
            bridge = Bridge(
                cfg,
                ctx,
                KEY,
                timezone="UTC",
                commands=CommandHandler(ctx, overrides_dir=tmp_path / "o"),
            )
            outside = httpx.Client(base_url=url, timeout=30)
            web = httpx.Client(base_url=url, timeout=30)

            async def deliver() -> None:
                await bridge.start()
                try:
                    assert await bridge.wait_idle(30), bridge.stats()
                    await asyncio.sleep(0.5)  # a live message or two
                finally:
                    await bridge.stop()

            asyncio.run(deliver())
            assert outside.get("/api/v1/live").status_code == 401
            assert outside.get("/video/cam01").status_code == 401
            r = web.post(
                "/api/v1/auth/login", json={"user_name": ADMIN, "password": ADMIN_PASSWORD}
            )
            assert r.status_code == 200, r.text
            cameras = web.get("/api/v1/cameras").json()
            assert [c["camera_id"] for c in cameras] == ["cam01"]
            live = web.get("/api/v1/live").json()
            assert live["cameras"][0]["camera_id"] == "cam01"
            assert live["cameras"][0]["layout_hash"] == base_layout().content_hash()
            changes = web.get("/api/v1/history/state-changes", params={"camera_id": "cam01"}).json()
            assert changes["count"] >= 1
            assert {c["to_state"] for c in changes["items"]} & {"occupied", "away", "unknown"}
            tables = web.get("/api/v1/tables", params={"camera_id": "cam01"}).json()
            assert len(tables[0]["tables"]) == len(base_layout().tables)
            with web.stream("GET", "/video/cam01", params={"max_frames": 2}) as stream:
                assert stream.status_code == 200
                assert stream.headers["content-type"].startswith("multipart/x-mixed-replace")
                body = b"".join(stream.iter_bytes())
            assert body.count(b"--frame") == 2 and b"\xff\xd8" in body  # two JPEG frames
            snapshot = web.get("/video/cam01/snapshot.jpg")
            assert snapshot.status_code == 200 and snapshot.content[:2] == b"\xff\xd8"
            web.post(
                "/api/v1/users",
                json={
                    "user_name": "elsewhere",
                    "password": "Viewer-pass-12!",
                    "role": "viewer",
                    "branches": ["other-branch"],
                },
            )
            viewer = httpx.Client(base_url=url, timeout=30)
            assert (
                viewer.post(
                    "/api/v1/auth/login",
                    json={"user_name": "elsewhere", "password": "Viewer-pass-12!"},
                ).status_code
                == 200
            )
            assert viewer.get("/api/v1/cameras").json() == []
            assert viewer.get("/video/cam01").status_code == 404
    finally:
        service.stop()


def _state_changes(db: Path) -> int:
    if not db.exists():
        return 0
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM occupancy_events").fetchone()[0])
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()
