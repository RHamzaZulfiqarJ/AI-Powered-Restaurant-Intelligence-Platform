"""Long-running pipeline service for one camera (Module 3.2, plan §4.2).

Threads:

* **capture**: ``CameraReader`` (1.3): newest frame only, reconnects with backoff;
* **processor**: this service: at the camera's processing rate, runs the
  ``CameraEngine`` on the newest frame, publishes the live state, and runs the
  periodic jobs (camera health, hourly metrics, consistency checks, retention);
* **render** (live frames on): draws and anonymises the newest result into a JPEG,
  only while someone watches (``FrameBuffer.wanted``, Module 3.4). It takes only the
  latest output and skips any it could not keep up with, so the live stream never
  slows the analysis (anonymisation costs 140-240 ms on CPU);
* **writer**: the 3.1 ``DatabaseWriter`` (inside the engine): the pipeline never
  waits for the disk.

The API (3.3) only reads: ``live_state()``, ``frames`` (``FrameBuffer``) and
``health()`` are thread-safe snapshots.

Without frames (camera down), the table timers keep running from the frame clock, so
an outage becomes *Unknown* / unobserved time (I-12), never empty time.

Shutdown order (``stop``): processor (finishes the frame in hand, then the final
snapshot, end of run, metrics and checks) → render → capture → models.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

import cv2
import numpy as np
import psutil

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.camera.config import CameraConfig
from restaurant_ai.camera.reader import CameraReader
from restaurant_ai.camera.sources import VideoSource
from restaurant_ai.camera.throttle import FrameThrottle
from restaurant_ai.camera.types import CameraHealth, CameraStatus, Frame, Image
from restaurant_ai.core.power import disable_power_throttling
from restaurant_ai.database import (
    ConsistencyReport,
    Repository,
    check_consistency,
    refresh_hourly_metrics,
)
from restaurant_ai.layout_discovery import AutoLayoutConfig
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.config import ServiceConfig
from restaurant_ai.pipeline.engine import (
    CameraEngine,
    Detector,
    EngineConfigs,
    FinishReport,
    FrameOutput,
    TableView,
)
from restaurant_ai.pipeline.live import FrameBuffer, LiveFrame
from restaurant_ai.pipeline.memory import MemoryTrend, MemoryWatch
from restaurant_ai.pipeline.render import render_frame
from restaurant_ai.plates import PlateModel
from restaurant_ai.table_mapping.model import CameraLayout

logger = logging.getLogger(__name__)
T = TypeVar("T")

RATE_WINDOW_S = 60.0
IN_USE = frozenset({TableState.OCCUPIED, TableState.AWAY})


class ServiceStatus(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    DEGRADED = "degraded"  # running, but a live check warns or errors
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True)
class LiveState:
    """What the camera shows now (immutable; replaced after every processed frame)."""

    camera_id: str
    timestamp: datetime
    frame_sequence: int
    people_raw: int
    people_smoothed: int
    capacity: dict[str, Any]
    tables: tuple[TableView, ...]
    # the layout the tables were computed with: a layout command (3.10) can change the
    # engine's layout between frames, and a live message must not mix the two
    layout: CameraLayout | None = None

    def as_dict(self) -> dict[str, Any]:
        in_use = [t for t in self.tables if t.state in IN_USE]
        return {
            "camera": self.camera_id,
            "timestamp": self.timestamp.isoformat(),
            "frame": self.frame_sequence,
            "people": {"raw": self.people_raw, "smoothed": self.people_smoothed},
            "capacity": self.capacity,
            "totals": {
                "tables": len(self.tables),
                "in_use": len(in_use),
                "guests": sum(t.locked or 0 for t in in_use),
                "unknown": sum(t.state is TableState.UNKNOWN for t in self.tables),
            },
            "tables": [t.as_dict() for t in self.tables],
        }


@dataclass(frozen=True)
class Check:
    check: str
    severity: str  # "warning" | "error"
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"check": self.check, "severity": self.severity, "detail": self.detail}


@dataclass
class _Stats:
    """Processor-thread counters (read under the service lock)."""

    frames: int = 0
    ticks: int = 0
    errors: int = 0
    last_error: str | None = None
    rendered: int = 0  # annotated live frames
    rendered_clean: int = 0  # clean frames for reference pictures
    render_skipped: int = 0  # outputs replaced before the render thread took them
    render_errors: int = 0
    render_last_error: str | None = None
    processed_at: deque[float] = field(default_factory=lambda: deque(maxlen=2000))
    detect_ms: deque[float] = field(default_factory=lambda: deque(maxlen=600))
    logic_ms: deque[float] = field(default_factory=lambda: deque(maxlen=600))
    render_ms: deque[float] = field(default_factory=lambda: deque(maxlen=600))
    cycle_ms: deque[float] = field(default_factory=lambda: deque(maxlen=600))
    frame_age_ms: deque[float] = field(default_factory=lambda: deque(maxlen=600))
    # 4.1 profiling: milliseconds per stage ("detect", "track", "render.privacy", ...)
    stage_ms: dict[str, deque[float]] = field(default_factory=dict)

    def add_stage(self, name: str, ms: float) -> None:
        values = self.stage_ms.get(name)
        if values is None:
            values = self.stage_ms[name] = deque(maxlen=600)
        values.append(ms)


def _pct(values: deque[float], q: float) -> float | None:
    return round(float(np.percentile(list(values), q)), 1) if values else None


class CameraService:
    def __init__(
        self,
        camera: CameraConfig,
        config: ServiceConfig,
        *,
        layout: CameraLayout | None,
        detector: Detector,
        object_detector: Detector | None = None,
        source: VideoSource,
        privacy: PrivacyFilter | None,
        engine_configs: EngineConfigs | None = None,
        timer_scale: float = 1.0,
        on_close: Callable[[], None] | None = None,
        auto_layout: AutoLayoutConfig | None = None,
        auto_state_path: Path | None = None,
        table_detector: Detector | None = None,
        plate_models: PlateModel | None = None,
    ) -> None:
        """``privacy`` must be a filter for any frame leaving the process; ``None`` only
        with ``config.live_frames`` off. ``on_close`` releases the models (called last)."""
        if config.live_frames and privacy is None:
            raise ValueError("live frames require face anonymisation (privacy filter)")
        self.camera, self.config = camera, config
        self.privacy = privacy
        self.reader = CameraReader(camera, source)
        self.engine = CameraEngine(
            camera.camera_id,
            camera.processing_fps,
            layout,
            detector,
            object_detector,
            configs=engine_configs,
            timer_scale=timer_scale,
            db_path=config.database_path() if layout is not None or auto_layout else None,
            resume=config.resume,
            auto_layout=auto_layout,
            auto_state_path=auto_state_path,
            table_detector=table_detector,
            plate_models=plate_models,
        )
        self.frames = FrameBuffer(
            enabled=config.live_frames,
            always_render=config.render_without_viewers,
            demand_s=config.live_demand_s,
        )
        self._on_close = on_close
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # jobs for the processor thread (commands, Module 3.10): run between frames
        self._jobs: queue.SimpleQueue[tuple[Callable[[CameraEngine], Any], Future[Any]]] = (
            queue.SimpleQueue()
        )
        self._render_thread: threading.Thread | None = None
        self._render_cond = threading.Condition()
        self._render_next: FrameOutput | None = None  # newest output not yet rendered
        self._render_stages: dict[str, float] = {}  # the last picture's stages (render thread)
        self._render_stop = False
        self._status = ServiceStatus.STARTING
        self._live: LiveState | None = None
        self._stats = _Stats()
        self._checks: list[Check] = []
        self._db_report: dict[str, Any] | None = None
        self._finish: FinishReport | None = None
        self._started_mono: float | None = None
        self._process = psutil.Process()
        self._memory_probe: Callable[[], float] = self._private_mb
        self._memory = MemoryWatch(
            sample_s=config.memory_sample_s,
            warmup_s=config.memory_warmup_s,
            window_s=config.memory_window_s,
            min_span_s=config.memory_min_span_s,
            max_slope_mb_per_h=config.memory_max_slope_mb_per_h,
            limit_mb=config.memory_limit_mb,
        )
        self._memory_trend: MemoryTrend | None = None
        self._memory_problems: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ public

    @property
    def camera_id(self) -> str:
        return self.camera.camera_id

    @property
    def layout(self) -> CameraLayout | None:
        """The layout in use: hand-drawn, or the current automatic one (Module 3.5)."""
        return self.engine.layout

    @property
    def max_viewers(self) -> int:
        return self.config.max_viewers

    def start(self) -> CameraService:
        if self._thread is not None:
            raise RuntimeError("service already started")
        self._started_mono = time.monotonic()
        if self.config.full_cpu_speed:
            disable_power_throttling()  # process-wide; see restaurant_ai.core.power
        if self.config.thread_switch_ms is not None:
            # Process-wide. With Python's 5 ms default, the reader and render threads
            # wait up to 5 ms for every OpenCV call while the processor runs: drawing one
            # picture took 70-110 ms instead of ~5 (4.1 profile).
            sys.setswitchinterval(self.config.thread_switch_ms / 1000)
        self.reader.start()
        if self.config.live_frames:
            self._render_thread = threading.Thread(
                target=self._render_loop, name=f"render-{self.camera_id}", daemon=True
            )
            self._render_thread.start()
        self._thread = threading.Thread(
            target=self._run, name=f"processor-{self.camera_id}", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> FinishReport | None:
        """Graceful stop (idempotent): returns the engine's finish report."""
        with self._lock:
            if self._status not in (ServiceStatus.STOPPED, ServiceStatus.FAILED):
                self._status = ServiceStatus.STOPPING
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(self.config.shutdown_timeout_s)
            if self._thread.is_alive():
                logger.error("%s: processor did not stop in time", self.camera_id)
        with self._render_cond:
            self._render_stop = True
            self._render_cond.notify_all()
        if self._render_thread is not None:
            self._render_thread.join(self.config.shutdown_timeout_s)
            if self._render_thread.is_alive():
                logger.error("%s: render thread did not stop in time", self.camera_id)
        self.reader.stop()
        self.frames.close()
        if self._on_close is not None:
            self._on_close()
            self._on_close = None
        with self._lock:
            if self._status is ServiceStatus.STOPPING:
                self._status = ServiceStatus.STOPPED
        return self._finish

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the processor to end (source ended or stopped); True if it did."""
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def reset_timings(self) -> None:
        """Forget the timings collected so far (profiling: leave out the warm-up)."""
        with self._lock:
            s = self._stats
            for values in (s.detect_ms, s.logic_ms, s.render_ms, s.cycle_ms, s.frame_age_ms):
                values.clear()
            s.stage_ms.clear()

    def live_state(self) -> LiveState | None:
        with self._lock:
            return self._live

    def health(self) -> dict[str, Any]:
        camera = self.reader.health()
        with self._lock:
            s = self._stats
            now = time.monotonic()
            recent = [t for t in s.processed_at if now - t <= RATE_WINDOW_S]
            span = min(RATE_WINDOW_S, now - (self._started_mono or now))
            out: dict[str, Any] = {
                "camera": self.camera_id,
                "status": self._status.value,
                "uptime_s": round(now - (self._started_mono or now), 1),
                "camera_status": camera.status.value,
                "camera_fps": camera.measured_fps,
                "camera_reconnects": camera.reconnect_attempts,
                "camera_last_error": camera.last_error,
                "target_fps": self.camera.processing_fps,
                "processing_fps": round(len(recent) / span, 2) if span > 1 else None,
                "frames_processed": s.frames,
                "unobserved_ticks": s.ticks,
                "errors": s.errors,
                "last_error": s.last_error,
                "live_frames": {
                    "rendered": s.rendered,
                    "rendered_clean": s.rendered_clean,
                    "skipped": s.render_skipped,
                    "errors": s.render_errors,
                    "last_error": s.render_last_error,
                    **self.frames.stats(),
                },
                "ms": {
                    "detect_p50": _pct(s.detect_ms, 50),
                    "detect_p95": _pct(s.detect_ms, 95),
                    "logic_p50": _pct(s.logic_ms, 50),
                    "render_p50": _pct(s.render_ms, 50),
                    "cycle_p95": _pct(s.cycle_ms, 95),
                    "frame_age_p95": _pct(s.frame_age_ms, 95),
                },
                # 4.1: every stage, frame loop and live picture (p50 / p95 / max ms, count)
                "stages": {
                    name: {
                        "p50": _pct(values, 50),
                        "p95": _pct(values, 95),
                        "max": round(max(values), 1),
                        "n": len(values),
                    }
                    for name, values in sorted(s.stage_ms.items())
                    if values
                },
                "camera_read_ms": {
                    "p50": camera.read_ms_p50,
                    "p95": camera.read_ms_p95,
                },
                "checks": [c.as_dict() for c in self._checks],
                "database_checks": self._db_report,
                "memory_trend": self._memory_trend.as_dict() if self._memory_trend else None,
            }
        db = self.engine.db
        out["database"] = (
            {"pending": db.pending, "writes": db.written, "failures": db.failures}
            if db is not None
            else None
        )
        mem = self._process.memory_info()
        out["memory_mb"] = {
            "rss": round(mem.rss / 2**20, 1),
            "private": round(getattr(mem, "private", mem.rss) / 2**20, 1),
        }
        out["memory_mb"].update(_gpu_memory())
        last_view = self.engine.view.last
        out["view"] = {
            "last_check": last_view.as_dict() if last_view is not None else None,
            "changed_at": None
            if self.engine.view_changed_at is None
            else self.engine.view_changed_at.isoformat(),
        }
        return out

    # ---------------------------------------------------------------- internal

    def _run(self) -> None:
        try:
            self._loop()
        except Exception as exc:  # last resort: report, never die silently
            logger.exception("%s: processor crashed", self.camera_id)
            with self._lock:
                self._status = ServiceStatus.FAILED
                self._stats.last_error = f"crash: {exc!r}"
        finally:
            try:
                self._finish = self.engine.finish()
            except Exception:
                logger.exception("%s: final history write failed", self.camera_id)

    def _loop(self) -> None:
        cfg = self.config
        throttle = FrameThrottle(self.camera.processing_fps)
        last_seq = -1
        last_frame_ts: datetime | None = None
        last_frame_mono = time.monotonic()
        next_tick = next_health = next_metrics = next_check = 0.0
        next_prune = 0.0
        pending_check: Future[ConsistencyReport] | None = None
        with self._lock:
            self._status = ServiceStatus.RUNNING
        while not self._stop.is_set():
            frame = self.reader.latest(after_sequence=last_seq, timeout=cfg.no_frame_tick_s)
            mono = time.monotonic()
            if frame is not None:
                last_seq = frame.sequence
                if throttle.accept(frame.timestamp):
                    self._process_frame(frame)
                    last_frame_ts, last_frame_mono = frame.timestamp, mono
                    next_tick = mono + cfg.no_frame_tick_s
            elif self.reader.status is CameraStatus.ENDED:
                logger.info("%s: source ended", self.camera_id)
                break
            if last_frame_ts is not None and mono >= next_tick and frame is None:
                # no frames: time passes unobserved on the frame clock (I-12)
                now = last_frame_ts + timedelta(seconds=mono - last_frame_mono)
                self.engine.tick(now)
                with self._lock:
                    self._stats.ticks += 1
                next_tick = mono + cfg.no_frame_tick_s
            moment = self._frame_clock(last_frame_ts, last_frame_mono, mono)
            db = self.engine.db
            if db is not None and moment is not None:
                if mono >= next_health:
                    next_health = mono + cfg.health_interval_s
                    self._record_health(moment)
                if mono >= next_metrics:
                    next_metrics = mono + cfg.metrics_interval_s
                    start = moment - timedelta(hours=1)
                    db.defer(partial(_refresh, camera=self.camera_id, start=start, end=moment))
                if mono >= next_prune:
                    next_prune = mono + 86_400.0
                    cutoff = moment - timedelta(days=cfg.retention_days)
                    db.defer(partial(_prune, camera=self.camera_id, before=cutoff))
                if pending_check is not None and pending_check.done():
                    self._db_report = _report_dict(pending_check)
                    pending_check = None
                if mono >= next_check:
                    next_check = mono + cfg.check_interval_s
                    if pending_check is None:
                        pending_check = db.submit(partial(_check, now=moment))
            if self._memory.due(mono):
                self._memory.add(mono, self._memory_probe())
                trend, problems = self._memory.trend(), self._memory.problems()
                with self._lock:
                    self._memory_trend, self._memory_problems = trend, problems
            self._live_checks(mono)
            self._run_jobs()

    def run_in_processor(self, fn: Callable[[CameraEngine], T], timeout: float = 10.0) -> T:
        """Run ``fn(engine)`` on the processor thread between two frames and return its
        result (layout commands, Module 3.10: the engine belongs to that thread)."""
        thread = self._thread
        if thread is None or not thread.is_alive() or self._stop.is_set():
            raise RuntimeError(f"camera {self.camera_id!r} is not running")
        future: Future[T] = Future()
        self._jobs.put((fn, future))
        return future.result(timeout)

    def _run_jobs(self) -> None:
        while True:
            try:
                fn, future = self._jobs.get_nowait()
            except queue.Empty:
                return
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(self.engine))
            except Exception as exc:
                future.set_exception(exc)

    def _private_mb(self) -> float:
        """Private bytes in MB. ``rss`` is the working set on Windows, which the OS trims
        under pressure, so it cannot show a leak; ``private`` (committed private bytes)
        can. Elsewhere RSS is the committed resident memory and serves for both."""
        mem = self._process.memory_info()
        return round(getattr(mem, "private", mem.rss) / 2**20, 1)

    @staticmethod
    def _frame_clock(last_ts: datetime | None, last_mono: float, mono: float) -> datetime | None:
        return None if last_ts is None else last_ts + timedelta(seconds=mono - last_mono)

    def _process_frame(self, frame: Frame) -> None:
        t0 = time.perf_counter()
        try:
            out = self.engine.process(frame)
        except Exception as exc:
            logger.exception("%s: frame at %s failed", self.camera_id, frame.timestamp)
            with self._lock:
                self._stats.errors += 1
                self._stats.last_error = f"{type(exc).__name__}: {exc}"
            return
        if self.frames.wanted:  # live frames on and someone watching (Module 3.4)
            with self._render_cond:
                if self._render_next is not None:
                    with self._lock:
                        self._stats.render_skipped += 1
                self._render_next = out
                self._render_cond.notify()
        live = LiveState(
            self.camera_id, out.frame.timestamp, out.frame.sequence, out.raw_count,
            out.smoothed_count, out.readout.as_dict(), out.tables, self.engine.layout,
        )  # fmt: skip
        with self._lock:
            s = self._stats
            self._live = live
            s.frames += 1
            s.processed_at.append(time.monotonic())
            s.detect_ms.append(out.detect_ms)
            s.logic_ms.append(out.logic_ms)
            s.cycle_ms.append((time.perf_counter() - t0) * 1000)
            s.frame_age_ms.append(out.frame.age_ms())
            for name, ms in out.stages.items():
                s.add_stage(name, ms)

    def _render_loop(self) -> None:
        """Render thread: newest output → anonymised JPEG; never blocks the processor."""
        while True:
            with self._render_cond:
                while self._render_next is None and not self._render_stop:
                    self._render_cond.wait()
                if self._render_stop:
                    return
                out, self._render_next = self._render_next, None
            assert out is not None
            t0 = time.perf_counter()
            try:
                ts, perf = out.frame.timestamp, out.frame.captured_monotonic
                annotated = self.frames.annotated_wanted
                if annotated:
                    self.frames.publish(self._jpeg(out), timestamp=ts, captured_perf=perf)
                clean = self.frames.clean_wanted  # a reference picture was requested
                if clean:
                    jpeg = self._clean_jpeg(out)
                    self.frames.publish(jpeg, timestamp=ts, captured_perf=perf, clean=True)
            except Exception as exc:  # a broken live frame must not stop the stream
                logger.exception("%s: live frame failed", self.camera_id)
                with self._lock:
                    self._stats.render_errors += 1
                    self._stats.render_last_error = f"{type(exc).__name__}: {exc}"
                continue
            with self._lock:
                self._stats.rendered += annotated
                self._stats.rendered_clean += clean
                if annotated:
                    self._stats.render_ms.append((time.perf_counter() - t0) * 1000)
                    for name, ms in self._render_stages.items():
                        self._stats.add_stage(f"render.{name}", ms)

    def _clean_jpeg(self, out: FrameOutput) -> bytes:
        """Faces blurred, nothing drawn, full resolution: a reference picture for drawing
        the table layout (``scripts/layout/capture_reference.py``)."""
        if self.privacy is None:  # pragma: no cover - refused at construction
            raise RuntimeError("clean frames require the privacy filter")
        image = out.frame.image.copy()
        self.privacy.apply(image, out.detection.people_to_anonymise)
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        return bytes(buf)

    def _jpeg(self, out: FrameOutput) -> bytes:
        header = f"{self.camera_id} | people {out.smoothed_count} | {out.frame.timestamp:%H:%M:%S}"
        t0 = time.perf_counter()
        small = self.config.stream_max_width if self.config.draw_at_stream_size else None
        image: Image = render_frame(
            out, header, privacy=self.privacy, layout=self.layout, max_width=small
        )
        t1 = time.perf_counter()
        width = image.shape[1]
        if width > self.config.stream_max_width:
            scale = self.config.stream_max_width / width
            image = np.asarray(
                cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA),
                dtype=np.uint8,
            )
        t2 = time.perf_counter()
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, self.config.jpeg_quality])
        if not ok:
            raise RuntimeError("JPEG encoding failed")
        privacy_ms = self.privacy.last_ms if self.privacy is not None else 0.0
        self._render_stages = {
            "privacy": privacy_ms,
            "draw": (t1 - t0) * 1000 - privacy_ms,
            "resize": (t2 - t1) * 1000,
            "encode": (time.perf_counter() - t2) * 1000,
        }
        return bytes(buf)

    def _record_health(self, moment: datetime) -> None:
        db = self.engine.db
        assert db is not None
        h = self.reader.health()
        with self._lock:
            recent = [t for t in self._stats.processed_at if time.monotonic() - t <= 10.0]
            latency = _pct(self._stats.cycle_ms, 50)
        status, fps, camera = _camera_status(h), len(recent) / 10.0, self.camera_id
        db.defer(lambda r: r.record_health(camera, moment, status, fps=fps, latency_ms=latency))

    def _live_checks(self, mono: float) -> None:
        cfg = self.config
        checks: list[Check] = []
        camera = self.reader.health()
        if camera.status is CameraStatus.FAILED:
            checks.append(Check("camera", "error", f"camera failed: {camera.last_error}"))
        elif camera.status is not CameraStatus.CONNECTED:
            checks.append(Check("camera", "warning", f"camera {camera.status.value}"))
        with self._lock:
            s = self._stats
            uptime = mono - (self._started_mono or mono)
            recent = [t for t in s.processed_at if mono - t <= RATE_WINDOW_S]
            errors, last_error = s.errors, s.last_error
            memory_problems = list(self._memory_problems)
        target = self.camera.processing_fps
        if camera.status is CameraStatus.CONNECTED and uptime >= max(cfg.warmup_s, 1.0):
            rate = len(recent) / min(RATE_WINDOW_S, uptime)
            if rate < cfg.min_fps_ratio * target:
                checks.append(Check(
                    "processing rate", "warning",
                    f"{rate:.2f} FPS over the last minute, target {target:g}",
                ))  # fmt: skip
        if errors:
            checks.append(Check("processing", "warning", f"{errors} failed frames ({last_error})"))
        if (view := self.engine.view_warning) is not None:
            checks.append(Check("camera view", "warning", view))
        db = self.engine.db
        if db is not None:
            if db.failures:
                checks.append(Check(
                    "database", "error", f"{db.failures} failed writes ({db.last_error})"
                ))  # fmt: skip
            if db.pending > cfg.max_backlog:
                checks.append(Check("database", "warning", f"{db.pending} writes queued"))
        checks += [Check("memory", sev, detail) for sev, detail in memory_problems]
        report = self._db_report
        if report is not None and not report.get("ok", True):
            checks.append(Check("history", "error", f"{report['errors']} consistency errors"))
        with self._lock:
            self._checks = checks
            if self._status in (ServiceStatus.RUNNING, ServiceStatus.DEGRADED):
                self._status = ServiceStatus.DEGRADED if checks else ServiceStatus.RUNNING


def _camera_status(h: CameraHealth) -> str:
    return h.status.value


def _refresh(repo: Repository, camera: str, start: datetime, end: datetime) -> int:
    return refresh_hourly_metrics(repo, camera, start, end)


def _check(repo: Repository, now: datetime) -> ConsistencyReport:
    return check_consistency(repo, now=now)


def _prune(repo: Repository, camera: str, before: datetime) -> None:
    deleted = repo.prune(camera, before)
    if any(deleted.values()):
        logger.info("%s: retention removed %s", camera, deleted)


def _report_dict(future: Future[ConsistencyReport]) -> dict[str, Any]:
    try:
        return future.result().as_dict()
    except Exception as exc:
        return {"ok": False, "errors": 1, "warnings": 0, "findings": [], "failed": repr(exc)}


def _gpu_memory() -> dict[str, float]:
    try:
        import torch
    except ImportError:  # pragma: no cover - torch is a dependency
        return {}
    if not torch.cuda.is_available():
        return {}
    return {
        "gpu_allocated": round(torch.cuda.memory_allocated() / 2**20, 1),
        "gpu_reserved": round(torch.cuda.memory_reserved() / 2**20, 1),
    }


__all__ = ["CameraService", "FrameBuffer", "LiveFrame", "LiveState", "ServiceStatus"]
