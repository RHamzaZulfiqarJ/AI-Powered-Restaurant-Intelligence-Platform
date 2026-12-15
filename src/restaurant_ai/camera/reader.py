"""Background camera reader: latest-frame semantics, reconnects, replay pacing.

One ``CameraReader`` owns one source and one capture thread. The thread reads
continuously and keeps **only the newest frame**; consumers that are slower
than the camera never see stale, queued frames (frames they miss are counted
as ``frames_dropped``). This keeps end-to-end lag bounded on live RTSP streams.

Failure handling:

* open failure → ``RECONNECTING`` with exponential backoff (+ jitter);
  ``FAILED`` after ``max_attempts`` (if configured);
* ``max_consecutive_read_failures`` failed reads → stream is closed and reopened;
* recorded file ends → rewound (``loop``) or ``ENDED``.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import TracebackType

from restaurant_ai.camera.backoff import backoff_delay
from restaurant_ai.camera.config import CameraConfig, FileSourceConfig
from restaurant_ai.camera.sources import SourceOpenError, VideoSource
from restaurant_ai.camera.types import CameraHealth, CameraStatus, Frame, Image

logger = logging.getLogger(__name__)

DEFAULT_REPLAY_FPS = 25.0
_FPS_WINDOW = 50  # frames used to measure the capture rate


def _percentile(values: deque[float], q: float) -> float | None:
    """The ``q``-th percentile of ``values`` (nearest rank), rounded; None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q / 100 * len(ordered)))], 1)


def utc_now() -> datetime:
    return datetime.now(UTC)


class CameraReader:
    def __init__(
        self,
        camera: CameraConfig,
        source: VideoSource,
        *,
        clock: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.perf_counter,
        rng: random.Random | None = None,
    ) -> None:
        self.camera = camera
        self._source = source
        self._clock = clock
        self._monotonic = monotonic
        self._rng = rng or random.Random()  # noqa: S311 - jitter only
        self._file = camera.source if isinstance(camera.source, FileSourceConfig) else None
        self._policy = camera.reconnect

        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        # Guarded by _cond
        self._latest: Frame | None = None
        self._latest_consumed = True
        self._status = CameraStatus.STARTING
        self._frames_captured = 0
        self._frames_dropped = 0
        self._reconnect_attempts = 0
        self._consecutive_failures = 0
        self._last_frame_at: datetime | None = None
        self._last_error: str | None = None
        self._measured_fps = 0.0
        self._read_ms: deque[float] = deque(maxlen=600)
        self._capture_times: deque[float] = deque(maxlen=_FPS_WINDOW)

        # Capture-thread-only state
        self._sequence = 0
        self._replay_start: datetime | None = None
        self._loop_offset_s = 0.0
        self._pace_origin: tuple[float, float] | None = None  # (monotonic, video_time)
        self._resume_position = 0  # next frame index of a recorded source

    # ------------------------------------------------------------------ API
    @property
    def camera_id(self) -> str:
        return self.camera.camera_id

    @property
    def status(self) -> CameraStatus:
        with self._cond:
            return self._status

    def start(self) -> CameraReader:
        if self._thread is not None:
            raise RuntimeError("reader already started")
        self._thread = threading.Thread(
            target=self._run, name=f"camera-{self.camera_id}", daemon=True
        )
        self._thread.start()
        return self

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the capture thread and release the source (idempotent)."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
            if self._thread.is_alive():
                logger.error(
                    "%s: capture thread did not stop within %.1fs", self.camera_id, timeout
                )
        with self._cond:
            if not self._status.is_terminal:
                self._set_status(CameraStatus.STOPPED)

    def __enter__(self) -> CameraReader:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()

    def latest(self, after_sequence: int = -1, timeout: float | None = None) -> Frame | None:
        """Newest frame with ``sequence > after_sequence``; waits up to ``timeout`` seconds.

        Returns None on timeout or when the reader has terminated without a newer frame.
        """

        def ready() -> bool:
            fresh = self._latest is not None and self._latest.sequence > after_sequence
            return fresh or self._status.is_terminal or self._stop.is_set()

        with self._cond:
            self._cond.wait_for(ready, timeout)
            frame = self._latest
            if frame is not None and frame.sequence > after_sequence:
                self._latest_consumed = True
                return frame
            return None

    def frames(self, poll_timeout: float = 1.0) -> Iterator[Frame]:
        """Yield successive newest frames until the reader stops or the source ends."""
        last = -1
        while True:
            frame = self.latest(last, poll_timeout)
            if frame is not None:
                last = frame.sequence
                yield frame
            elif self.status.is_terminal or self._stop.is_set():
                return

    def health(self) -> CameraHealth:
        with self._cond:
            return CameraHealth(
                camera_id=self.camera_id,
                status=self._status,
                frames_captured=self._frames_captured,
                frames_dropped=self._frames_dropped,
                reconnect_attempts=self._reconnect_attempts,
                consecutive_failures=self._consecutive_failures,
                last_frame_at=self._last_frame_at,
                measured_fps=round(self._measured_fps, 2),
                last_error=self._last_error,
                read_ms_p50=_percentile(self._read_ms, 50),
                read_ms_p95=_percentile(self._read_ms, 95),
            )

    # ------------------------------------------------------- capture thread
    def _set_status(self, status: CameraStatus) -> None:
        """Caller must hold ``_cond``."""
        if status is not self._status:
            logger.info("%s: %s -> %s", self.camera_id, self._status.value, status.value)
            self._status = status
            self._cond.notify_all()

    def _update(self, status: CameraStatus | None = None, error: str | None = None) -> None:
        with self._cond:
            if error is not None:
                self._last_error = error
            if status is not None:
                self._set_status(status)

    def _run(self) -> None:
        try:
            self._capture_loop()
        except Exception as exc:  # last-resort guard: never die silently
            logger.exception("%s: capture thread crashed", self.camera_id)
            self._update(CameraStatus.FAILED, f"crash: {exc!r}")
        finally:
            self._source.close()
            with self._cond:
                self._cond.notify_all()

    def _capture_loop(self) -> None:
        attempt = 0
        opened = False
        while not self._stop.is_set():
            if not opened:
                try:
                    self._source.open()
                except (SourceOpenError, OSError) as exc:
                    attempt += 1
                    with self._cond:
                        self._reconnect_attempts += 1
                        self._last_error = str(exc)
                        self._set_status(CameraStatus.RECONNECTING)
                    if (
                        self._policy.max_attempts is not None
                        and attempt >= self._policy.max_attempts
                    ):
                        logger.error("%s: giving up after %d attempts", self.camera_id, attempt)
                        self._update(CameraStatus.FAILED)
                        return
                    delay = backoff_delay(attempt, self._policy, self._rng)
                    logger.warning(
                        "%s: open failed (%s); retry %d in %.1fs",
                        self.camera_id,
                        exc,
                        attempt,
                        delay,
                    )
                    self._stop.wait(delay)
                    continue
                opened = True
                attempt = 0
                self._pace_origin = None
                if self._file is not None and self._resume_position > 0:
                    # Reopened mid-replay: continue where we were, so time never goes backwards.
                    self._source.seek(self._resume_position)
                    logger.info(
                        "%s: resumed replay at frame %d", self.camera_id, self._resume_position
                    )
                with self._cond:
                    self._consecutive_failures = 0
                    self._set_status(CameraStatus.CONNECTED)

            started = time.perf_counter()
            image = self._source.read()
            read_ms = (time.perf_counter() - started) * 1000
            with self._cond:
                self._read_ms.append(read_ms)
            if image is None:
                if self._source.at_end():
                    if self._file is not None and self._file.loop:
                        self._loop_offset_s += self._source.position / self._replay_fps()
                        self._source.seek(0)
                        self._resume_position = 0
                        logger.info("%s: replay looped", self.camera_id)
                        continue
                    self._update(CameraStatus.ENDED)
                    return
                with self._cond:
                    self._consecutive_failures += 1
                    self._last_error = "frame read failed"
                    failures = self._consecutive_failures
                if self._file is not None:
                    # Undecodable frame in a recording: skip it rather than retrying it forever.
                    self._resume_position = max(self._resume_position + 1, self._source.position)
                    self._source.seek(self._resume_position)
                if failures >= self._policy.max_consecutive_read_failures:
                    logger.warning("%s: %d failed reads, reopening", self.camera_id, failures)
                    self._source.close()
                    opened = False
                    self._update(CameraStatus.RECONNECTING)
                else:
                    self._stop.wait(min(0.05 * failures, 0.5))
                continue

            self._publish(image)

    def _replay_fps(self) -> float:
        return self._source.fps or DEFAULT_REPLAY_FPS

    def _timestamp_for_file(self) -> tuple[datetime, float]:
        """(observation timestamp, video time in seconds) of the frame just read."""
        assert self._file is not None
        if self._replay_start is None:
            self._replay_start = self._file.start_time or self._clock()
        index = max(self._source.position - 1, 0)
        video_time = self._loop_offset_s + index / self._replay_fps()
        return self._replay_start + timedelta(seconds=video_time), video_time

    def _pace(self, video_time: float) -> None:
        """Sleep so replay advances at ``speed`` x real time."""
        assert self._file is not None
        now = self._monotonic()
        if self._pace_origin is None:
            self._pace_origin = (now, video_time)
            return
        origin_mono, origin_video = self._pace_origin
        target = origin_mono + (video_time - origin_video) / self._file.speed
        delay = target - now
        if delay > 0:
            self._stop.wait(delay)

    def _publish(self, image: Image) -> None:
        if self._file is not None:
            self._resume_position = self._source.position
            timestamp, video_time = self._timestamp_for_file()
            if self._file.realtime:
                self._pace(video_time)
        else:
            timestamp = self._clock()
        if self._stop.is_set():
            return

        captured = self._monotonic()
        self._sequence += 1
        frame = Frame(self.camera_id, self._sequence, timestamp, captured, image)
        with self._cond:
            if self._latest is not None and not self._latest_consumed:
                self._frames_dropped += 1
            self._latest = frame
            self._latest_consumed = False
            self._frames_captured += 1
            self._consecutive_failures = 0
            self._last_frame_at = timestamp
            # Frames / elapsed time over a sliding window: unbiased (a mean of 1/dt is not).
            self._capture_times.append(captured)
            span = self._capture_times[-1] - self._capture_times[0]
            if len(self._capture_times) >= 2 and span > 0:
                self._measured_fps = (len(self._capture_times) - 1) / span
            self._cond.notify_all()
