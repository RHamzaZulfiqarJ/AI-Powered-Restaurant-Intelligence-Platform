"""Camera ingestion against real OpenCV: video file replay, unreachable RTSP, fault injection."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from restaurant_ai.camera.config import CameraConfig
from restaurant_ai.camera.reader import CameraReader
from restaurant_ai.camera.sources import OpenCvSource, build_source
from restaurant_ai.camera.types import CameraStatus, Image
from restaurant_ai.core.paths import data_dir

pytestmark = pytest.mark.integration

CLIP = data_dir() / "raw" / "public_mixkit" / "mixkit_4385-1080.mp4"  # 24 fps, 359 frames
START = datetime(2026, 1, 1, 19, 0, tzinfo=UTC)


def _require_clip() -> None:
    if not CLIP.is_file():
        pytest.skip(f"{CLIP} not available (public evaluation footage is not committed)")


def _camera(source: dict[str, Any], **reconnect: Any) -> CameraConfig:
    return CameraConfig.model_validate(
        {
            "camera_id": "cam01",
            "branch_id": "b1",
            "name": "it",
            "source": source,
            "reconnect": reconnect,
        }
    )


def test_file_replay_timestamps_follow_video_timeline() -> None:
    _require_clip()
    camera = _camera(
        {"type": "file", "path": str(CLIP), "speed": 8, "start_time": START.isoformat()}
    )
    seen = []
    with CameraReader(camera, build_source(camera)) as reader:
        for frame in reader.frames(poll_timeout=2):
            seen.append(frame)
            if len(seen) >= 20:
                break
    assert [f.sequence for f in seen] == sorted({f.sequence for f in seen})
    for frame in seen:
        assert frame.image.shape == (1080, 1920, 3)
        expected = START + timedelta(seconds=(frame.sequence - 1) / 24)
        assert abs((frame.timestamp - expected).total_seconds()) < 1e-6


def test_file_replay_ends() -> None:
    _require_clip()
    camera = _camera({"type": "file", "path": str(CLIP), "realtime": False})
    reader = CameraReader(camera, build_source(camera)).start()
    deadline = time.monotonic() + 60
    while reader.status is not CameraStatus.ENDED and time.monotonic() < deadline:
        time.sleep(0.05)
    reader.stop()
    health = reader.health()
    assert health.status is CameraStatus.ENDED
    assert health.frames_captured == 359


def test_unreachable_rtsp_fails_without_leaking_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("RAI_TEST_RTSP_URL", "rtsp://admin:S3cr3t@127.0.0.1:1/stream")
    camera = _camera(
        {"type": "rtsp", "url_env": "RAI_TEST_RTSP_URL", "open_timeout_s": 1, "read_timeout_s": 1},
        initial_delay_s=0.1,
        max_delay_s=0.2,
        jitter=0,
        max_attempts=2,
    )
    caplog.set_level(logging.DEBUG)
    started = time.monotonic()
    reader = CameraReader(camera, build_source(camera)).start()
    while not reader.status.is_terminal and time.monotonic() - started < 20:
        time.sleep(0.05)
    reader.stop()
    health = reader.health()
    assert health.status is CameraStatus.FAILED
    assert health.reconnect_attempts == 2
    assert "S3cr3t" not in (health.last_error or "")
    assert "S3cr3t" not in caplog.text
    assert "***@127.0.0.1" in caplog.text


class FlakySource(OpenCvSource):
    """Real file source that simulates a camera outage: reads fail for a window."""

    def __init__(self, path: str, fail_from: int, fail_reads: int) -> None:
        super().__init__(path, is_live=False, description="flaky")
        self._fail_from = fail_from
        self._remaining = fail_reads
        self.opens = 0

    def open(self) -> None:
        self.opens += 1
        super().open()

    def read(self) -> Image | None:
        if self.position >= self._fail_from and self._remaining > 0:
            self._remaining -= 1
            return None
        return super().read()


def test_simulated_outage_recovers_and_time_never_goes_backwards() -> None:
    _require_clip()
    camera = _camera(
        {"type": "file", "path": str(CLIP), "realtime": False, "start_time": START.isoformat()},
        initial_delay_s=0.05,
        max_delay_s=0.1,
        jitter=0,
        max_consecutive_read_failures=3,
    )
    source = FlakySource(str(CLIP), fail_from=100, fail_reads=6)
    timestamps = []
    with CameraReader(camera, source) as reader:
        for frame in reader.frames(poll_timeout=2):
            timestamps.append(frame.timestamp)
    assert source.opens >= 2  # outage forced at least one reopen
    assert timestamps == sorted(timestamps)
    assert reader.status is CameraStatus.ENDED
    # Final frame keeps its true position in the 15 s clip.
    assert timestamps[-1] - START == timedelta(seconds=358 / 24)
