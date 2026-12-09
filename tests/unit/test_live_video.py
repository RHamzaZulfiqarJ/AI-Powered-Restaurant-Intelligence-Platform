"""Module 3.4 — live video: frame buffer leases, render on demand, MJPEG stream,
snapshot, viewer page, and that streamed faces have passed the privacy filter."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from restaurant_ai.annotation.privacy import PrivacyFilter, face_region
from restaurant_ai.api import ApiContext, create_app
from restaurant_ai.api.app import end_live_streams
from restaurant_ai.api.config import ApiConfig
from restaurant_ai.api.routes import stream as stream_route
from restaurant_ai.camera.config import CameraConfig, CamerasConfig, WebcamSourceConfig
from restaurant_ai.camera.sources import build_source
from restaurant_ai.camera.types import Image
from restaurant_ai.detection.types import BoundingBox, Detection
from restaurant_ai.pipeline.live import FrameBuffer
from restaurant_ai.pipeline.service import CameraService, LiveState
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout
from tests.unit.service_fakes import SeatedGuest, camera, service_config, write_video

JPEG = cv2.imencode(".jpg", np.full((90, 160, 3), 128, np.uint8))[1].tobytes()
MARK = (255, 0, 255)  # BGR magenta painted by the spy filter


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def wanted(buf: FrameBuffer) -> bool:
    return buf.wanted  # a call: mypy does not carry narrowing of the property across steps


class TestFrameBuffer:
    def test_frames_carry_capture_time_and_sequence(self) -> None:
        buf = FrameBuffer()
        assert buf.latest(timeout=0.01) is None
        ts = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
        threading.Timer(0.05, lambda: buf.publish(JPEG, timestamp=ts, captured_perf=1.0)).start()
        frame = buf.latest(timeout=2)
        assert frame is not None and frame.sequence == 0 and frame.jpeg == JPEG
        assert frame.timestamp == ts and frame.captured_perf == 1.0
        assert buf.latest(after=0, timeout=0.01) is None
        buf.close()
        assert buf.closed and buf.latest(after=0, timeout=2) is None  # closed: no wait

    def test_renders_only_while_wanted(self) -> None:
        clock = Clock()
        buf = FrameBuffer(demand_s=10, lease_s=10, clock=clock)
        assert not wanted(buf)
        token = buf.open_viewer(max_viewers=2)
        assert token is not None and wanted(buf) and buf.stats()["viewers"] == 1
        buf.close_viewer(token)
        assert not wanted(buf)
        buf.request()  # a snapshot asks for frames for 10 s
        clock.now += 9
        assert wanted(buf)
        clock.now += 2
        assert not wanted(buf)
        assert FrameBuffer(always_render=True).wanted
        assert not FrameBuffer(enabled=False, always_render=True).wanted

    def test_viewer_limit_and_lease_expiry(self) -> None:
        clock = Clock()
        buf = FrameBuffer(lease_s=10, clock=clock)
        a, b = buf.open_viewer(2), buf.open_viewer(2)
        assert a is not None and b is not None and buf.open_viewer(2) is None
        clock.now += 8
        buf.latest(timeout=0, viewer=a)  # a renews its lease, b does not
        clock.now += 5
        assert buf.stats()["viewers"] == 1  # b's clean-up never ran: expired anyway
        assert buf.open_viewer(2) is not None

    def test_clean_frames_have_their_own_slot_and_request(self) -> None:
        clock = Clock()
        buf = FrameBuffer(demand_s=10, clock=clock)
        assert not wanted(buf)
        buf.request(clean=True)
        assert buf.clean_wanted and wanted(buf) and not buf.annotated_wanted
        buf.publish(b"annotated")
        buf.publish(b"clean", clean=True)
        buf.publish(b"clean2", clean=True)
        annotated, clean = buf.latest(timeout=0), buf.latest(timeout=0, clean=True)
        assert annotated is not None and annotated.jpeg == b"annotated" and annotated.sequence == 0
        assert clean is not None and clean.jpeg == b"clean2" and clean.sequence == 1
        clock.now += 11
        assert not buf.clean_wanted

    def test_latency_stats(self) -> None:
        buf = FrameBuffer()
        for age in (100.0, 200.0, 300.0, None):
            buf.record_sent(age)
        stats = buf.stats()
        assert stats["sent"] == 4 and stats["age_p50_ms"] == 200.0 and stats["age_p95_ms"] == 300.0


# ------------------------------------------------------------------ API


class FakeService:
    def __init__(self, camera_id: str = "cam01", *, enabled: bool = True) -> None:
        self._id = camera_id
        self.frames = FrameBuffer(enabled=enabled)
        self.max_viewers = 2
        self.layout = None

    @property
    def camera_id(self) -> str:
        return self._id

    def health(self) -> dict[str, Any]:
        return {"status": "running", "camera_status": "connected", "checks": []}

    def live_state(self) -> LiveState | None:
        return None


def context(services: dict[str, Any], tmp_path: Path) -> ApiContext:
    cams = tuple(
        CameraConfig(camera_id=cid, branch_id="b1", name=cid, source=WebcamSourceConfig())
        for cid in ("cam01", "cam02")
    )
    return ApiContext(
        config=ApiConfig(version=1),
        cameras=CamerasConfig(version=1, cameras=cams),
        layouts={},
        db_path=tmp_path / "none.sqlite",
        services=services,
    )


def parts(body: bytes) -> list[tuple[dict[str, str], bytes]]:
    """Split a multipart/x-mixed-replace body into (headers, JPEG) parts."""
    out = []
    for chunk in body.split(b"--frame\r\n")[1:]:
        head, _, rest = chunk.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        jpeg = rest[: int(headers["Content-Length"])]
        out.append((headers, jpeg))
    return out


@pytest.fixture
def fake() -> Iterator[FakeService]:
    service = FakeService()
    stop = threading.Event()

    def produce() -> None:  # a camera publishing frames ~20 per second
        ts = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
        while not stop.is_set():
            service.frames.publish(JPEG, timestamp=ts, captured_perf=time.perf_counter())
            stop.wait(0.05)

    thread = threading.Thread(target=produce, daemon=True)
    thread.start()
    yield service
    stop.set()
    thread.join()


class TestStreamApi:
    def test_mjpeg_parts_are_jpegs_with_timing_headers(
        self, fake: FakeService, tmp_path: Path
    ) -> None:
        with TestClient(create_app(context({"cam01": fake}, tmp_path))) as c:
            r = c.get("/stream/cam01", params={"max_frames": 3})
            assert r.status_code == 200
            assert r.headers["content-type"] == "multipart/x-mixed-replace; boundary=frame"
            assert r.headers["cache-control"] == "no-store"
            got = parts(r.content)
            assert len(got) == 3
            seqs = [int(h["X-Frame-Sequence"]) for h, _ in got]
            assert seqs == sorted(set(seqs))  # newer frames only, never repeated
            for headers, jpeg in got:
                assert jpeg == JPEG and headers["Content-Type"] == "image/jpeg"
                assert headers["X-Frame-Timestamp"].startswith("2026-12-08T12:00:00")
                assert 0 <= float(headers["X-Frame-Age-Ms"]) < 1000
            stats = fake.frames.stats()
            assert stats["viewers"] == 0 and stats["sent"] == 3  # lease released

    def test_a_new_viewer_never_gets_a_stale_frame(self, tmp_path: Path) -> None:
        service = FakeService()
        service.frames.publish(b"old", captured_perf=time.perf_counter() - 60)  # a minute ago

        def fresh() -> None:
            service.frames.publish(JPEG, captured_perf=time.perf_counter())

        threading.Timer(0.3, fresh).start()
        with TestClient(create_app(context({"cam01": service}, tmp_path))) as c:
            r = c.get("/stream/cam01", params={"max_frames": 1})
            ((headers, jpeg),) = parts(r.content)
            assert jpeg == JPEG and float(headers["X-Frame-Age-Ms"]) < 2000

    def test_viewer_limit(self, fake: FakeService, tmp_path: Path) -> None:
        held = [fake.frames.open_viewer(2), fake.frames.open_viewer(2)]
        with TestClient(create_app(context({"cam01": fake}, tmp_path))) as c:
            r = c.get("/stream/cam01", params={"max_frames": 1})
            assert r.status_code == 503 and r.json()["error"]["code"] == "too_many_viewers"
            for token in held:
                assert token is not None
                fake.frames.close_viewer(token)
            assert c.get("/stream/cam01", params={"max_frames": 1}).status_code == 200

    def test_stream_ends_when_the_camera_stops(self, tmp_path: Path) -> None:
        service = FakeService()
        threading.Timer(0.3, service.frames.close).start()
        with TestClient(create_app(context({"cam01": service}, tmp_path))) as c:
            r = c.get("/stream/cam01")  # no max_frames: ends because the buffer closed
            assert r.status_code == 200 and r.content == b""
        assert service.frames.stats()["viewers"] == 0

    def test_shutdown_ends_open_streams(self, fake: FakeService, tmp_path: Path) -> None:
        app = create_app(context({"cam01": fake}, tmp_path))
        threading.Timer(0.5, end_live_streams, args=(app,)).start()  # what Ctrl+C does
        with TestClient(app) as c:
            t0 = time.monotonic()
            r = c.get("/stream/cam01")  # endless until shutdown begins
            assert r.status_code == 200 and time.monotonic() - t0 < 3
        assert fake.frames.closed and fake.frames.stats()["viewers"] == 0
        assert end_live_streams(create_app(context({}, tmp_path))) == 0

    def test_errors(self, tmp_path: Path) -> None:
        services: dict[str, Any] = {"cam02": FakeService("cam02", enabled=False)}
        with TestClient(create_app(context(services, tmp_path))) as c:
            r = c.get("/stream/nope")
            assert r.status_code == 404 and r.json()["error"]["code"] == "camera_not_found"
            r = c.get("/stream/cam01")
            assert r.status_code == 409 and r.json()["error"]["code"] == "camera_not_live"
            r = c.get("/stream/cam02/snapshot.jpg")
            assert r.status_code == 409 and r.json()["error"]["code"] == "live_frames_disabled"

    def test_snapshot(self, fake: FakeService, tmp_path: Path) -> None:
        with TestClient(create_app(context({"cam01": fake}, tmp_path))) as c:
            r = c.get("/stream/cam01/snapshot.jpg")
            assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
            assert r.content == JPEG and int(r.headers["x-frame-sequence"]) >= 0

    def test_snapshot_without_frames(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stream_route, "SNAPSHOT_WAIT_S", 0.2)
        idle = FakeService()
        with TestClient(create_app(context({"cam01": idle}, tmp_path))) as c:
            r = c.get("/stream/cam01/snapshot.jpg")
            assert r.status_code == 503 and r.json()["error"]["code"] == "no_frame"
        assert idle.frames.wanted  # the request asked the service to render

    def test_viewer_page(self, tmp_path: Path) -> None:
        with TestClient(create_app(context({}, tmp_path))) as c:
            r = c.get("/live")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
            assert '"/stream/"' in r.text and "/api/occupancy/current" in r.text
            assert '"/ws/live"' in r.text  # push first, polling only as the fallback
            assert "http://" not in r.text and "https://" not in r.text  # no external resources


# ------------------------------------------------------------------ real service


class SpyPrivacy(PrivacyFilter):
    """Paints every pose-derived head region solid magenta and counts the calls."""

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self.calls, self.fail = 0, fail

    def apply(self, image: Image, people: Sequence[Detection]) -> list[BoundingBox]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("face detector unavailable")
        h, w = image.shape[:2]
        regions = [r for p in people if (r := face_region(p, w, h)) is not None]
        for r in regions:
            image[int(r.y1) : int(r.y2), int(r.x1) : int(r.x2)] = MARK
        return regions


def real_service(
    tmp_path: Path, privacy: PrivacyFilter, *, layout: CameraLayout | None = None
) -> CameraService:
    # camera-like size: at 320x180 the fixed-size overlays (header, capacity badge) would
    # cover the test person's head and hide what the privacy filter did
    clip = write_video(tmp_path / "clip.avi", seconds=10, size=(1280, 720))
    cam = camera(clip, speed=1.0, loop=True)
    return CameraService(
        cam, service_config(tmp_path, live_frames=True), layout=layout,
        detector=SeatedGuest(), source=build_source(cam), privacy=privacy, timer_scale=0.1,
    )  # fmt: skip


class TestRealService:
    def test_renders_only_for_viewers_and_streams_blurred_faces(self, tmp_path: Path) -> None:
        spy = SpyPrivacy()
        service = real_service(tmp_path, spy)  # no layout: no seat tint over the head
        ctx = context({"cam01": service}, tmp_path)
        service.start()
        try:
            time.sleep(1.5)
            assert service.health()["frames_processed"] >= 3
            assert spy.calls == 0 and service.health()["live_frames"]["rendered"] == 0
            with TestClient(create_app(ctx)) as c:
                r = c.get("/stream/cam01", params={"max_frames": 2})
                assert r.status_code == 200
                (_, _first), (_, second) = parts(r.content)
            assert spy.calls >= 2
            decoded = cv2.imdecode(np.frombuffer(second, np.uint8), cv2.IMREAD_COLOR)
            assert decoded is not None
            image = np.asarray(decoded, dtype=np.uint8)
            h, w = image.shape[:2]
            person = Detection(0, "person", 0.9,
                               BoundingBox(0.67 * w, 0.21 * h, 0.73 * w, 0.41 * h))  # fmt: skip
            head = face_region(person, w, h)
            assert head is not None
            cy, cx = int((head.y1 + head.y2) / 2), int((head.x1 + head.x2) / 2)
            b, g, r_ = (int(v) for v in image[cy, cx])
            assert r_ > 200 and b > 200 and g < 60  # the face area is what the filter painted
            # viewer gone: rendering stops
            time.sleep(0.5)
            rendered = service.health()["live_frames"]["rendered"]
            time.sleep(1.0)
            live = service.health()["live_frames"]
            assert live["viewers"] == 0 and live["rendered"] == rendered
        finally:
            service.stop()

    def test_clean_snapshot_for_a_reference_picture(self, tmp_path: Path) -> None:
        spy = SpyPrivacy()
        service = real_service(tmp_path, spy, layout=load_layout(layout_path("cam01")))
        service.start()
        try:
            time.sleep(1.0)
            with TestClient(create_app(context({"cam01": service}, tmp_path))) as c:
                r = c.get("/stream/cam01/snapshot.jpg", params={"clean": "true"})
            assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
            decoded = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
            assert decoded is not None
            image = np.asarray(decoded, dtype=np.uint8)
            h, w = image.shape[:2]
            assert (w, h) == (1280, 720)  # full resolution
            person = Detection(0, "person", 0.9,
                               BoundingBox(0.67 * w, 0.21 * h, 0.73 * w, 0.41 * h))  # fmt: skip
            head = face_region(person, w, h)
            assert head is not None
            b, g, r_ = (int(v) for v in image[int((head.y1 + head.y2) / 2),
                                              int((head.x1 + head.x2) / 2)])  # fmt: skip
            assert r_ > 200 and b > 200 and g < 60  # the face is blurred
            # nothing drawn: no header bar, no capacity badge, no table outlines
            body = image[:, :, 0].astype(int)
            mask = np.ones_like(body, bool)
            mask[int(head.y1) : int(head.y2) + 1, int(head.x1) : int(head.x2) + 1] = False
            assert body[mask].std() < 3  # a uniform grey frame, apart from the blurred face
            live = service.health()["live_frames"]
            assert live["rendered"] == 0 and live["rendered_clean"] >= 1  # clean frames only
        finally:
            service.stop()

    def test_failed_anonymisation_publishes_nothing(self, tmp_path: Path) -> None:
        service = real_service(tmp_path, SpyPrivacy(fail=True),
                               layout=load_layout(layout_path("cam01")))  # fmt: skip
        service.frames.always_render = True
        service.start()
        try:
            deadline = time.monotonic() + 10
            while service.health()["live_frames"]["errors"] < 2 and time.monotonic() < deadline:
                time.sleep(0.1)
            live = service.health()["live_frames"]
            assert live["errors"] >= 2 and live["rendered"] == 0
            assert "face detector unavailable" in live["last_error"]
            assert service.frames.latest(timeout=0.2) is None  # no un-blurred frame, ever
            assert service.health()["errors"] == 0  # the analysis is unaffected
        finally:
            service.stop()
