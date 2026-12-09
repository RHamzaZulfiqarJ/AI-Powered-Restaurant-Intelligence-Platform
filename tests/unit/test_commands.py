"""Module 3.10 — commands from the server, carried out on a real camera service.

A ``CameraService`` runs on a synthetic looping video with a fake detector (a guest
at T1) and the hand-drawn cam01 layout. Commands go through ``CommandHandler``, and
once end to end: reference server → link → bridge → engine → live state and outbox.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.api.context import ApiContext
from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.commands import CommandHandler
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.camera.sources import build_source
from restaurant_ai.contract.reference_server import ReferenceServer, running
from restaurant_ai.contract.v1 import Command, CommandResult
from restaurant_ai.layout_discovery import load_auto_layout_config
from restaurant_ai.pipeline.engine import CameraEngine
from restaurant_ai.pipeline.service import CameraService
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.table_mapping.overrides import load_override, override_path
from tests.unit.service_fakes import SeatedGuest, camera, frames, service_config, write_video
from tests.unit.test_api import make_context

KEY, PIPELINE = "cmd-key", "restaurant-01"


def base_layout() -> CameraLayout:
    return load_layout(layout_path("cam01"))


def one_table(layout: CameraLayout) -> CameraLayout:
    """The layout with its first table only (what an editor might send)."""
    data = json.loads(layout.model_dump_json())
    data["tables"] = data["tables"][:1]
    data["zones"] = []
    return CameraLayout.model_validate(data)


def make_service(tmp_path: Path, name: str = "clip.avi") -> CameraService:
    cam = camera(write_video(tmp_path / name, seconds=6), loop=True, speed=1.0)
    service = CameraService(
        cam,
        service_config(tmp_path, live_frames=True),
        layout=base_layout(),
        detector=SeatedGuest(),
        source=build_source(cam),
        privacy=PrivacyFilter(),
        timer_scale=0.1,
    )
    return service.start()


def wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.05)


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[tuple[ApiContext, CommandHandler, list[CameraService]]]:
    service = make_service(tmp_path)
    ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
    started: list[CameraService] = [service]

    def start(camera_id: str) -> CameraService:
        new = make_service(tmp_path, f"clip{len(started)}.avi")
        started.append(new)
        return new

    handler = CommandHandler(ctx, start_service=start, overrides_dir=tmp_path / "overrides")
    wait_for(lambda: service.live_state() is not None)
    try:
        yield ctx, handler, started
    finally:
        for s in started:
            s.stop()


def run(
    handler: CommandHandler, name: str, camera_id: str | None = "cam01", **kw: Any
) -> CommandResult:
    command = Command(
        command_id=f"c-{time.monotonic_ns()}",
        name=name,  # type: ignore[arg-type]
        camera_id=camera_id,
        issued_at=datetime.now(UTC),
        **kw,
    )
    return asyncio.run(handler.handle(command))


class TestHandler:
    def test_status(self, setup: Any) -> None:
        _, handler, _ = setup
        result = run(handler, "status", None)
        assert result.status == "done" and result.result is not None
        cams = {c["camera_id"]: c for c in result.result["cameras"]}
        assert cams["cam01"]["status"] == "running"
        assert cams["cam01"]["layout_hash"] == base_layout().content_hash()
        assert cams["cam09"]["status"] == "not_running"  # configured, not started

    def test_override_applied_saved_and_cleared(self, setup: Any, tmp_path: Path) -> None:
        _, handler, (service, *_) = setup
        new = one_table(base_layout())
        result = run(
            handler, "set_layout_override", args={"layout": json.loads(new.model_dump_json())}
        )
        assert result.status == "done", result
        assert result.result == {"layout_hash": new.content_hash(), "applied": True}
        assert service.layout is not None and service.layout.content_hash() == new.content_hash()
        wait_for(lambda: (s := service.live_state()) is not None and len(s.tables) == 1)
        saved = load_override("cam01", tmp_path / "overrides")
        assert saved is not None and saved.content_hash() == new.content_hash()
        wait_for(lambda: _versions(tmp_path / "db.sqlite") >= 2)  # a new layout version stored

        cleared = run(handler, "clear_layout_override")
        assert cleared.status == "done" and cleared.result is not None
        assert cleared.result == {"layout_hash": base_layout().content_hash(), "removed": True}
        assert not override_path("cam01", tmp_path / "overrides").exists()
        wait_for(
            lambda: (
                (s := service.live_state()) is not None
                and len(s.tables) == len(base_layout().tables)
            )
        )

    def test_invalid_layouts_are_refused(self, setup: Any) -> None:
        _, handler, (service, *_) = setup
        bad = json.loads(base_layout().model_dump_json())
        bad["tables"][0]["polygon"] = [[0.1, 0.1], [0.2, 0.2]]
        r = run(handler, "set_layout_override", args={"layout": bad})
        assert (
            r.status == "refused" and r.code == "invalid_layout" and "polygon" in (r.message or "")
        )
        other = json.loads(base_layout().model_dump_json()) | {"camera_id": "cam02"}
        r = run(handler, "set_layout_override", args={"layout": other})
        assert r.code == "invalid_layout" and "cam02" in (r.message or "")
        assert (
            run(handler, "set_layout_override", camera_id="nope", args={}).code == "unknown_camera"
        )
        assert service.layout is not None
        assert service.layout.content_hash() == base_layout().content_hash()  # unchanged

    def test_reset_needs_an_automatic_layout(self, setup: Any) -> None:
        _, handler, _ = setup
        r = run(handler, "reset_auto_layout")
        assert r.status == "refused" and r.code == "not_automatic"

    def test_reference_picture(self, setup: Any) -> None:
        _, handler, _ = setup
        r = run(handler, "reference_picture")
        assert r.status == "done" and r.result is not None
        jpeg = base64.b64decode(r.result["jpeg_base64"])
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert image is not None and image.shape[:2] == (r.result["height"], r.result["width"])
        assert r.result["width"] <= 1280 and r.result["faces_blurred"] is True

    def test_stop_and_start(self, setup: Any) -> None:
        ctx, handler, started = setup
        stopped = run(handler, "stop_camera")
        assert stopped.result == {"camera_status": "stopped"}
        assert started[0].health()["status"] == "stopped"
        assert run(handler, "reference_picture").code == "camera_not_running"
        assert run(handler, "reset_auto_layout").code == "camera_not_running"
        restarted = run(handler, "start_camera")
        assert restarted.status == "done" and restarted.result is not None
        assert restarted.result["already_running"] is False
        assert ctx.services["cam01"] is started[1]
        wait_for(lambda: started[1].live_state() is not None)
        again = run(handler, "start_camera")
        assert again.result is not None and again.result["already_running"] is True

    def test_expired(self, setup: Any) -> None:
        _, handler, _ = setup
        r = run(handler, "status", None, expires_at=datetime.now(UTC) - timedelta(seconds=1))
        assert r.status == "refused" and r.code == "expired"


def _versions(db: Path) -> int:
    if not db.exists():
        return 0
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM config_versions").fetchone()[0])
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


class TestEngine:
    def test_discovery_never_replaces_an_override(self) -> None:
        """Automatic layout: the server's layout stays; clearing returns to discovery."""
        auto = load_auto_layout_config().model_copy(update={"enabled": True})
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), timer_scale=0.1, auto_layout=auto)
        override = one_table(base_layout())
        fs = list(frames(60))
        for f in fs[:10]:
            engine.process(f)
        assert engine.set_layout_override(override, fs[10].timestamp) == override.content_hash()
        for f in fs[10:50]:
            engine.process(f)
            assert engine.layout is not None
            assert engine.layout.content_hash() == override.content_hash()
        assert engine.view_warning is None
        cleared = engine.clear_layout_override(fs[50].timestamp)
        assert engine.override is None
        assert engine.layout is not None
        assert cleared == (engine.layout.content_hash() if engine.layout.tables else None)
        engine.reset_auto_layout(fs[51].timestamp)  # allowed: automatic layout
        assert engine.layout is not None and engine.layout.tables == ()
        with pytest.raises(ValueError, match="camera"):
            engine.set_layout_override(
                override.model_copy(update={"camera_id": "cam02"}), fs[52].timestamp
            )

    def test_hand_drawn_engine_returns_to_its_file(self) -> None:
        engine = CameraEngine("cam01", 3.0, base_layout(), SeatedGuest(), timer_scale=0.1)
        fs = list(frames(10))
        engine.process(fs[0])
        engine.set_layout_override(one_table(base_layout()), fs[1].timestamp)
        assert engine.clear_layout_override(fs[2].timestamp) == base_layout().content_hash()
        with pytest.raises(ValueError, match="automatically"):
            engine.reset_auto_layout(fs[3].timestamp)


class TestEndToEnd:
    def test_a_layout_from_the_server_reaches_the_live_state(self, tmp_path: Path) -> None:
        """Plan acceptance: a table moved in the editor is reflected in the live output."""
        service = make_service(tmp_path)
        ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
        server = ReferenceServer({KEY: PIPELINE})
        new = one_table(base_layout())
        try:
            wait_for(lambda: service.live_state() is not None)
            with running(server.app) as url:
                cfg = BridgeConfig(
                    version=1,
                    enabled=True,
                    server_url=url,
                    pipeline_id=PIPELINE,
                    poll_interval_s=0.05,
                    live_interval_s=0.05,
                )
                handler = CommandHandler(ctx, overrides_dir=tmp_path / "overrides")
                bridge = Bridge(cfg, ctx, KEY, timezone="UTC", commands=handler)
                result: list[CommandResult] = []

                async def main() -> None:
                    await bridge.start()
                    try:
                        for _ in range(200):
                            if PIPELINE in server.links:
                                break
                            await asyncio.sleep(0.05)
                        command = Command(
                            command_id="edit-1",
                            name="set_layout_override",
                            camera_id="cam01",
                            issued_at=datetime.now(UTC),
                            args={"layout": json.loads(new.model_dump_json())},
                        )
                        result.append(
                            await asyncio.to_thread(server.command, PIPELINE, command, 15)
                        )
                        for _ in range(200):  # the live state and the layout event arrive
                            store = server.store(PIPELINE)
                            live = store.live
                            event = any(
                                getattr(m, "layout_hash", None) == new.content_hash()
                                and m.type == "layout_version"
                                for m in store.appended.values()
                            )
                            if (
                                live is not None
                                and live.cameras[0].layout_hash == new.content_hash()
                                and event
                            ):
                                break
                            await asyncio.sleep(0.05)
                    finally:
                        await bridge.stop()

                asyncio.run(main())
            assert result[0].status == "done"
            store = server.store(PIPELINE)
            assert store.live is not None
            cam = store.live.cameras[0]
            assert cam.layout_hash == new.content_hash() and len(cam.tables) == 1
            assert cam.layout_source == "hand-drawn"
            versions = [m for m in store.appended.values() if m.type == "layout_version"]
            assert any(m.layout_hash == new.content_hash() for m in versions)
        finally:
            service.stop()


class TestLiveConsistency:
    def test_hash_and_tables_come_from_the_same_snapshot(self, tmp_path: Path) -> None:
        """Between a layout command and the next frame, the engine's layout is already
        new while the last live state still has the old tables: a message must not mix
        them (found by the end-to-end test)."""
        from dataclasses import replace

        from restaurant_ai.api.routes.occupancy import camera_occupancy
        from tests.unit.test_api import FakeService

        engine = CameraEngine("cam01", 3.0, base_layout(), SeatedGuest(), timer_scale=0.1)
        out = engine.process(next(iter(frames(1))))
        live = _live_state(out)
        live = replace(live, layout=base_layout())
        service = FakeService("cam01", live)
        service.layout = one_table(base_layout())  # type: ignore[assignment]  # already switched
        ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
        cam = camera_occupancy(ctx, "cam01")
        assert cam.layout_hash == base_layout().content_hash()
        assert len(cam.tables) == len(base_layout().tables)


def _live_state(out: Any) -> Any:
    from tests.unit.test_api import live_state

    return live_state(out)


def test_live_check_tools_work_end_to_end(tmp_path: Path) -> None:
    """The flow of the user's live check: reference server, the bridge in a running
    pipeline, and ``send_command.py`` (route ``/reference/{pipeline}/command``)."""
    import os
    import subprocess
    import sys
    import threading

    import httpx

    service = make_service(tmp_path)
    ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
    server = ReferenceServer({KEY: PIPELINE})
    script = Path(__file__).resolve().parents[2] / "scripts" / "contract" / "send_command.py"
    try:
        wait_for(lambda: service.live_state() is not None)
        with running(server.app) as url:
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
            stop = threading.Event()

            async def keep_running() -> None:
                await bridge.start()
                while not stop.is_set():
                    await asyncio.sleep(0.05)
                await bridge.stop()

            thread = threading.Thread(target=lambda: asyncio.run(keep_running()))
            thread.start()
            try:
                wait_for(lambda: PIPELINE in server.links, 15)
                env = {**os.environ, "PYTHONNOUSERSITE": "1"}
                picture = tmp_path / "ref.jpg"
                done = subprocess.run(
                    [
                        sys.executable,
                        str(script),
                        "--server",
                        url,
                        "--name",
                        "reference_picture",
                        "--camera",
                        "cam01",
                        "--out",
                        str(picture),
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                assert done.returncode == 0, done.stdout + done.stderr
                assert cv2.imread(str(picture)) is not None
                summary = subprocess.run(
                    [sys.executable, str(script), "--server", url, "--summary"],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                assert summary.returncode == 0 and '"linked": true' in summary.stdout
                assert "cam01: live" in summary.stdout
                missing = httpx.post(
                    f"{url}/reference/nobody/command",
                    timeout=10,
                    json=json.loads(
                        Command(
                            command_id="x", name="status", issued_at=datetime.now(UTC)
                        ).model_dump_json()
                    ),
                )
                assert missing.status_code == 409
            finally:
                stop.set()
                thread.join(30)
    finally:
        service.stop()
