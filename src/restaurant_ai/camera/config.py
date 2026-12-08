"""Camera configuration (``config/cameras.json``), validated with Pydantic."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir, project_root

_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FileSourceConfig(_Frozen):
    """Recorded video replayed as if it were a camera."""

    type: Literal["file"] = "file"
    path: str = Field(description="Video path, absolute or relative to the project root.")
    loop: bool = False
    speed: float = Field(default=1.0, gt=0, le=64, description="Replay speed (1.0 = real time).")
    realtime: bool = Field(
        default=True,
        description="Pace frames at speed x video fps. False = read as fast as possible.",
    )
    start_time: AwareDatetime | None = Field(
        default=None,
        description="Timestamp of the first frame. None = time the replay starts.",
    )

    def resolved_path(self) -> Path:
        path = Path(self.path)
        return path if path.is_absolute() else project_root() / path


class RtspSourceConfig(_Frozen):
    """Network stream: an IP camera or a phone camera app, RTSP or HTTP (MJPEG), e.g.
    ``rtsp://user:pass@host:554/stream`` or ``http://192.168.1.23:8080/video``. The URL
    (with any credentials) lives in an environment variable, never in the config."""

    type: Literal["rtsp"] = "rtsp"
    url_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$", description="Env var holding the RTSP URL.")
    transport: Literal["tcp", "udp"] = "tcp"
    open_timeout_s: float = Field(default=10.0, gt=0, le=120)
    read_timeout_s: float = Field(default=5.0, gt=0, le=120)


class WebcamSourceConfig(_Frozen):
    type: Literal["webcam"] = "webcam"
    index: int = Field(default=0, ge=0)


SourceConfig = Annotated[
    FileSourceConfig | RtspSourceConfig | WebcamSourceConfig, Field(discriminator="type")
]


class ReconnectPolicy(_Frozen):
    initial_delay_s: float = Field(default=1.0, gt=0)
    max_delay_s: float = Field(default=30.0, gt=0)
    multiplier: float = Field(default=2.0, ge=1.0)
    jitter: float = Field(default=0.1, ge=0, le=0.5, description="± fraction of random jitter.")
    max_attempts: int | None = Field(
        default=None, ge=1, description="Give up after this many failed attempts (None = never)."
    )
    max_consecutive_read_failures: int = Field(
        default=5, ge=1, description="Failed reads in a row before the stream is reopened."
    )

    @model_validator(mode="after")
    def _check_delays(self) -> Self:
        if self.max_delay_s < self.initial_delay_s:
            raise ValueError("max_delay_s must be >= initial_delay_s")
        return self


class CameraConfig(_Frozen):
    camera_id: str = Field(pattern=_ID_PATTERN)
    branch_id: str = Field(pattern=_ID_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    source: SourceConfig
    processing_fps: float = Field(
        default=3.0, gt=0, le=30, description="Frames analysed per second (Module 2.3 FPS study)"
    )
    reconnect: ReconnectPolicy = ReconnectPolicy()


class CamerasConfig(_Frozen):
    version: int = Field(ge=1)
    cameras: tuple[CameraConfig, ...]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [c.camera_id for c in self.cameras]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate camera_id(s): {sorted(duplicates)}")
        return self

    def get(self, camera_id: str) -> CameraConfig:
        for camera in self.cameras:
            if camera.camera_id == camera_id:
                return camera
        raise KeyError(f"unknown camera_id '{camera_id}'")

    @property
    def enabled(self) -> tuple[CameraConfig, ...]:
        return tuple(c for c in self.cameras if c.enabled)


def load_cameras_config(path: Path | None = None) -> CamerasConfig:
    path = path or config_dir() / "cameras.json"
    return CamerasConfig.model_validate_json(path.read_text(encoding="utf-8"))


__all__ = [
    "CameraConfig",
    "CamerasConfig",
    "FileSourceConfig",
    "ReconnectPolicy",
    "RtspSourceConfig",
    "SourceConfig",
    "WebcamSourceConfig",
    "load_cameras_config",
]
