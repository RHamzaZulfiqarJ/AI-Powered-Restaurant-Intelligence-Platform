"""Backoff, throttle, camera config and secrets."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from restaurant_ai.camera.backoff import backoff_delay
from restaurant_ai.camera.config import (
    CamerasConfig,
    FileSourceConfig,
    ReconnectPolicy,
    RtspSourceConfig,
    load_cameras_config,
)
from restaurant_ai.camera.throttle import FrameThrottle
from restaurant_ai.core import secrets
from restaurant_ai.core.paths import project_root


class TestBackoff:
    def test_exponential_and_capped(self) -> None:
        policy = ReconnectPolicy(initial_delay_s=1, max_delay_s=10, multiplier=2, jitter=0)
        assert [backoff_delay(a, policy) for a in range(1, 7)] == [1, 2, 4, 8, 10, 10]

    def test_jitter_bounds(self) -> None:
        policy = ReconnectPolicy(initial_delay_s=4, max_delay_s=4, jitter=0.25)
        rng = random.Random(0)
        delays = [backoff_delay(1, policy, rng) for _ in range(200)]
        assert min(delays) >= 3.0
        assert max(delays) <= 5.0
        assert len(set(delays)) > 1

    def test_invalid_attempt(self) -> None:
        with pytest.raises(ValueError):
            backoff_delay(0, ReconnectPolicy())

    def test_policy_validation(self) -> None:
        with pytest.raises(ValidationError, match="max_delay_s"):
            ReconnectPolicy(initial_delay_s=10, max_delay_s=1)


class TestThrottle:
    T0 = datetime(2026, 1, 1, tzinfo=UTC)

    def _accepted(self, fps: float, stream_fps: float, seconds: float) -> int:
        throttle = FrameThrottle(fps)
        n = int(stream_fps * seconds)
        return sum(throttle.accept(self.T0 + timedelta(seconds=i / stream_fps)) for i in range(n))

    @pytest.mark.parametrize(("fps", "stream_fps"), [(1, 25), (2, 25), (5, 25), (2, 24), (5, 30)])
    def test_rate(self, fps: float, stream_fps: float) -> None:
        accepted = self._accepted(fps, stream_fps, seconds=60)
        assert abs(accepted - fps * 60) <= fps  # within one second's worth

    def test_no_burst_after_gap(self) -> None:
        throttle = FrameThrottle(2)
        assert throttle.accept(self.T0)
        gap_end = self.T0 + timedelta(seconds=30)
        accepted = [throttle.accept(gap_end + timedelta(seconds=i / 25)) for i in range(25)]
        assert sum(accepted) == 2  # 1 s after the gap → 2 frames, not a catch-up burst

    def test_backwards_time_resyncs(self) -> None:
        throttle = FrameThrottle(1)
        assert throttle.accept(self.T0)
        assert throttle.accept(self.T0 - timedelta(seconds=5))

    def test_invalid(self) -> None:
        with pytest.raises(ValueError):
            FrameThrottle(0)


class TestCameraConfig:
    def test_repository_config_valid(self) -> None:
        config = load_cameras_config()
        assert config.enabled
        assert config.get("cam01").processing_fps > 0

    def _cfg(self, cameras: list[dict[str, object]]) -> CamerasConfig:
        return CamerasConfig.model_validate({"version": 1, "cameras": cameras})

    def _cam(self, camera_id: str = "cam01", **source: object) -> dict[str, object]:
        return {
            "camera_id": camera_id,
            "branch_id": "b1",
            "name": "n",
            "source": source or {"type": "webcam"},
        }

    def test_duplicate_ids_rejected(self) -> None:
        with pytest.raises(ValidationError, match="duplicate"):
            self._cfg([self._cam(), self._cam()])

    @pytest.mark.parametrize("bad_id", ["Cam01", "", "cam 01", "x" * 70])
    def test_invalid_camera_id(self, bad_id: str) -> None:
        with pytest.raises(ValidationError):
            self._cfg([self._cam(bad_id)])

    def test_rtsp_url_must_come_from_env_var(self) -> None:
        with pytest.raises(ValidationError):
            self._cfg([self._cam(type="rtsp", url="rtsp://user:pw@host/stream")])
        cfg = self._cfg([self._cam(type="rtsp", url_env="RAI_CAMERA_CAM01_URL")])
        assert isinstance(cfg.cameras[0].source, RtspSourceConfig)

    def test_file_path_resolution(self) -> None:
        source = FileSourceConfig(path="data/x.mp4")
        assert source.resolved_path() == project_root() / "data" / "x.mp4"

    def test_naive_start_time_rejected(self) -> None:
        with pytest.raises(ValidationError):
            FileSourceConfig(path="x.mp4", start_time=datetime(2026, 1, 1))

    def test_unknown_camera(self) -> None:
        with pytest.raises(KeyError):
            self._cfg([self._cam()]).get("nope")

    def test_load_from_file(self, tmp_path: Path) -> None:
        path = tmp_path / "cameras.json"
        path.write_text(json.dumps({"version": 1, "cameras": [self._cam()]}), encoding="utf-8")
        assert load_cameras_config(path).cameras[0].camera_id == "cam01"


class TestSecrets:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("rtsp://admin:p@ss@10.0.0.5:554/s", "rtsp://***@10.0.0.5:554/s"),
            ("rtsp://user:pw@cam/stream", "rtsp://***@cam/stream"),
            ("rtsp://cam/stream", "rtsp://cam/stream"),
            ("C:/videos/a.mp4", "C:/videos/a.mp4"),
        ],
    )
    def test_redact(self, url: str, expected: str) -> None:
        assert secrets.redact_url(url) == expected

    def test_env_has_priority(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RAI_TEST_SECRET", "from-env")
        assert secrets.get_secret("RAI_TEST_SECRET") == "from-env"

    def test_missing_secret(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("RAI_TEST_SECRET_MISSING", raising=False)
        with pytest.raises(secrets.MissingSecretError):
            secrets.get_secret("RAI_TEST_SECRET_MISSING")

    def test_dotenv_fallback(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("RAI_TEST_DOTENV=from-file\n", encoding="utf-8")
        monkeypatch.setenv("RAI_PROJECT_ROOT", str(tmp_path))
        monkeypatch.delenv("RAI_TEST_DOTENV", raising=False)
        from restaurant_ai.core import paths

        paths.project_root.cache_clear()
        secrets._dotenv.cache_clear()
        try:
            assert secrets.get_secret("RAI_TEST_DOTENV") == "from-file"
        finally:
            paths.project_root.cache_clear()
            secrets._dotenv.cache_clear()
