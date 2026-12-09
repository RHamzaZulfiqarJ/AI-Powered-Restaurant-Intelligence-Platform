"""Module 3.3 — REST API: every endpoint, including error cases.

History comes from a real database written by the engine (fake detector, cam01
layout): a guest sits at T1, leaves (session completed), and a new guest arrives
(session open). Live state comes from fake services, and once from a real
``CameraService`` on a synthetic video.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from restaurant_ai.annotation.privacy import PrivacyFilter
from restaurant_ai.api import ApiContext, create_app
from restaurant_ai.api.config import ApiConfig
from restaurant_ai.camera.config import CameraConfig, CamerasConfig, RtspSourceConfig
from restaurant_ai.camera.sources import build_source
from restaurant_ai.database import Repository
from restaurant_ai.database.connection import connect_readonly
from restaurant_ai.pipeline.engine import CameraEngine, FrameOutput
from restaurant_ai.pipeline.service import CameraService, LiveState
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout
from tests.unit.service_fakes import (
    T0,
    SeatedGuest,
    camera,
    frames,
    service_config,
    write_video,
)

SECRET_URL = "rtsp://admin:hunter2@10.0.0.9/stream"


def live_state(out: FrameOutput, camera_id: str = "cam01") -> LiveState:
    return LiveState(
        camera_id, out.frame.timestamp, out.frame.sequence, out.raw_count,
        out.smoothed_count, out.readout.as_dict(), out.tables,
    )  # fmt: skip


@pytest.fixture
def layout() -> CameraLayout:
    return load_layout(layout_path("cam01"))


class FakeService:
    def __init__(self, camera_id: str, live: LiveState | None, **health: Any) -> None:
        self._id, self._live = camera_id, live
        self._health: dict[str, Any] = {
            "camera": camera_id, "status": "running", "camera_status": "connected",
            "camera_fps": 25.0, "camera_last_error": None, "processing_fps": 3.0,
            "target_fps": 3.0, "checks": [], "database_checks": {"ok": True},
            "ms": {"detect_p50": 40.0}, "memory_mb": {"private": 4000.0},
        } | health  # fmt: skip

    @property
    def camera_id(self) -> str:
        return self._id

    layout = None  # the API falls back to the hand-drawn layout in the context
    frames = None
    max_viewers = 8

    def health(self) -> dict[str, Any]:
        return self._health

    def live_state(self) -> LiveState | None:
        return self._live


@pytest.fixture(scope="module")
def history(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, LiveState]:
    """Database with one completed and one open session on T1; the last live state."""
    db = tmp_path_factory.mktemp("api") / "history.sqlite"
    detector = SeatedGuest()
    engine = CameraEngine("cam01", 3.0, load_layout(layout_path("cam01")), detector,
                          timer_scale=0.1, db_path=db)  # fmt: skip
    out = None
    for i, f in enumerate(frames(270)):  # 90 s: here 10 s, away 50 s, back 30 s
        detector.present = i < 30 or i >= 180
        out = engine.process(f)
    assert out is not None
    report = engine.finish()
    assert report.failures == 0 and report.consistency and report.consistency["ok"]
    return db, live_state(out)


def make_context(
    db: Path, layout: CameraLayout, services: dict[str, Any], *, second_camera: bool = False
) -> ApiContext:
    cams = [CameraConfig(camera_id="cam01", branch_id="b1", name="Main room",
                         source=RtspSourceConfig(url_env="CAM01_URL"))]  # fmt: skip
    layouts = {"cam01": layout}
    if second_camera:
        cams.append(CameraConfig(camera_id="cam02", branch_id="b1", name="Terrace",
                                 source=RtspSourceConfig(url_env="CAM02_URL")))  # fmt: skip
        layouts["cam02"] = layout.model_copy(update={"camera_id": "cam02"})
    unmapped = RtspSourceConfig(url_env="CAM09_URL")
    cams.append(CameraConfig(camera_id="cam09", branch_id="b1", name="Unmapped",
                             enabled=False, source=unmapped))  # fmt: skip
    return ApiContext(
        config=ApiConfig(version=1, default_limit=500, max_limit=1000),
        cameras=CamerasConfig(version=1, cameras=tuple(cams)),
        layouts=layouts,
        db_path=db,
        services=services,
    )


@pytest.fixture
def client(
    history: tuple[Path, LiveState], layout: CameraLayout, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("CAM01_URL", SECRET_URL)
    db, live = history
    context = make_context(db, layout, {"cam01": FakeService("cam01", live)})
    with TestClient(create_app(context)) as c:
        yield c


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"} and body["error"]["code"] == code
    assert body["error"]["message"]
    return dict(body["error"])


class TestSystem:
    def test_health_ok(self, client: TestClient) -> None:
        r = client.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok" and body["pipeline"] and body["database"]
        cams = {c["camera"]: c for c in body["cameras"]}
        assert cams["cam01"]["running"] and cams["cam01"]["processing_fps"] == 3.0
        assert cams["cam09"] == cams["cam09"] | {"running": False, "status": "not_running"}

    def test_health_degraded_and_down(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        db, live = history
        check = {"check": "memory", "severity": "warning", "detail": "growing"}
        degraded = FakeService("cam01", live, status="degraded", checks=[check])
        with TestClient(create_app(make_context(db, layout, {"cam01": degraded}))) as c:
            assert c.get("/api/health").json()["status"] == "degraded"
        failed = FakeService("cam01", live, status="failed")
        with TestClient(create_app(make_context(db, layout, {"cam01": failed}))) as c:
            r = c.get("/api/health")
            assert r.status_code == 503 and r.json()["status"] == "down"
        with TestClient(create_app(make_context(db, layout, {}))) as c:
            r = c.get("/api/health")
            assert r.status_code == 503 and not r.json()["pipeline"]

    def test_performance(self, client: TestClient) -> None:
        body = client.get("/api/metrics/performance").json()
        assert body["cameras"]["cam01"]["ms"]["detect_p50"] == 40.0

    def test_checks(self, history: tuple[Path, LiveState], layout: CameraLayout) -> None:
        db, live = history
        healthy = FakeService("cam01", live)
        with TestClient(create_app(make_context(db, layout, {"cam01": healthy}))) as c:
            body = c.get("/api/checks").json()
            assert body["ok"] and body["history"] is None
            assert body["cameras"]["cam01"] == {"live": [], "history": {"ok": True}}
            verified = c.get("/api/checks", params={"verify": "true"}).json()
            assert verified["ok"] and verified["history"]["ok"]
            assert verified["history"]["checked"]["sessions"] == 2
        bad = FakeService("cam01", live, database_checks={"ok": False, "errors": 1})
        with TestClient(create_app(make_context(db, layout, {"cam01": bad}))) as c:
            assert c.get("/api/checks").json()["ok"] is False


class TestCameras:
    def test_list_never_exposes_urls_or_credentials(self, client: TestClient) -> None:
        r = client.get("/api/cameras")
        assert r.status_code == 200
        assert "hunter2" not in r.text and "rtsp://" not in r.text and "CAM01_URL" not in r.text
        cams = {c["camera_id"]: c for c in r.json()}
        assert cams["cam01"]["source_type"] == "rtsp" and cams["cam01"]["running"]
        assert cams["cam01"]["has_layout"] and cams["cam01"]["tables"] > 0
        assert cams["cam01"]["camera_status"] == "connected"
        assert cams["cam09"]["running"] is False and cams["cam09"]["has_layout"] is False

    def test_one_camera_and_unknown(self, client: TestClient) -> None:
        assert client.get("/api/cameras/cam01").json()["name"] == "Main room"
        error(client.get("/api/cameras/nope"), 404, "camera_not_found")

    def test_tables(self, client: TestClient, layout: CameraLayout) -> None:
        tables = client.get("/api/tables").json()
        assert {t["table_id"] for t in tables} == {t.id for t in layout.tables}
        t1 = next(t for t in tables if t["table_id"] == "T1")
        expected = layout.table("T1")
        assert t1["capacity"] == expected.effective_capacity
        assert [s["id"] for s in t1["seats"]] == [s.id for s in expected.seats]
        assert client.get("/api/tables", params={"camera_id": "cam09"}).json() == []
        error(client.get("/api/tables", params={"camera_id": "nope"}), 404, "camera_not_found")

    def test_layout(self, client: TestClient, layout: CameraLayout) -> None:
        body = client.get("/api/config/tables", params={"camera_id": "cam01"}).json()
        assert body["hash"] == layout.content_hash()
        assert CameraLayout.model_validate(body["layout"]) == layout  # round-trips
        error(client.get("/api/config/tables", params={"camera_id": "cam09"}), 404,
              "layout_not_found")  # fmt: skip
        err = error(client.get("/api/config/tables"), 422, "invalid_request")
        assert err["details"][0]["location"] == "query.camera_id"


class TestOccupancy:
    def test_current(self, client: TestClient, history: tuple[Path, LiveState]) -> None:
        _, live = history
        body = client.get("/api/occupancy/current").json()
        cams = {c["camera_id"]: c for c in body["cameras"]}
        cam01 = cams["cam01"]
        assert cam01["status"] == "live" and cam01["camera_status"] == "connected"
        assert cams["cam09"]["status"] == "not_running" and cams["cam09"]["tables"] == []
        t1 = next(t for t in cam01["tables"] if t["table"] == "T1")
        assert t1["state"] == "occupied" and t1["party"] == 1 and t1["session"] == 2
        expected = live.as_dict()  # the API shows exactly the pipeline's state
        assert cam01["totals"] == expected["totals"] == body["totals"]
        assert len(cam01["tables"]) == len(expected["tables"])
        one = client.get("/api/occupancy/current", params={"camera_id": "cam01"}).json()
        assert [c["camera_id"] for c in one["cameras"]] == ["cam01"]

    def test_table(self, client: TestClient) -> None:
        t1 = client.get("/api/occupancy/tables/T1").json()
        assert t1["camera_id"] == "cam01" and t1["state"] == "occupied"
        error(client.get("/api/occupancy/tables/T99"), 404, "table_not_found")
        error(client.get("/api/occupancy/tables/T1", params={"camera_id": "cam09"}), 404,
              "table_not_found")  # fmt: skip

    def test_ambiguous_and_not_live(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        db, live = history
        services: dict[str, Any] = {"cam01": FakeService("cam01", live),
                                    "cam02": FakeService("cam02", None)}  # fmt: skip
        ctx = make_context(db, layout, services, second_camera=True)
        with TestClient(create_app(ctx)) as c:
            err = error(c.get("/api/occupancy/tables/T1"), 400, "ambiguous_table")
            assert err["details"] == {"cameras": ["cam01", "cam02"]}
            ok = c.get("/api/occupancy/tables/T1", params={"camera_id": "cam01"})
            assert ok.status_code == 200
            error(c.get("/api/occupancy/tables/T1", params={"camera_id": "cam02"}), 409,
                  "camera_not_live")  # fmt: skip
            cams = {x["camera_id"]: x for x in c.get("/api/occupancy/current").json()["cameras"]}
            assert cams["cam02"]["status"] == "starting"


class TestHistory:
    def test_sessions(self, client: TestClient) -> None:
        body = client.get("/api/history/sessions").json()
        assert body["count"] == 2 and not body["truncated"] and body["limit"] == 500
        first, second = body["items"]
        assert (first["table_id"], first["session_no"], first["status"]) == ("T1", 1, "completed")
        assert first["duration_seconds"] > 0 and first["peak_count"] == 1
        assert second["status"] == "open" and second["ended_at"] is None
        only_open = client.get("/api/history/sessions", params={"status": "open"}).json()
        assert [s["session_no"] for s in only_open["items"]] == [2]
        page = client.get("/api/history/sessions", params={"limit": 1}).json()
        assert page["count"] == 1 and page["truncated"]
        later = client.get("/api/history/sessions",
                           params={"from": second["started_at"]}).json()  # fmt: skip
        assert [s["session_no"] for s in later["items"]] == [2]

    def test_events_and_counts(self, client: TestClient) -> None:
        events = client.get("/api/history/events", params={"table_id": "T1"}).json()["items"]
        states = [e["to_state"] for e in events]
        assert states[0] == "occupied" and "away" in states and states[-1] == "occupied"
        assert all(e["shown"] for e in events) and events == sorted(events, key=lambda e: e["ts"])
        every = client.get("/api/history/events", params={"shown_only": "false"}).json()
        assert every["count"] >= len(events)
        counts = client.get("/api/history/counts", params={"table_id": "T1"}).json()["items"]
        assert counts and counts[0]["to_count"] == 1

    def test_metrics(self, client: TestClient) -> None:
        body = client.get("/api/history/metrics", params={"table_id": "T1"}).json()
        (hour,) = body["items"]
        assert hour["hour"].startswith("2026-12-07T18:00:00")
        assert hour["in_use_seconds"] > 0 and hour["sessions_started"] == 2

    def test_time_range_filters(self, client: TestClient) -> None:
        start = (T0 + timedelta(seconds=30)).isoformat()
        end = (T0 + timedelta(seconds=55)).isoformat()
        body = client.get("/api/history/events", params={"from": start, "to": end}).json()
        assert all(start <= e["ts"] < end for e in body["items"])

    @pytest.mark.parametrize(
        ("params", "message"),
        [
            ({"from": "2026-12-07T18:00:00"}, "timezone"),
            ({"from": "2026-12-07T19:00:00Z", "to": "2026-12-07T18:00:00Z"}, "before"),
            ({"from": "yesterday"}, "invalid parameters"),
            ({"limit": 0}, "invalid parameters"),
            ({"limit": 5000}, "at most 1000"),
            ({"status": "closed"}, "invalid parameters"),
        ],
    )
    def test_invalid_parameters(
        self, client: TestClient, params: dict[str, Any], message: str
    ) -> None:
        err = error(client.get("/api/history/sessions", params=params), 422, "invalid_request")
        assert message in err["message"]

    def test_unknown_camera(self, client: TestClient) -> None:
        for path in ("sessions", "events", "counts", "metrics"):
            error(client.get(f"/api/history/{path}", params={"camera_id": "nope"}), 404,
                  "camera_not_found")  # fmt: skip

    def test_missing_database(self, tmp_path: Path, layout: CameraLayout) -> None:
        ctx = make_context(tmp_path / "none.sqlite", layout, {})
        with TestClient(create_app(ctx)) as c:
            error(c.get("/api/history/sessions"), 503, "database_unavailable")
            assert c.get("/api/health").json()["database"] is False
        assert not (tmp_path / "none.sqlite").exists()  # the API never creates it


class TestErrorsAndSafety:
    def test_unknown_route_and_method(self, client: TestClient) -> None:
        error(client.get("/api/nope"), 404, "not_found")
        error(client.post("/api/health"), 405, "method_not_allowed")

    def test_unexpected_error_is_generic(
        self, history: tuple[Path, LiveState], layout: CameraLayout
    ) -> None:
        class Broken(FakeService):
            def health(self) -> dict[str, Any]:
                raise RuntimeError("secret internals")

        db, live = history
        ctx = make_context(db, layout, {"cam01": Broken("cam01", live)})
        with TestClient(create_app(ctx), raise_server_exceptions=False) as c:
            r = c.get("/api/health")
            error(r, 500, "internal_error")
            assert "secret" not in r.text

    def test_reads_are_read_only(self, history: tuple[Path, LiveState]) -> None:
        db, _ = history
        conn = connect_readonly(db)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM occupancy_sessions")
        conn.close()
        repo = Repository.open(db)  # the data is intact
        assert len(repo.sessions("cam01")) == 2
        repo.close()

    def test_openapi_documents_every_route(self, client: TestClient) -> None:
        paths = set(client.get("/openapi.json").json()["paths"])
        assert paths == {
            "/api/health", "/api/metrics/performance", "/api/checks", "/api/cameras",
            "/api/cameras/{camera_id}", "/api/tables", "/api/config/tables",
            "/api/occupancy/current", "/api/occupancy/tables/{table_id}",
            "/api/history/sessions", "/api/history/events", "/api/history/counts",
            "/api/history/metrics",
            "/stream/{camera_id}",
            "/stream/{camera_id}/snapshot.jpg",
            "/live",
        }  # fmt: skip
        assert client.get("/", follow_redirects=False).headers["location"] == "/docs"


class TestApp:
    def test_lifespan_builds_the_context_without_the_pipeline(self) -> None:
        app = create_app(config=ApiConfig(version=1, start_pipeline=False))
        with TestClient(app) as c:
            cams = c.get("/api/cameras").json()
            assert any(x["camera_id"] == "cam01" and x["has_layout"] for x in cams)
            r = c.get("/api/health")
            assert r.status_code == 503 and r.json()["pipeline"] is False

    def test_api_matches_a_running_service(
        self,
        tmp_path: Path,
        layout: CameraLayout,
    ) -> None:
        cam = camera(write_video(tmp_path / "clip.avi"))
        service = CameraService(
            cam, service_config(tmp_path), layout=layout, detector=SeatedGuest(),
            source=build_source(cam), privacy=PrivacyFilter(), timer_scale=0.1,
        )  # fmt: skip
        ctx = make_context(tmp_path / "db.sqlite", layout, {"cam01": service})
        service.start()
        try:
            assert service.wait(timeout=30)
            with TestClient(create_app(ctx)) as c:
                body = c.get("/api/occupancy/current", params={"camera_id": "cam01"}).json()
                live = service.live_state()
                assert live is not None
                expected = live.as_dict()
                (cam01,) = body["cameras"]
                assert cam01["totals"] == expected["totals"]
                got = {t["table"]: (t["state"], t["party"]) for t in cam01["tables"]}
                assert got == {t["table"]: (t["state"], t["party"]) for t in expected["tables"]}
                assert got["T1"] == ("occupied", 1)
                perf = c.get("/api/metrics/performance").json()["cameras"]["cam01"]
                assert perf["frames_processed"] >= 30
        finally:
            service.stop()
        with TestClient(create_app(ctx)) as c:  # history written by the service
            sessions = c.get("/api/history/sessions").json()["items"]
            assert [(s["table_id"], s["status"]) for s in sessions] == [("T1", "open")]
            assert c.get("/api/checks", params={"verify": "true"}).json()["history"]["ok"]
