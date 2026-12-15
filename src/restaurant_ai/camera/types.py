"""Frame and camera-health types."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

import numpy as np
import numpy.typing as npt

Image = npt.NDArray[np.uint8]


class CameraStatus(StrEnum):
    STARTING = "starting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    ENDED = "ended"  # recorded source finished (no loop)
    FAILED = "failed"  # gave up after max reconnect attempts
    STOPPED = "stopped"  # stopped by the application

    @property
    def is_terminal(self) -> bool:
        return self in (CameraStatus.ENDED, CameraStatus.FAILED, CameraStatus.STOPPED)


@dataclass(frozen=True, slots=True)
class Frame:
    """One captured frame.

    ``timestamp`` is the observation time (UTC) used by all downstream timers.
    For live sources it is the wall-clock capture time; for replayed files it is
    ``start_time + position in the video``, so durations stay correct at any
    replay speed. ``captured_monotonic`` is ``time.perf_counter()`` at capture
    (high-resolution and monotonic; ``time.monotonic()`` only ticks every ~15.6 ms
    on Windows) and is only used to measure processing lag via :meth:`age_ms`.
    """

    camera_id: str
    sequence: int
    timestamp: datetime
    captured_monotonic: float
    image: Image

    def age_ms(self, now: float | None = None) -> float:
        """Milliseconds since capture (``now`` must come from ``time.perf_counter()``)."""
        return ((time.perf_counter() if now is None else now) - self.captured_monotonic) * 1000

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])


@dataclass(frozen=True, slots=True)
class CameraHealth:
    camera_id: str
    status: CameraStatus
    frames_captured: int
    frames_dropped: int  # captured but replaced before a consumer took them
    reconnect_attempts: int  # total over the reader's lifetime
    consecutive_failures: int
    last_frame_at: datetime | None
    measured_fps: float
    last_error: str | None
    read_ms_p50: float | None = None  # time to read (decode) one frame (4.1)
    read_ms_p95: float | None = None
