"""Pipeline engine and runtime service on CPU: synthetic video, fake detector (Module 3.2)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.camera.config import CameraConfig, FileSourceConfig, ReconnectPolicy
from restaurant_ai.camera.sources import build_source
from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.database import Repository, check_consistency
from restaurant_ai.detection.types import (
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
)
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.config import ServiceConfig
from restaurant_ai.pipeline.engine import CameraEngine, FrameOutput
from restaurant_ai.pipeline.memory import MemoryWatch
from restaurant_ai.pipeline.service import CameraService, FrameBuffer, ServiceStatus
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout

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


@pytest.fixture
def layout() -> CameraLayout:
    return load_layout(layout_path("cam01"))


@pytest.fixture
def video(tmp_path: Path) -> Path:
    path = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), FPS, (W, H))
    assert writer.isOpened()
    for i in range(FPS * 12):  # 12 s
        image = np.full((H, W, 3), 40 + (i % 50), np.uint8)
        writer.write(image)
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


class TestEngine:
    def test_guest_occupies_the_table_and_history_is_written(
        self, tmp_path: Path, layout: CameraLayout
    ) -> None:
        detector = SeatedGuest()
        engine = CameraEngine("cam01", 3.0, layout, detector, timer_scale=0.1,
                              db_path=tmp_path / "db.sqlite")  # fmt: skip
        outputs = [engine.process(f) for f in frames(30)]  # 10 s
        t1 = {t.table_id: t for t in outputs[-1].tables}["T1"]
        assert t1.state is TableState.OCCUPIED and t1.locked == 1 and t1.seated == 1
        assert t1.session_id == 1 and t1.state_seconds > 0
        assert outputs[-1].readout.count == 1 and detector.calls == 30
        report = engine.finish()
        assert report.failures == 0 and report.consistency and report.consistency["ok"]
        assert engine.finish() is report  # idempotent
        repo = Repository.open(tmp_path / "db.sqlite")
        assert [t.to_state for t in repo.transitions("cam01", "T1")] == [TableState.OCCUPIED]
        assert repo.sessions("cam01")[0]["status"] == "open"

    def test_ticks_make_an_outage_unobserved(self, layout: CameraLayout) -> None:
        engine = CameraEngine("cam01", 3.0, layout, SeatedGuest(), timer_scale=0.1)
        for f in frames(30):
            engine.process(f)
        last = T0 + timedelta(seconds=29 / 3)
        assert engine.tick(last) == []  # not after the last frame: ignored
        out = engine.tick(last + timedelta(seconds=5))  # t_unknown scaled: 1 s
        assert any(tr.to_state is TableState.UNKNOWN for tr in out)
        assert {v.table_id: v.state for v in engine.table_views(last)}["T1"] is TableState.UNKNOWN

    def test_without_layout_no_tables_and_no_history(self) -> None:
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest())
        out = engine.process(next(frames(1)))
        assert out.tables == () and out.raw_count == 1
        assert engine.finish().run_id is None


class TestFrameBuffer:
    def test_waits_for_newer_frames(self) -> None:
        buf = FrameBuffer()
        assert buf.latest(timeout=0.01) is None
        threading.Timer(0.05, buf.publish, args=(b"jpeg1",)).start()
        assert buf.latest(timeout=2) == (0, b"jpeg1")
        assert buf.latest(after=0, timeout=0.01) is None
        buf.close()
        assert buf.latest(after=0, timeout=2) is None  # closed: no wait


class TestService:
    def test_runs_publishes_and_stops_gracefully(
        self, tmp_path: Path, video: Path, layout: CameraLayout
    ) -> None:
        detector = SeatedGuest()
        closed: list[bool] = []
        cam = camera(video)
        service = CameraService(
            cam, service_config(tmp_path), layout=layout, detector=detector,
            source=build_source(cam), privacy=PrivacyFilter(), timer_scale=0.1,
            on_close=lambda: closed.append(True),
        )  # fmt: skip
        service.start()
        assert service.wait(timeout=30)  # 12 s of video at 4x, then the source ends
        live = service.live_state()
        assert live is not None and live.camera_id == "cam01"
        tables = {t["table"]: t for t in live.as_dict()["tables"]}
        assert tables["T1"]["state"] == "occupied" and tables["T1"]["party"] == 1
        assert live.as_dict()["totals"]["guests"] == 1
        latest = service.frames.latest(timeout=1)
        assert latest is not None and latest[1][:2] == b"\xff\xd8"  # a JPEG
        health = service.health()
        assert 30 <= health["frames_processed"] <= 40  # 12 s at 3 FPS of video time
        assert health["errors"] == 0 and health["database"]["failures"] == 0
        assert health["memory_mb"]["private"] > 0 and health["memory_mb"]["rss"] > 0
        report = service.stop()
        assert closed == [True] and service.health()["status"] == ServiceStatus.STOPPED.value
        assert report is not None and report.consistency and report.consistency["ok"]
        repo = Repository.open(tmp_path / "db.sqlite")
        assert repo.conn.execute("SELECT COUNT(*) FROM camera_health").fetchone()[0] >= 1
        assert repo.conn.execute("SELECT COUNT(*) FROM hourly_metrics").fetchone()[0] >= 1
        (run,) = repo.runs("cam01")
        assert run["ended_at"] is not None
        assert check_consistency(repo).ok

    def test_frame_errors_are_counted_not_fatal(
        self, tmp_path: Path, video: Path, layout: CameraLayout
    ) -> None:
        detector = SeatedGuest()
        detector.fail_next = True
        cam = camera(video, speed=8.0)
        service = CameraService(
            cam, service_config(tmp_path, live_frames=False), layout=layout,
            detector=detector, source=build_source(cam), privacy=None, timer_scale=0.1,
        )  # fmt: skip
        service.start()
        assert service.wait(timeout=30)
        health = service.health()
        assert health["errors"] == 1 and "glitch" in health["last_error"]
        assert health["frames_processed"] > 20
        assert any(c["check"] == "processing" for c in health["checks"])
        service.stop()

    def test_slow_live_frames_do_not_slow_the_analysis(
        self, tmp_path: Path, video: Path, layout: CameraLayout, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cam = camera(video)
        service = CameraService(
            cam, service_config(tmp_path), layout=layout, detector=SeatedGuest(),
            source=build_source(cam), privacy=PrivacyFilter(), timer_scale=0.1,
        )  # fmt: skip
        slow_jpeg = service._jpeg

        def slow(out: FrameOutput) -> bytes:
            time.sleep(0.5)  # far slower than the 3 FPS / 4x replay cycle (83 ms)
            return slow_jpeg(out)

        monkeypatch.setattr(service, "_jpeg", slow)
        service.start()
        assert service.wait(timeout=30)
        health = service.health()
        assert 30 <= health["frames_processed"] <= 40  # same as without the slow render
        live = health["live_frames"]
        assert live["rendered"] >= 1 and live["skipped"] > 10 and live["errors"] == 0
        assert service.frames.latest(timeout=1) is not None
        report = service.stop()
        assert report is not None and report.failures == 0

    def test_restart_resumes_from_the_database(
        self, tmp_path: Path, video: Path, layout: CameraLayout
    ) -> None:
        cfg = service_config(tmp_path, live_frames=False)
        cam = camera(video, speed=8.0)
        first = CameraService(cam, cfg, layout=layout, detector=SeatedGuest(),
                              source=build_source(cam), privacy=None, timer_scale=0.1)  # fmt: skip
        first.start()
        assert first.wait(timeout=30)
        first.stop()
        source = cam.source.model_copy(update={"start_time": T0 + timedelta(seconds=60)})
        later = cam.model_copy(update={"source": source})  # 60 s later: an outage
        second = CameraService(
            later, cfg, layout=layout, detector=SeatedGuest(), source=build_source(later),
            privacy=None, timer_scale=0.1,
        )  # fmt: skip
        second.start()
        assert second.wait(timeout=30)
        second.stop()
        repo = Repository.open(tmp_path / "db.sqlite")
        runs = repo.runs("cam01")
        assert len(runs) == 2 and runs[1]["resumed_from"] is not None
        (session,) = repo.sessions("cam01", "T1")  # one session across both runs
        assert session["status"] == "open" and session["unobserved_seconds"] > 40
        assert check_consistency(repo).ok

    def test_live_frames_need_a_privacy_filter(self, tmp_path: Path, video: Path) -> None:
        cam = camera(video)
        with pytest.raises(ValueError, match="anonymisation"):
            CameraService(cam, service_config(tmp_path), layout=None, detector=SeatedGuest(),
                          source=build_source(cam), privacy=None)  # fmt: skip

    def test_stop_while_running(self, tmp_path: Path, video: Path, layout: CameraLayout) -> None:
        cam = camera(video, speed=1.0, loop=True)  # would run forever
        service = CameraService(cam, service_config(tmp_path), layout=layout,
                                detector=SeatedGuest(), source=build_source(cam),
                                privacy=PrivacyFilter(), timer_scale=0.1)  # fmt: skip
        service.start()
        time.sleep(1.5)
        t0 = time.monotonic()
        report = service.stop()
        assert time.monotonic() - t0 < 10
        assert report is not None and report.failures == 0
        assert service.health()["status"] == "stopped"


class TestMemoryWatch:
    @staticmethod
    def watch(**kw: float) -> MemoryWatch:
        args = {"sample_s": 60.0, "warmup_s": 1800.0, "window_s": 21_600.0,
                "min_span_s": 7200.0, "max_slope_mb_per_h": 20.0} | kw  # fmt: skip
        return MemoryWatch(**args)  # type: ignore[arg-type]

    @staticmethod
    def feed(w: MemoryWatch, hours: float, mb_per_h: float, base: float = 4000.0) -> None:
        mono = 0.0
        while mono <= hours * 3600:
            if w.due(mono):
                w.add(mono, base + mb_per_h * mono / 3600)
            mono += 10.0

    def test_steady_growth_is_reported_after_the_minimum_span(self) -> None:
        w = self.watch()
        self.feed(w, 2.0, 40.0)  # 1.5 h of samples after the 30 min warm-up
        assert w.trend().slope_mb_per_h is None and w.problems() == []
        self.feed(w := self.watch(), 3.0, 40.0)
        tr = w.trend()
        assert tr.slope_mb_per_h == pytest.approx(40.0, abs=0.5) and tr.span_h >= 2
        ((severity, detail),) = w.problems()
        assert severity == "warning" and "40.0 MB/h" in detail

    def test_flat_or_slow_memory_is_healthy(self) -> None:
        for rate in (0.0, 10.0):
            w = self.watch()
            self.feed(w, 8.0, rate)
            assert w.problems() == []
            assert w.trend().span_h <= 6.0  # the window slides

    def test_warmup_growth_and_a_plateau_are_not_a_leak(self) -> None:
        w = self.watch()
        mono = 0.0
        while mono <= 6 * 3600:
            if w.due(mono):  # +500 MB in the first 25 min (warm-up), then flat
                w.add(mono, 4000.0 + min(mono, 1500.0) / 3)
            mono += 10.0
        assert w.trend().samples > 0 and w.problems() == []

    def test_absolute_limit(self) -> None:
        w = self.watch(warmup_s=0.0, limit_mb=3000.0)
        w.due(0.0)
        w.add(0.0, 3500.0)
        assert w.problems() == [("error", "memory 3500 MB above 3000 MB")]

    def test_rejects_a_span_longer_than_the_window(self) -> None:
        with pytest.raises(ValueError):
            self.watch(min_span_s=30_000.0)

    def test_service_reports_growing_memory(
        self, tmp_path: Path, video: Path, layout: CameraLayout
    ) -> None:
        cam = camera(video, speed=1.0, loop=True)
        config = service_config(
            tmp_path, live_frames=False, memory_sample_s=0.05, memory_warmup_s=0.0,
            memory_window_s=60.0, memory_min_span_s=0.5, memory_max_slope_mb_per_h=20.0,
        )  # fmt: skip
        service = CameraService(
            cam, config, layout=layout, detector=SeatedGuest(), source=build_source(cam),
            privacy=None, timer_scale=0.1,
        )  # fmt: skip
        grow = iter(range(10**6))
        service._memory_probe = lambda: 4000.0 + next(grow)  # 1 MB per sample: ~72 GB/h
        service.start()
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                health = service.health()
                if any(c["check"] == "memory" for c in health["checks"]):
                    break
                time.sleep(0.1)
            assert health["status"] == ServiceStatus.DEGRADED.value
            (check,) = [c for c in health["checks"] if c["check"] == "memory"]
            assert check["severity"] == "warning" and "MB/h" in check["detail"]
            assert health["memory_trend"]["slope_mb_per_h"] > 20
        finally:
            service.stop()
