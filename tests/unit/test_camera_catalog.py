"""Choosing cameras at start-up: selection, listing, webcam discovery (Module 3.3)."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from restaurant_ai.camera.catalog import (
    CameraSelectionError,
    WebcamProbe,
    describe_cameras,
    probe_webcams,
    select_cameras,
    source_problems,
    source_warnings,
)
from restaurant_ai.camera.config import (
    CameraConfig,
    CamerasConfig,
    RtspSourceConfig,
    WebcamSourceConfig,
    load_cameras_config,
)


def config(*, clip_enabled: bool = True) -> CamerasConfig:
    clip = load_cameras_config().get("cam01").model_copy(update={"enabled": clip_enabled})
    return CamerasConfig(
        version=1,
        cameras=(
            clip,
            CameraConfig(camera_id="webcam", branch_id="b1", name="Webcam", enabled=False,
                         source=WebcamSourceConfig(index=1)),
            CameraConfig(camera_id="ipcam", branch_id="b1", name="Phone", enabled=False,
                         source=RtspSourceConfig(url_env="RAI_TEST_IPCAM_URL")),
        ),
    )  # fmt: skip


class TestSelect:
    def test_default_is_the_enabled_cameras(self) -> None:
        assert select_cameras(config(), None) == ["cam01"]
        assert select_cameras(config(), []) == ["cam01"]

    def test_any_configured_camera_can_be_chosen_enabled_or_not(self) -> None:
        assert select_cameras(config(), ["webcam"]) == ["webcam"]
        assert select_cameras(config(), ["ipcam", "cam01", "ipcam"]) == ["ipcam", "cam01"]

    def test_unknown_camera_names_the_options(self) -> None:
        with pytest.raises(CameraSelectionError, match=r"nope.*cam01, webcam, ipcam"):
            select_cameras(config(), ["webcam", "nope"])

    def test_nothing_enabled_asks_for_a_choice(self) -> None:
        with pytest.raises(CameraSelectionError, match="--camera"):
            select_cameras(config(clip_enabled=False), None)

    def test_shipped_config_offers_clip_webcam_and_network_camera(self) -> None:
        cams = {c.camera_id: c for c in load_cameras_config().cameras}
        assert {"cam01", "webcam", "ipcam"} <= set(cams)
        assert cams["webcam"].source.type == "webcam" and not cams["webcam"].enabled
        assert cams["ipcam"].source.type == "rtsp" and not cams["ipcam"].enabled


def test_source_problems_are_found_before_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAI_TEST_IPCAM_URL", raising=False)
    cfg = config()
    (problem,) = source_problems(cfg, ["cam01", "webcam", "ipcam"])
    assert problem.startswith("ipcam: its stream URL is not set")
    assert "RAI_TEST_IPCAM_URL=http://" in problem  # tells the user what to add
    monkeypatch.setenv("RAI_TEST_IPCAM_URL", "http://192.168.1.23:8080/video")
    assert source_problems(cfg, ["ipcam"]) == []
    missing = cfg.cameras[0].source.model_copy(update={"path": "data/raw/nope.mp4"})
    gone = CamerasConfig(
        version=1, cameras=(cfg.cameras[0].model_copy(update={"source": missing}),)
    )
    assert "video file not found" in source_problems(gone, ["cam01"])[0]


@pytest.mark.parametrize(
    ("url", "warned"),
    [
        ("http://10.245.119.165:8080/", True),  # the app's web page (seen 2026-12-08)
        ("http://10.245.119.165:8080", True),
        ("http://10.245.119.165:8080/video", False),
        ("http://192.168.1.5/videostream.cgi?user=a", False),
        ("rtsp://admin:pw@192.168.1.50:554/", False),  # RTSP: the root is a valid stream
    ],
)
def test_warns_about_an_http_address_without_a_path(
    monkeypatch: pytest.MonkeyPatch, url: str, warned: bool
) -> None:
    monkeypatch.setenv("RAI_TEST_IPCAM_URL", url)
    warnings = source_warnings(config(), ["cam01", "webcam", "ipcam"])
    assert bool(warnings) is warned
    if warned:
        assert "http://10.245.119.165:8080/video" in warnings[0] and "pw" not in warnings[0]


class TestDescribe:
    def test_lists_every_camera_without_secrets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RAI_TEST_IPCAM_URL", "rtsp://admin:hunter2@10.0.0.9/live")
        text = describe_cameras(config())
        assert "hunter2" not in text and "rtsp://" not in text
        lines = {line.split()[0]: line for line in text.splitlines() if line[:1].isalnum()}
        assert "yes" in lines["cam01"] and "5" in lines["cam01"]  # 5 mapped tables
        assert "device #1" in lines["webcam"] and "counts only" in lines["webcam"]
        assert "RAI_TEST_IPCAM_URL (set)" in lines["ipcam"]

    def test_missing_url_is_flagged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("RAI_TEST_IPCAM_URL", raising=False)
        assert "(NOT SET)" in describe_cameras(config())


class FakeCapture:
    def __init__(self, opened: bool, frame: Any) -> None:
        self.opened, self.frame, self.released = opened, frame, False

    def isOpened(self) -> bool:  # noqa: N802 - OpenCV's name
        return self.opened

    def read(self) -> tuple[bool, Any]:
        return self.frame is not None, self.frame

    def release(self) -> None:
        self.released = True


def test_probe_reports_working_devices_and_releases_all() -> None:
    devices = {
        0: FakeCapture(True, np.zeros((720, 1280, 3), np.uint8)),
        1: FakeCapture(True, None),  # opens but gives no frame (in use elsewhere)
        2: FakeCapture(False, None),
        3: FakeCapture(True, np.zeros((480, 640, 3), np.uint8)),
    }
    found = probe_webcams(3, opener=lambda i: devices[i])  # type: ignore[arg-type,return-value]
    assert found == [WebcamProbe(0, 1280, 720), WebcamProbe(3, 640, 480)]
    assert all(d.released for d in devices.values())
