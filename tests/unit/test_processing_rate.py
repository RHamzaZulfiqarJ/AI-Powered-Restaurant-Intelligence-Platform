"""Module 4.1 — processing-rate settings: drawing at display size keeps faces covered,
the table learning keeps its pace at any processing rate, the thread switch interval,
and the profiler's setting overrides."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from scripts.measure.profile_fps import parse_overrides, profile_config

from restaurant_ai.annotation.privacy import face_region
from restaurant_ai.api import create_app
from restaurant_ai.camera.sources import build_source
from restaurant_ai.detection.types import BoundingBox, Detection, Keypoints
from restaurant_ai.layout_discovery import LayoutDiscovery
from restaurant_ai.pipeline.engine import CameraEngine
from restaurant_ai.pipeline.render import scale_detection
from restaurant_ai.pipeline.service import CameraService
from tests.unit.service_fakes import SeatedGuest, camera, frames, service_config, write_video
from tests.unit.test_layout_discovery import Furniture, auto_cfg
from tests.unit.test_live_video import SpyPrivacy, context, parts


def test_scale_detection_scales_box_and_keypoints() -> None:
    kp = Keypoints(np.full((17, 2), 100.0, np.float32), np.full(17, 0.9, np.float32))
    det = Detection(0, "person", 0.8, BoundingBox(10, 20, 110, 220), kp)
    small = scale_detection(det, 0.5)
    assert small.box == BoundingBox(5, 10, 55, 110)
    assert small.keypoints is not None and float(small.keypoints.xy[0, 0]) == 50.0
    assert small.confidence == 0.8 and small.keypoints.confidence[0] == pytest.approx(0.9)


def stream_one(tmp_path: Path, **config: Any) -> tuple[np.ndarray, SpyPrivacy]:
    """One streamed picture of a 1920x1080 camera; the spy paints head regions magenta."""
    clip = write_video(tmp_path / "clip.avi", seconds=6, size=(1920, 1080))
    cam = camera(clip, speed=1.0, loop=True)
    spy = SpyPrivacy()
    service = CameraService(
        cam, service_config(tmp_path, live_frames=True, **config), layout=None,
        detector=SeatedGuest(), source=build_source(cam), privacy=spy, timer_scale=0.1,
    )  # fmt: skip
    service.start()
    try:
        time.sleep(1.0)
        with TestClient(create_app(context({"cam01": service}, tmp_path))) as c:
            r = c.get("/stream/cam01", params={"max_frames": 2})
            assert r.status_code == 200
            (_, _first), (_, second) = parts(r.content)
    finally:
        service.stop()
    decoded = cv2.imdecode(np.frombuffer(second, np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    return np.asarray(decoded, dtype=np.uint8), spy


@pytest.mark.parametrize("small", [True, False])
def test_faces_are_covered_when_drawing_at_display_size(tmp_path: Path, small: bool) -> None:
    image, spy = stream_one(tmp_path, draw_at_stream_size=small, stream_max_width=1280)
    h, w = image.shape[:2]
    assert (w, h) == (1280, 720)  # the picture that leaves is the same size either way
    assert spy.calls >= 1
    person = Detection(0, "person", 0.9, BoundingBox(0.67 * w, 0.21 * h, 0.73 * w, 0.41 * h))
    head = face_region(person, w, h)
    assert head is not None
    cy, cx = int((head.y1 + head.y2) / 2), int((head.x1 + head.x2) / 2)
    b, g, r = (int(v) for v in image[cy, cx])
    assert r > 200 and b > 200 and g < 60  # the scaled head region was anonymised


def test_thread_switch_interval_is_applied(tmp_path: Path) -> None:
    clip = write_video(tmp_path / "clip.avi", seconds=2)
    before = sys.getswitchinterval()
    cam = camera(clip)
    service = CameraService(
        cam, service_config(tmp_path, thread_switch_ms=0.5, live_frames=False), layout=None,
        detector=SeatedGuest(), source=build_source(cam), privacy=None,
    )  # fmt: skip
    try:
        service.start()
        assert sys.getswitchinterval() == pytest.approx(0.0005)
    finally:
        service.stop()
        sys.setswitchinterval(before)


def run_engine(tmp_path: Path, step: float, n: int, **auto: float) -> tuple[CameraEngine, int]:
    """The automatic-layout engine over ``n`` frames ``step`` seconds apart; returns it
    and how often the layout was rebuilt."""
    engine = CameraEngine(
        "cam01", 1 / step, None, SeatedGuest(), Furniture(), timer_scale=0.1,
        db_path=tmp_path / f"db{step}.sqlite", auto_layout=auto_cfg().model_copy(update=auto),
        auto_state_path=tmp_path / f"auto{step}.json",
    )  # fmt: skip
    builds = 0
    original = LayoutDiscovery.update

    def counted(self: LayoutDiscovery, *args: Any) -> Any:
        nonlocal builds
        builds += 1
        return original(self, *args)

    LayoutDiscovery.update = counted  # type: ignore[method-assign]
    try:
        for f in frames(n, step=step):
            engine.process(f)
    finally:
        LayoutDiscovery.update = original  # type: ignore[method-assign]
    return engine, builds


def test_table_learning_keeps_its_pace_at_a_higher_rate(tmp_path: Path) -> None:
    pace = {"burst_interval_s": 0.33, "update_interval_s": 0.33}
    slow, slow_builds = run_engine(tmp_path, 1 / 3, 60, **pace)  # 20 s at 3 fps
    fast, fast_builds = run_engine(tmp_path, 1 / 15, 300, **pace)  # 20 s at 15 fps
    assert slow.layout is not None and fast.layout is not None
    assert [t.id for t in fast.layout.tables] == [t.id for t in slow.layout.tables] == ["A1"]
    assert fast.layout.content_hash() == slow.layout.content_hash()
    assert fast_builds <= slow_builds * 1.2  # not 5x the work at 5x the rate
    _, every_frame = run_engine(tmp_path, 1 / 15, 300, burst_interval_s=0.0)
    assert every_frame == 300  # 0 = every processed frame (the old behaviour)


def test_profiler_overrides() -> None:
    got = parse_overrides(
        ["service.thread_switch_ms=null", "auto.burst_interval_s=0", "service.x=word"]
    )
    assert got == {
        "service": {"thread_switch_ms": None, "x": "word"},
        "auto": {"burst_interval_s": 0},
    }
    with pytest.raises(SystemExit):
        parse_overrides(["thread_switch_ms=1"])


def test_profile_config_is_valid_and_applies_changes(tmp_path: Path) -> None:
    db = tmp_path / "profile.sqlite"
    config = profile_config(db, {"thread_switch_ms": None, "draw_at_stream_size": False})
    assert config.database == str(db) and not config.resume
    assert config.thread_switch_ms is None and not config.draw_at_stream_size
    assert profile_config(db, {}).thread_switch_ms == 0.5  # the configured value


def test_power_throttling_opt_out() -> None:
    from restaurant_ai.core.power import disable_power_throttling

    assert disable_power_throttling() is (sys.platform == "win32")


class CapturedError(Exception):
    pass


@pytest.mark.parametrize("half", [True, False])
def test_table_model_uses_quantize_not_deprecated_half(half: bool) -> None:
    """Ultralytics 8.4 warns on every call that passes 'half' (even False)."""
    import threading

    from restaurant_ai.detection.open_vocab import OpenVocabDetector, TableDetectorConfig

    seen: dict[str, Any] = {}

    class Model:
        def predict(self, **kwargs: Any) -> Any:
            seen.update(kwargs)
            raise CapturedError

    det = object.__new__(OpenVocabDetector)
    det.config, det.device, det.half = TableDetectorConfig(), "cuda:0", half
    det._model, det._lock = Model(), threading.Lock()
    with pytest.raises(CapturedError):
        det.predict(np.zeros((32, 32, 3), np.uint8))
    assert "half" not in seen
    assert seen.get("quantize") == (16 if half else None)
