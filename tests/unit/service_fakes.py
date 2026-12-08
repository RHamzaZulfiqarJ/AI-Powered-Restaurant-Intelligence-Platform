"""Shared fakes for the engine, service and API tests (Modules 3.2, 3.3)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.camera.config import CameraConfig, FileSourceConfig, ReconnectPolicy
from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.detection.types import (
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
)
from restaurant_ai.pipeline.config import ServiceConfig

W, H, FPS = 320, 180, 10
T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


class SeatedGuest:
    """Fake detector: one person on table T1's booth seat (cam01) while ``present``."""

    name = "fake"

    def __init__(self) -> None:
        self.present = True
        self.calls = 0
        self.fail_next = False

    def predict(self, frame: Image) -> DetectionResult:
        self.calls += 1
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("detector glitch")
        h, w = frame.shape[:2]
        people: tuple[Detection, ...] = ()
        if self.present:  # anchor 60 % down the box: (0.70, 0.33), inside T1-B1
            box = BoundingBox(0.67 * w, 0.21 * h, 0.73 * w, 0.41 * h)
            people = (Detection(0, "person", 0.9, box),)
        return DetectionResult(people, w, h, InferenceTiming(0, 1, 0), "fake")


def write_video(path: Path, seconds: int = 12, size: tuple[int, int] = (W, H)) -> Path:
    """Synthetic MJPG clip at 10 FPS (default 320x180)."""
    width, height = size
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), FPS, (width, height))
    assert writer.isOpened()
    for i in range(FPS * seconds):
        writer.write(np.full((height, width, 3), 40 + (i % 50), np.uint8))
    writer.release()
    return path


def camera(video: Path, *, speed: float = 4.0, loop: bool = False) -> CameraConfig:
    return CameraConfig(
        camera_id="cam01",
        branch_id="b1",
        name="test",
        source=FileSourceConfig(path=str(video), loop=loop, speed=speed, start_time=T0),
        processing_fps=3.0,
        reconnect=ReconnectPolicy(max_attempts=1),
    )


def service_config(tmp_path: Path, **kw: object) -> ServiceConfig:
    defaults: dict[str, object] = {
        "version": 1,
        "database": str(tmp_path / "db.sqlite"),
        "health_interval_s": 0.2,
        "metrics_interval_s": 0.5,
        "check_interval_s": 0.3,
        "warmup_s": 0.0,
        "no_frame_tick_s": 0.1,
    }
    return ServiceConfig.model_validate(defaults | kw)


def frames(n: int, start: datetime = T0, step: float = 1 / 3) -> Iterator[Frame]:
    for i in range(n):
        yield Frame(
            camera_id="cam01",
            sequence=i,
            timestamp=start + timedelta(seconds=i * step),
            captured_monotonic=float(i),
            image=np.zeros((H, W, 3), np.uint8),
        )
