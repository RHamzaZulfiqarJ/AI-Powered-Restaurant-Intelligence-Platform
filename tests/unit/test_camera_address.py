"""Module 3.17 — a network camera's address, changed while the pipeline runs.

``restaurant_ai.camera.address``: what was typed becomes a full address (an IP keeps the
scheme, login, path and query); only ``host:port`` is ever shown; ``.env`` gets exactly one
line changed. The commands ``camera_sources`` and ``set_camera_address`` on fake camera
services: the address is tried first and nothing changes when it fails; a running camera is
restarted; a stopped one starts only when asked; the full address (with its password)
appears in no result, message or log line. And the bridge sends its cameras again afterwards.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dotenv import dotenv_values

from restaurant_ai.api.context import ApiContext
from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.commands import CommandHandler
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.camera import address
from restaurant_ai.camera.address import AddressError, resolve, shown, store
from restaurant_ai.camera.config import CameraConfig, CamerasConfig, FileSourceConfig
from restaurant_ai.contract.v1 import Command, CommandResult
from restaurant_ai.core.secrets import get_secret
from tests.unit.test_api import make_context
from tests.unit.test_commands import base_layout

PASSWORD = "S3cr%23t!p@ss"  # as written in a URL: # is %23
OLD = f"rtsp://admin:{PASSWORD}@192.168.1.23:554/Streaming/Channels/101?transport=tcp"


# ---------------------------------------------------------------------- resolve and shown


class TestResolve:
    def test_an_ip_keeps_everything_else(self) -> None:
        assert resolve("192.168.1.40", OLD) == (
            f"rtsp://admin:{PASSWORD}@192.168.1.40:554/Streaming/Channels/101?transport=tcp"
        )

    def test_an_ip_and_port(self) -> None:
        new = resolve(" 10.0.0.7:8554 ", OLD)
        assert new.startswith(f"rtsp://admin:{PASSWORD}@10.0.0.7:8554/Streaming/")

    def test_no_port_in_the_old_address_stays_without(self) -> None:
        assert resolve("10.0.0.9", "http://192.168.1.23/video") == "http://10.0.0.9/video"

    def test_ipv6_and_host_names(self) -> None:
        assert (
            resolve("[fe80::1]:8080", "http://192.168.1.23:80/video")
            == "http://[fe80::1]:8080/video"
        )
        assert resolve("fe80::2", "http://192.168.1.23:80/video") == "http://[fe80::2]:80/video"
        assert resolve("cam-3.local", OLD).startswith(f"rtsp://admin:{PASSWORD}@cam-3.local:554/")

    def test_a_full_address_replaces_it(self) -> None:
        assert resolve("HTTP://192.168.1.50:8080/video", OLD) == "http://192.168.1.50:8080/video"
        assert resolve("rtsps://u:p@cam.local/live", None) == "rtsps://u:p@cam.local/live"

    @pytest.mark.parametrize(
        ("typed", "fragment"),
        [
            ("", "Enter"),
            ("ftp://192.168.1.4/x", "must start with"),
            ("rtsp://192.168.1.4:99999/x", "port"),
            ("192.168.1.4:0", "port"),
            ("192.168.1.4:abc", "port"),
            ("192.168.1.4/video", "full address"),
            ("user@192.168.1.4", "full address"),
            ("bad host!", "cannot contain"),
            ("rtsp://192.168.1.4/a b", "cannot contain"),
            ("rtsp://192.168.1.4/'x'", "cannot contain"),
            ("rtsp://admin:pa#ss@192.168.1.4/x", "%23"),
            ('192.168.1.4"', "cannot contain"),
            ("-bad-.local", "not a valid"),
            ("rtsp:///nohost", "not a valid"),
            ("x" * 3000, "too long"),
        ],
    )
    def test_refused(self, typed: str, fragment: str) -> None:
        with pytest.raises(AddressError, match=fragment):
            resolve(typed, OLD)

    def test_an_ip_alone_needs_an_address_to_keep(self) -> None:
        with pytest.raises(AddressError, match="full address"):
            resolve("192.168.1.4", None)

    def test_errors_never_repeat_the_login(self) -> None:
        with pytest.raises(AddressError) as caught:
            resolve(f"rtsp://admin:{PASSWORD}@bad_host!/x", OLD)
        assert PASSWORD not in str(caught.value)

    def test_shown_is_host_and_port_only(self) -> None:
        assert shown(OLD).text == "192.168.1.23:554"
        assert shown("http://cam.local/video").text == "cam.local:80"
        assert shown("http://[fe80::1]:8080/v").text == "[fe80::1]:8080"
        assert PASSWORD not in repr(shown(OLD))


# ---------------------------------------------------------------------- store


class TestStore:
    def test_one_line_changes(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CAM01_URL", OLD)
        env = tmp_path / ".env"
        env.write_text(
            "# cameras\nRAI_SERVER_KEY=abc\nCAM01_URL=rtsp://old/x\nOTHER='y z'\n", encoding="utf-8"
        )
        new = f"rtsp://admin:{PASSWORD}@192.168.1.40:554/s?x=1&y=$HOME"
        store("CAM01_URL", new, env)
        lines = env.read_text(encoding="utf-8").splitlines()
        assert lines == ["# cameras", "RAI_SERVER_KEY=abc", f"CAM01_URL='{new}'", "OTHER='y z'"]
        assert dotenv_values(env)["CAM01_URL"] == new  # read back exactly, nothing expanded
        assert os.environ["CAM01_URL"] == new and get_secret("CAM01_URL") == new
        assert not list(tmp_path.glob(".env.*.tmp"))

    def test_appended_and_repeats_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CAM02_URL", "x")
        env = tmp_path / ".env"
        store("CAM02_URL", "http://10.0.0.1:8080/video", env)  # no file yet
        assert env.read_text(encoding="utf-8") == "CAM02_URL='http://10.0.0.1:8080/video'\n"
        env.write_text("export CAM02_URL=a\nA=1\nCAM02_URL = b\n", encoding="utf-8")
        store("CAM02_URL", "http://10.0.0.2/video", env)
        assert dotenv_values(env) == {"CAM02_URL": "http://10.0.0.2/video", "A": "1"}

    def test_refuses_what_would_break_the_line(self, tmp_path: Path) -> None:
        with pytest.raises(AddressError):
            store("CAM01_URL", "rtsp://x/'\nEVIL=1", tmp_path / ".env")
        with pytest.raises(AddressError):
            store("lower", "rtsp://x/", tmp_path / ".env")
        assert not (tmp_path / ".env").exists()


# ---------------------------------------------------------------------- the commands


class FakeService:
    """Enough of a camera service: health, stop."""

    def __init__(self, camera_id: str) -> None:
        self.camera_id, self.status, self.stops = camera_id, "running", 0
        self.layout = None

    def health(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "camera_status": "connected" if self.status == "running" else None,
        }

    def stop(self) -> None:
        self.stops += 1
        self.status = "stopped"


class Setup:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, works: bool = True
    ) -> None:
        monkeypatch.setenv("CAM01_URL", OLD)
        monkeypatch.setenv("CAM09_URL", "http://10.9.9.9:8080/video")
        self.env = tmp_path / ".env"
        self.env.write_text(
            f"CAM01_URL='{OLD}'\nCAM09_URL=http://10.9.9.9:8080/video\n", encoding="utf-8"
        )
        self.running = FakeService("cam01")
        self.context: ApiContext = make_context(
            tmp_path / "db.sqlite", base_layout(), {"cam01": self.running}
        )
        self.started: list[str] = []
        self.tried: list[str] = []
        self.works = works

        def start(camera_id: str) -> Any:  # a FakeService: enough of ServiceLike here
            self.started.append(camera_id)
            return FakeService(camera_id)

        def probe(url: str, timeout_s: float) -> bool:
            assert timeout_s == 10.0
            self.tried.append(url)
            return self.works

        self.handler = CommandHandler(
            self.context, start_service=start, probe=probe, env_file=self.env
        )

    def run(self, name: str, camera_id: str | None = None, **args: Any) -> CommandResult:
        command = Command(
            command_id=f"c-{name}-{len(self.tried)}-{len(self.started)}",
            name=name,  # type: ignore[arg-type]
            camera_id=camera_id,
            args=args,
            issued_at=datetime.now(UTC),
        )
        return asyncio.run(self.handler.handle(command))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    return Setup(tmp_path, monkeypatch)


class TestCommands:
    def test_sources_lists_network_cameras_without_secrets(self, setup: Setup) -> None:
        result = setup.run("camera_sources")
        assert result.status == "done" and result.result is not None
        cams = {c["camera_id"]: c for c in result.result["cameras"]}
        assert cams["cam01"] == {
            "camera_id": "cam01", "name": "Main room", "branch_id": "b1", "running": True,
            "camera_status": "connected", "address": "192.168.1.23:554", "scheme": "rtsp",
        }  # fmt: skip
        assert cams["cam09"]["running"] is False and cams["cam09"]["address"] == "10.9.9.9:8080"
        assert PASSWORD not in result.model_dump_json() and "admin" not in result.model_dump_json()

    def test_sources_skip_cameras_that_are_not_network_cameras(self, setup: Setup) -> None:
        clip = CameraConfig(camera_id="clip", branch_id="b1", name="Clip",
                            source=FileSourceConfig(path="x.mp4"))  # fmt: skip
        setup.context.cameras = CamerasConfig(
            version=1, cameras=(*setup.context.cameras.cameras, clip)
        )
        result = setup.run("camera_sources")
        assert result.result is not None
        assert "clip" not in {c["camera_id"] for c in result.result["cameras"]}
        refused = setup.run("set_camera_address", "clip", address="10.0.0.1")
        assert (refused.status, refused.code) == ("refused", "not_network_camera")

    def test_a_running_camera_is_tried_saved_and_restarted(
        self, setup: Setup, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.DEBUG)
        result = setup.run("set_camera_address", "cam01", address="192.168.1.40")
        assert result.status == "done", result
        new = OLD.replace("192.168.1.23", "192.168.1.40")
        assert setup.tried == [new]
        assert dotenv_values(setup.env)["CAM01_URL"] == new
        assert dotenv_values(setup.env)["CAM09_URL"] == "http://10.9.9.9:8080/video"
        assert get_secret("CAM01_URL") == new
        assert setup.running.stops == 1 and setup.started == ["cam01"]
        assert result.result == {
            "address": "192.168.1.40:554",
            "restarted": True,
            "started": False,
            "camera_status": "connected",
        }
        everything = result.model_dump_json() + caplog.text
        assert PASSWORD not in everything and "Streaming" not in everything
        assert "192.168.1.40:554" in caplog.text

    def test_nothing_changes_when_there_is_no_picture(self, setup: Setup) -> None:
        setup.works = False
        before = setup.env.read_text(encoding="utf-8")
        result = setup.run("set_camera_address", "cam01", address="192.168.1.41")
        assert (result.status, result.code) == ("refused", "no_picture")
        assert result.message is not None and "192.168.1.41:554" in result.message
        assert PASSWORD not in result.message
        assert setup.env.read_text(encoding="utf-8") == before and get_secret("CAM01_URL") == OLD
        assert setup.running.stops == 0 and setup.started == []

    def test_saving_without_trying(self, setup: Setup) -> None:
        setup.works = False
        result = setup.run("set_camera_address", "cam01", address="192.168.1.42", test=False)
        assert result.status == "done" and setup.tried == []
        assert "192.168.1.42" in get_secret("CAM01_URL")

    def test_a_stopped_camera_starts_only_when_asked(self, setup: Setup) -> None:
        kept = setup.run("set_camera_address", "cam09", address="10.9.9.10")
        assert kept.result == {
            "address": "10.9.9.10:8080",
            "restarted": False,
            "started": False,
            "camera_status": None,
        }
        assert setup.started == [] and "cam09" not in setup.context.services
        started = setup.run(
            "set_camera_address", "cam09", address="http://10.9.9.11:8080/video", start=True
        )
        assert started.result is not None and started.result["started"] is True
        assert setup.started == ["cam09"] and "cam09" in setup.context.services
        assert dotenv_values(setup.env)["CAM09_URL"] == "http://10.9.9.11:8080/video"

    @pytest.mark.parametrize(
        "args", [{}, {"address": 5}, {"address": "not an ip!"}, {"address": "ftp://x/y"}]
    )
    def test_invalid_addresses(self, setup: Setup, args: dict[str, Any]) -> None:
        result = setup.run("set_camera_address", "cam01", **args)
        assert (result.status, result.code) == ("refused", "invalid_address")
        assert setup.tried == [] and get_secret("CAM01_URL") == OLD

    def test_unknown_camera(self, setup: Setup) -> None:
        result = setup.run("set_camera_address", "nope", address="10.0.0.1")
        assert (result.status, result.code) == ("refused", "unknown_camera")


# ---------------------------------------------------------------------- the bridge


def test_the_bridge_sends_its_cameras_again_after_a_change(setup: Setup) -> None:
    bridge = Bridge(BridgeConfig(version=1, server_url="http://127.0.0.1:9"), setup.context, "key",
                    timezone="UTC", commands=setup.handler)  # fmt: skip
    bridge._cameras_sent = True
    data: dict[str, Any] = {
        "type": "command",
        "command_id": "x1",
        "name": "camera_sources",
        "issued_at": datetime.now(UTC).isoformat(),
    }
    assert asyncio.run(bridge.answer(data)).status == "done"
    assert bridge._cameras_sent is True  # only looked
    data = {
        **data,
        "command_id": "x2",
        "name": "set_camera_address",
        "camera_id": "cam01",
        "args": {"address": "10.1.1.1"},
    }
    assert asyncio.run(bridge.answer(data)).status == "done"
    assert bridge._cameras_sent is False


def test_the_default_env_file_is_the_projects() -> None:
    assert (
        address.env_path().name == ".env" and address.env_path().parent == Path(__file__).parents[2]
    )
    assert json.dumps(address.DEFAULT_PORTS)  # documented defaults are plain data


def test_the_simulator_can_play_a_network_camera() -> None:
    """The browser tests use it: listed, refused (no picture, bad address), then changed."""
    from restaurant_ai.contract.recording import Recording
    from restaurant_ai.contract.simulator import Simulator, SimulatorConfig
    from restaurant_ai.core.paths import project_root

    recording = Recording.load(project_root() / "contracts" / "recordings" / "stock_4385.jsonl")

    def run(sim: Simulator, name: str, camera: str | None = None, **args: Any) -> CommandResult:
        command = Command(command_id=f"s-{name}-{len(args)}", name=name, camera_id=camera,  # type: ignore[arg-type]
                          args=args, issued_at=datetime.now(UTC))  # fmt: skip
        return sim._carry_out(command)

    plain = Simulator(recording, SimulatorConfig("http://x", "k", "p"))
    assert run(plain, "camera_sources").result == {"cameras": []}
    assert run(plain, "set_camera_address", "ipcam", address="10.0.0.1").code == "unknown_camera"

    sim = Simulator(recording, SimulatorConfig("http://x", "k", "p", network_camera=True))
    (cam,) = run(sim, "camera_sources").result["cameras"]  # type: ignore[index]
    assert (cam["camera_id"], cam["address"], cam["running"]) == (
        "ipcam",
        "192.168.1.23:554",
        False,
    )
    assert run(sim, "set_camera_address", "ipcam", address="192.0.2.9").code == "no_picture"
    assert run(sim, "set_camera_address", "ipcam", address="nope!").code == "invalid_address"
    changed = run(sim, "set_camera_address", "ipcam", address="192.168.1.40")
    assert changed.status == "done" and changed.result is not None
    assert changed.result["address"] == "192.168.1.40:554"
    (cam,) = run(sim, "camera_sources").result["cameras"]  # type: ignore[index]
    assert cam["address"] == "192.168.1.40:554" and "not-a-password" not in json.dumps(cam)


def test_the_real_probe_reads_a_frame_or_gives_up(tmp_path: Path) -> None:
    """The default probe (OpenCV/FFmpeg): a frame from a readable source; False, within
    about the timeout, for an address nothing answers at (192.0.2.x is reserved for docs)."""
    import time

    from tests.unit.service_fakes import write_video

    video = write_video(tmp_path / "clip.avi", seconds=1)
    assert address.probe(str(video), 5.0) is True
    started = time.monotonic()
    assert address.probe("rtsp://192.0.2.1:554/none", 2.0) is False
    assert time.monotonic() - started < 15  # gives up; never hangs


def test_the_real_probe_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """An OpenCV error's text could hold the address: the probe answers False instead."""

    def broken(*_: Any) -> Any:
        raise RuntimeError(f"cannot open {OLD}")

    monkeypatch.setattr(address.cv2, "VideoCapture", broken)
    assert address.probe(OLD, 1.0) is False
