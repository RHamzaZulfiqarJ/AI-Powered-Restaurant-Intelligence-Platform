"""Video sources: a narrow interface over OpenCV so the reader can be tested with fakes."""

from __future__ import annotations

import logging
import os
from typing import Protocol

import cv2
import numpy as np

from restaurant_ai.camera.config import (
    CameraConfig,
    FileSourceConfig,
    RtspSourceConfig,
    WebcamSourceConfig,
)
from restaurant_ai.camera.types import Image
from restaurant_ai.core.secrets import get_secret, redact_url

logger = logging.getLogger(__name__)


class SourceOpenError(RuntimeError):
    """The source could not be opened (unreachable camera, missing file, bad codec…)."""


class VideoSource(Protocol):
    """Minimal capture interface used by :class:`~restaurant_ai.camera.reader.CameraReader`."""

    @property
    def description(self) -> str:
        """Human-readable, credential-free description (safe to log)."""
        ...

    @property
    def is_live(self) -> bool: ...

    @property
    def fps(self) -> float | None:
        """Nominal frames per second (None if unknown)."""
        ...

    @property
    def position(self) -> int:
        """Index of the next frame to be read (recorded sources)."""
        ...

    def open(self) -> None: ...

    def read(self) -> Image | None:
        """Next frame, or None if no frame could be read."""
        ...

    def at_end(self) -> bool:
        """True when a recorded source has no more frames."""
        ...

    def seek(self, frame_index: int) -> None:
        """Position a recorded source so the next read returns ``frame_index``."""
        ...

    def close(self) -> None: ...


class OpenCvSource:
    """OpenCV-backed source for files, RTSP streams and local webcams."""

    def __init__(
        self,
        target: str | int,
        *,
        is_live: bool,
        description: str,
        api_preference: int = cv2.CAP_ANY,
        params: tuple[int, ...] = (),
    ) -> None:
        self._target = target
        self._is_live = is_live
        self._description = description
        self._api = api_preference
        self._params = list(params)
        self._capture: cv2.VideoCapture | None = None
        self._frame_count: int | None = None
        self._fps: float | None = None

    @property
    def description(self) -> str:
        return self._description

    @property
    def is_live(self) -> bool:
        return self._is_live

    @property
    def fps(self) -> float | None:
        return self._fps

    @property
    def position(self) -> int:
        if self._capture is None:
            return 0
        return int(self._capture.get(cv2.CAP_PROP_POS_FRAMES))

    def open(self) -> None:
        self.close()
        capture = cv2.VideoCapture(self._target, self._api, self._params)
        if not capture.isOpened():
            capture.release()
            raise SourceOpenError(f"cannot open {self._description}")
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        self._fps = fps if 0 < fps < 240 else None
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        self._frame_count = count if (count > 0 and not self._is_live) else None
        self._capture = capture
        logger.info(
            "Opened %s (fps=%s, frames=%s)", self._description, self._fps, self._frame_count
        )

    def read(self) -> Image | None:
        if self._capture is None:
            return None
        ok, image = self._capture.read()
        if not ok or image is None:
            return None
        return np.ascontiguousarray(image)

    def at_end(self) -> bool:
        if self._is_live or self._frame_count is None:
            return False
        return self.position >= self._frame_count

    def seek(self, frame_index: int) -> None:
        if self._is_live:
            raise RuntimeError("cannot seek a live source")
        if self._capture is not None:
            self._capture.set(cv2.CAP_PROP_POS_FRAMES, max(frame_index, 0))

    def close(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None


def _rtsp_source(camera_id: str, config: RtspSourceConfig) -> OpenCvSource:
    url = get_secret(config.url_env)
    # FFmpeg capture options are process-wide in OpenCV; set transport only if the operator
    # has not configured something else explicitly.
    os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", f"rtsp_transport;{config.transport}")
    params = (
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
        int(config.open_timeout_s * 1000),
        cv2.CAP_PROP_READ_TIMEOUT_MSEC,
        int(config.read_timeout_s * 1000),
    )
    return OpenCvSource(
        url,
        is_live=True,
        description=f"{camera_id} network stream {redact_url(url)}",
        api_preference=cv2.CAP_FFMPEG,
        params=params,
    )


def build_source(camera: CameraConfig) -> OpenCvSource:
    """Create the source described by ``camera.source``."""
    source = camera.source
    if isinstance(source, FileSourceConfig):
        path = source.resolved_path()
        if not path.is_file():
            raise FileNotFoundError(f"{camera.camera_id}: video file not found: {path}")
        return OpenCvSource(
            str(path), is_live=False, description=f"{camera.camera_id} file {path.name}"
        )
    if isinstance(source, RtspSourceConfig):
        return _rtsp_source(camera.camera_id, source)
    if isinstance(source, WebcamSourceConfig):
        return OpenCvSource(
            source.index, is_live=True, description=f"{camera.camera_id} webcam #{source.index}"
        )
    raise TypeError(f"unsupported source type: {type(source).__name__}")
