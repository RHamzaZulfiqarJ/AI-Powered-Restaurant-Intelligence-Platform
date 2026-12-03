"""CameraReader behaviour with a scripted fake source (no video files, no network)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from restaurant_ai.camera.config import CameraConfig
from restaurant_ai.camera.reader import CameraReader
from restaurant_ai.camera.types import CameraStatus

from .camera_fakes import FakeSource, image

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
FAST_RECONNECT = {"initial_delay_s": 0.01, "max_delay_s": 0.02, "jitter": 0.0}


def camera(source: dict[str, Any] | None = None, **reconnect: Any) -> CameraConfig:
    return CameraConfig.model_validate(
        {
            "camera_id": "cam01",
            "branch_id": "b1",
            "name": "test",
            "source": source or {"type": "webcam", "index": 0},
            "reconnect": {**FAST_RECONNECT, **reconnect},
        }
    )


def file_camera(reconnect: dict[str, Any] | None = None, **overrides: Any) -> CameraConfig:
    source = {"type": "file", "path": "x.mp4", "realtime": False, "start_time": START.isoformat()}
    return camera({**source, **overrides}, **(reconnect or {}))


def wait_for(predicate: Any, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met in time")


class TestLiveSource:
    def test_frames_flow_with_wall_clock_timestamps(self) -> None:
        source = FakeSource([image(i) for i in range(3)], live=True)
        clock_values = iter(START + timedelta(seconds=i) for i in range(100))
        with CameraReader(camera(), source, clock=lambda: next(clock_values)) as reader:
            first = reader.latest(timeout=2)
            assert first is not None
            assert first.camera_id == "cam01"
            assert first.sequence >= 1
            assert first.timestamp.tzinfo is not None
        assert reader.status is CameraStatus.STOPPED
        assert source.close_calls >= 1

    def test_reconnects_after_open_failures(self) -> None:
        source = FakeSource(endless=True, open_failures=2)
        with CameraReader(camera(), source) as reader:
            wait_for(lambda: reader.status is CameraStatus.CONNECTED)
            health = reader.health()
        assert health.reconnect_attempts == 2
        assert source.open_calls == 3

    def test_gives_up_after_max_attempts(self) -> None:
        source = FakeSource(always_fail_open=True)
        reader = CameraReader(camera(max_attempts=3), source).start()
        wait_for(lambda: reader.status is CameraStatus.FAILED)
        reader.stop()
        assert reader.status is CameraStatus.FAILED  # stop() keeps the terminal state
        assert reader.health().reconnect_attempts == 3
        assert reader.health().last_error == "fake open failure"

    def test_consecutive_read_failures_reopen_stream(self) -> None:
        script = [image(1), None, None, None, image(2)]
        source = FakeSource(script, live=True)
        with CameraReader(camera(max_consecutive_read_failures=3), source) as reader:
            wait_for(lambda: source.open_calls >= 2)
            assert reader.health().frames_captured >= 1

    def test_isolated_read_failure_does_not_reopen(self) -> None:
        source = FakeSource([image(1), None, image(2), image(3)], live=True)
        with CameraReader(camera(max_consecutive_read_failures=3), source) as reader:
            wait_for(lambda: reader.health().frames_captured == 3)
        assert source.open_calls == 1

    def test_crash_is_reported_not_silent(self) -> None:
        source = FakeSource([image(1), "raise"], live=True)
        reader = CameraReader(camera(), source).start()
        wait_for(lambda: reader.status is CameraStatus.FAILED)
        reader.stop()
        assert "crash" in (reader.health().last_error or "")
        assert not source.is_open

    def test_measured_fps_is_unbiased(self) -> None:
        # Jittery capture intervals averaging 40 ms → 25 FPS. A mean of 1/dt would read high.
        intervals = iter([0.02, 0.06] * 500)
        now = [0.0]

        def monotonic() -> float:
            now[0] += next(intervals)
            return now[0]

        source = FakeSource([image(i) for i in range(101)], live=True)
        with CameraReader(camera(), source, monotonic=monotonic) as reader:
            wait_for(lambda: reader.health().frames_captured == 101)
            assert reader.health().measured_fps == pytest.approx(25.0, abs=0.6)

    def test_stop_is_prompt_and_idempotent(self) -> None:
        reader = CameraReader(camera(), FakeSource(endless=True)).start()
        wait_for(lambda: reader.health().frames_captured > 10)
        started = time.monotonic()
        reader.stop()
        reader.stop()
        assert time.monotonic() - started < 2
        assert reader.status is CameraStatus.STOPPED

    def test_cannot_start_twice(self) -> None:
        reader = CameraReader(camera(), FakeSource(endless=True)).start()
        try:
            with pytest.raises(RuntimeError):
                reader.start()
        finally:
            reader.stop()


class TestLatestFrameSemantics:
    def test_slow_consumer_gets_newest_and_drops_are_counted(self) -> None:
        source = FakeSource([image(i) for i in range(50)], live=False, fps=25)
        reader = CameraReader(file_camera(), source).start()
        wait_for(lambda: reader.status is CameraStatus.ENDED)
        frame = reader.latest(timeout=1)
        reader.stop()
        assert frame is not None and frame.sequence == 50
        health = reader.health()
        assert health.frames_captured == 50
        assert health.frames_dropped == 49

    def test_same_frame_not_returned_twice(self) -> None:
        source = FakeSource([image(1)], live=False, fps=25)
        reader = CameraReader(file_camera(), source).start()
        first = reader.latest(timeout=2)
        assert first is not None
        assert reader.latest(first.sequence, timeout=0.2) is None
        reader.stop()

    def test_frames_iterator_terminates_when_source_ends(self) -> None:
        source = FakeSource([image(i) for i in range(5)], live=False, fps=25)
        with CameraReader(file_camera(realtime=True, speed=64), source) as reader:
            sequences = [f.sequence for f in reader.frames(poll_timeout=0.5)]
        assert sequences == sorted(sequences)
        assert sequences[-1] == 5


class TestReplay:
    def test_timestamps_follow_video_time(self) -> None:
        source = FakeSource([image(i) for i in range(10)], live=False, fps=10)
        with CameraReader(file_camera(realtime=True, speed=64), source) as reader:
            frames = list(reader.frames(poll_timeout=0.5))
        for frame in frames:
            expected = START + timedelta(seconds=(frame.sequence - 1) / 10)
            assert frame.timestamp == expected

    def test_loop_keeps_time_moving_forward(self) -> None:
        source = FakeSource([image(i) for i in range(4)], live=False, fps=4)
        reader = CameraReader(file_camera(loop=True), source).start()
        wait_for(lambda: reader.health().frames_captured >= 12)
        reader.stop()
        last = reader.latest(timeout=0.1)
        assert last is not None
        # Sequence n has video time (n-1)/fps regardless of how many loops happened.
        assert last.timestamp == START + timedelta(seconds=(last.sequence - 1) / 4)
        assert reader.status is CameraStatus.STOPPED

    def test_reopen_mid_file_resumes_without_time_going_back(self) -> None:
        script = [image(0), image(1), None, None, None, image(5), image(6)]
        source = FakeSource(script, live=False, fps=1)
        reader = CameraReader(
            file_camera(reconnect={"max_consecutive_read_failures": 3}), source
        ).start()
        wait_for(lambda: reader.status is CameraStatus.ENDED)
        reader.stop()
        assert source.open_calls == 2  # reopened once after 3 failed reads
        last = reader.latest(timeout=0.1)
        assert last is not None
        # Frame 6 keeps its true position in the video: no jump back to t=0.
        assert last.timestamp == START + timedelta(seconds=6)
        assert reader.health().frames_captured == 4

    def test_realtime_pacing_respects_speed(self) -> None:
        source = FakeSource([image(i) for i in range(11)], live=False, fps=10)  # 1.0 s of video
        started = time.monotonic()
        with CameraReader(file_camera(realtime=True, speed=5), source) as reader:
            wait_for(lambda: reader.status is CameraStatus.ENDED, timeout=5)
        elapsed = time.monotonic() - started
        assert 0.15 <= elapsed <= 0.8  # 1.0 s / 5x = 0.2 s nominal

    def test_unpaced_replay_is_fast(self) -> None:
        source = FakeSource([image(i) for i in range(200)], live=False, fps=1)  # 200 s of video
        started = time.monotonic()
        reader = CameraReader(file_camera(realtime=False), source).start()
        wait_for(lambda: reader.status is CameraStatus.ENDED)
        reader.stop()
        assert time.monotonic() - started < 2
