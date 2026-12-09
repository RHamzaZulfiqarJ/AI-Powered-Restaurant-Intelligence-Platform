"""Module 3.5 — automatic table layout: discovery rules on synthetic detections, the
engine switching layouts while running, restart, and the API."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from restaurant_ai.api import ApiContext, create_app
from restaurant_ai.api.config import ApiConfig
from restaurant_ai.camera.config import CamerasConfig
from restaurant_ai.camera.sources import build_source
from restaurant_ai.camera.types import Image
from restaurant_ai.database import Repository, check_consistency
from restaurant_ai.detection.types import (
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
)
from restaurant_ai.layout_discovery import AUTO_SOURCE, LayoutDiscovery, load_auto_layout_config
from restaurant_ai.layout_discovery.discovery import AutoLayoutConfig
from restaurant_ai.occupancy.anchor import AnchorSource
from restaurant_ai.occupancy.association import SeatCandidate
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.engine import CameraEngine
from restaurant_ai.pipeline.service import CameraService
from tests.unit.service_fakes import T0, SeatedGuest, camera, frames, service_config, write_video

W, H = 320, 180


def cfg(**kw: Any) -> AutoLayoutConfig:
    base = load_auto_layout_config().model_copy(
        update={"publish_interval_s": 0.0, "min_sit_s": 5.0, "area_min_sit_s": 20.0}
    )
    return base.model_copy(update=kw)


def det(name: str, box: tuple[float, float, float, float], conf: float = 0.6) -> Detection:
    """A detection from a box in normalised coordinates."""
    x1, y1, x2, y2 = box
    return Detection(60 if name == "dining table" else 56, name, conf,
                     BoundingBox(x1 * W, y1 * H, x2 * W, y2 * H))  # fmt: skip


def seated(x: float, y: float, h: float = 0.3, tid: int = 1) -> SeatCandidate:
    return SeatCandidate(tid, (x, y), h, AnchorSource.BOX)


def feed(d: LayoutDiscovery, checks: int, objects: Sequence[Detection], start: int = 0) -> None:
    for i in range(start, start + checks):
        d.observe_objects(T0 + timedelta(seconds=2 * i), objects)


TABLE = (0.40, 0.40, 0.60, 0.60)


class TestTables:
    def test_a_table_appears_only_after_consistent_detections(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 4, [det("dining table", TABLE)])
        assert d.build(T0, set()) is None  # 4 < confirm_hits
        feed(d, 1, [det("dining table", TABLE)], start=4)
        layout = d.build(T0, set())
        assert layout is not None and [t.id for t in layout.tables] == ["A1"]
        assert layout.reference.source == AUTO_SOURCE
        assert layout.tables[0].effective_capacity == 2  # default before any evidence

    def test_one_off_detections_are_noise(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 1, [det("dining table", TABLE)])
        feed(d, 40, [], start=1)
        assert d.build(T0, set()) is None and d.snapshot()["tables"] == []

    def test_duplicates_and_pieces_make_one_table(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        part = det("dining table", (0.45, 0.45, 0.55, 0.55), conf=0.5)  # inside the table
        left = det("dining table", (0.10, 0.70, 0.30, 0.90))
        right = det("dining table", (0.30, 0.70, 0.50, 0.90))  # touching, same rows
        feed(d, 6, [det("dining table", TABLE), part, left, right])
        layout = d.build(T0, set())
        assert layout is not None and len(layout.tables) == 2
        joined = max(layout.tables, key=lambda t: t.polygon.area)
        xs = [p[0] for p in joined.polygon.points]
        assert min(xs) <= 0.1 and max(xs) >= 0.5  # both halves

    def test_neighbouring_tables_stay_separate_and_seats_never_overlap(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        a, b = (0.30, 0.30, 0.45, 0.45), (0.48, 0.30, 0.63, 0.45)  # a gap between
        feed(d, 6, [det("dining table", a), det("dining table", b)])
        layout = d.build(T0, set())
        assert layout is not None and len(layout.tables) == 2  # validated: no seat overlap
        ta, tb = layout.tables
        assert ta.polygon.overlap_fraction(tb.polygon) < 0.01

    def test_ids_stay_while_a_table_moves_a_little(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        feed(d, 10, [det("dining table", (0.42, 0.41, 0.62, 0.61))], start=6)
        layout = d.build(T0, set())
        assert layout is not None and [t.id for t in layout.tables] == ["A1"]

    def test_removed_only_when_unseen_long_and_not_in_use(self) -> None:
        d = LayoutDiscovery("c", cfg(remove_after_s=60.0), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        later = T0 + timedelta(seconds=600)
        layout = d.build(later, {"A1"})  # occupied tables are often hidden by guests
        assert layout is not None and [t.id for t in layout.tables] == ["A1"]
        assert d.build(later, set()) is None


class TestPlacesAndCapacity:
    def test_learned_places_raise_capacity_and_shape_the_seats(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        places = [(0.38, 0.45), (0.38, 0.55), (0.62, 0.45), (0.62, 0.55)]  # two each side
        for step in range(10):  # 10 s of four people seated
            people = [seated(x, y, tid=i) for i, (x, y) in enumerate(places)]
            d.observe_seated(T0 + timedelta(seconds=step), people, 1.0)
        layout = d.build(T0, set())
        assert layout is not None
        (table,) = layout.tables
        assert table.effective_capacity == 4 and len(table.seats) == 4
        for x, y in places:  # each place has its own seat
            assert sum(s.polygon.contains(x, y) for s in table.seats) == 1

    def test_people_seated_at_once_raise_capacity_immediately(self) -> None:
        d = LayoutDiscovery("c", cfg(min_sit_s=999.0), (W, H))  # no learned places yet
        feed(d, 6, [det("dining table", TABLE)])
        three = [seated(0.42, 0.5, tid=1), seated(0.5, 0.58, tid=2), seated(0.58, 0.5, tid=3)]
        for step in range(3):
            d.observe_seated(T0 + timedelta(seconds=step), three, 1.0)
        layout = d.build(T0, set())
        assert layout is not None and layout.tables[0].effective_capacity == 3

    def test_capacity_never_drops(self) -> None:
        d = LayoutDiscovery("c", cfg(min_sit_s=999.0, peak_window_s=5.0), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        three = [seated(0.42, 0.5, tid=1), seated(0.5, 0.58, tid=2), seated(0.58, 0.5, tid=3)]
        for step in range(3):
            d.observe_seated(T0 + timedelta(seconds=step), three, 1.0)
        assert d.build(T0, set()).tables[0].effective_capacity == 3  # type: ignore[union-attr]
        for step in range(3, 20):  # everyone left long ago
            d.observe_seated(T0 + timedelta(seconds=step), [], 1.0)
        assert d.build(T0, set()).tables[0].effective_capacity == 3  # type: ignore[union-attr]

    def test_a_seating_area_without_a_table(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))  # e.g. a bar counter or a desk
        for step in range(30):
            d.observe_seated(T0 + timedelta(seconds=step),
                             [seated(0.2, 0.5, tid=1), seated(0.27, 0.5, tid=2)], 1.0)  # fmt: skip
        layout = d.build(T0, set())
        assert layout is not None
        (area,) = layout.tables
        assert area.id.startswith("S") and area.effective_capacity == 2
        assert area.tabletop is None

    def test_chairs_add_places_people_outrank_them(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        chair = det("chair", (0.30, 0.42, 0.40, 0.58))
        feed(d, 6, [det("dining table", TABLE), chair])
        layout = d.build(T0, set())
        assert layout is not None and layout.tables[0].effective_capacity == 2
        assert layout.tables[0].seats[0].type.value == "chair"


class TestPublishing:
    def test_jitter_is_not_a_change_and_moves_must_hold(self) -> None:
        d = LayoutDiscovery("c", cfg(publish_interval_s=10.0), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        first = d.update(T0, set())
        assert first is not None
        feed(d, 5, [det("dining table", (0.401, 0.401, 0.601, 0.601))], start=6)
        assert d.update(T0 + timedelta(seconds=20), set()) is None  # jitter
        moved = (0.47, 0.40, 0.67, 0.60)
        feed(d, 40, [det("dining table", moved)], start=11)
        assert d.update(T0 + timedelta(seconds=40), set()) is None  # a move must hold
        again = d.update(T0 + timedelta(seconds=55), set())
        assert again is not None and again.tables[0].id == "A1"

    def test_new_tables_are_published_at_once(self) -> None:
        d = LayoutDiscovery("c", cfg(publish_interval_s=10.0), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        assert d.update(T0, set()) is not None
        feed(d, 6, [det("dining table", TABLE), det("dining table", (0.05, 0.05, 0.2, 0.2))], 6)
        new = d.update(T0 + timedelta(seconds=11), set())
        assert new is not None and len(new.tables) == 2

    def test_snapshot_round_trip(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        for step in range(10):
            d.observe_seated(T0 + timedelta(seconds=step), [seated(0.38, 0.5)], 1.0)
        layout = d.update(T0, set())
        assert layout is not None
        restored = LayoutDiscovery.restore(d.snapshot(), cfg())
        assert restored.published is not None
        assert restored.published.content_hash() == layout.content_hash()
        assert restored.build(T0, set()).content_hash() == layout.content_hash()  # type: ignore[union-attr]


# ------------------------------------------------------------------ engine and service


class Furniture:
    """Fake object model: a table around SeatedGuest's place, and later a second one."""

    name = "fake-objects"

    def __init__(self) -> None:
        self.second = False

    def predict(self, frame: Image) -> DetectionResult:
        h, w = frame.shape[:2]
        dets = [
            Detection(60, "dining table", 0.8, BoundingBox(0.62 * w, 0.36 * h, 0.82 * w, 0.52 * h))
        ]
        if self.second:
            dets.append(
                Detection(60, "dining table", 0.8, BoundingBox(0.1 * w, 0.6 * h, 0.3 * w, 0.8 * h))
            )
        return DetectionResult(tuple(dets), w, h, InferenceTiming(0, 1, 0), "fake")  # fmt: skip


def auto_cfg() -> AutoLayoutConfig:
    return load_auto_layout_config().model_copy(update={"object_interval_s": 0.3})


class TestEngine:
    def test_discovers_occupies_and_relayouts_without_losing_state(self, tmp_path: Path) -> None:
        objects, state = Furniture(), tmp_path / "auto" / "cam01.json"
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), objects, timer_scale=0.1,
                              db_path=tmp_path / "db.sqlite", auto_layout=auto_cfg(),
                              auto_state_path=state)  # fmt: skip
        outs = [engine.process(f) for f in frames(60)]  # 20 s
        assert engine.layout is not None and [t.id for t in engine.layout.tables] == ["A1"]
        a1 = {t.table_id: t for t in outs[-1].tables}["A1"]
        assert a1.state is TableState.OCCUPIED and a1.locked == 1
        session, changes = a1.session_id, engine.layout_changes
        objects.second = True
        more = [engine.process(f) for f in frames(60, start=T0 + timedelta(seconds=20))]
        assert engine.layout_changes > changes and len(engine.layout.tables) == 2
        a1 = {t.table_id: t for t in more[-1].tables}["A1"]
        assert a1.state is TableState.OCCUPIED and a1.session_id == session  # kept
        assert not any(tr.table_id == "A1" for o in more for tr in o.transitions)
        report = engine.finish()
        assert report.failures == 0 and report.consistency and report.consistency["ok"]
        assert state.is_file()
        repo = Repository.open(tmp_path / "db.sqlite")
        versions = repo.conn.execute("SELECT COUNT(*) FROM config_versions").fetchone()[0]
        assert versions >= 2 and check_consistency(repo).ok
        repo.close()
        # restart: the learned layout and the session come back
        again = CameraEngine("cam01", 3.0, None, SeatedGuest(), Furniture(), timer_scale=0.1,
                             db_path=tmp_path / "db.sqlite", resume=True, auto_layout=auto_cfg(),
                             auto_state_path=state)  # fmt: skip
        out = again.process(next(frames(1, start=T0 + timedelta(seconds=41))))
        assert again.layout is not None and again.resumed_from is not None
        assert {t.table_id: t for t in out.tables}["A1"].session_id == session
        again.finish()

    def test_hand_drawn_layout_disables_discovery(self) -> None:
        from restaurant_ai.table_mapping import load_layout
        from restaurant_ai.table_mapping.io import layout_path

        hand = load_layout(layout_path("cam01"))
        engine = CameraEngine("cam01", 3.0, hand, SeatedGuest(), Furniture(),
                              timer_scale=0.1, auto_layout=auto_cfg())  # fmt: skip
        for f in frames(10):
            engine.process(f)
        assert engine.discovery is None and engine.layout is hand


def test_service_and_api_report_the_automatic_layout(tmp_path: Path) -> None:
    cam = camera(write_video(tmp_path / "clip.avi", seconds=12), speed=4.0)
    service = CameraService(
        cam, service_config(tmp_path, live_frames=False), layout=None, detector=SeatedGuest(),
        object_detector=Furniture(), source=build_source(cam), privacy=None, timer_scale=0.1,
        auto_layout=auto_cfg(), auto_state_path=tmp_path / "auto.json",
    )  # fmt: skip
    cams = CamerasConfig(version=1, cameras=(cam,))
    ctx = ApiContext(config=ApiConfig(version=1), cameras=cams, layouts={},
                     db_path=tmp_path / "db.sqlite", services={"cam01": service})  # fmt: skip
    service.start()
    try:
        assert service.wait(timeout=30)
        assert service.layout is not None and service.layout.reference.source == AUTO_SOURCE
        with TestClient(create_app(ctx)) as c:
            (cam01,) = c.get("/api/cameras").json()
            assert cam01["has_layout"] and cam01["layout_source"] == "automatic"
            assert cam01["tables"] == 1
            body = c.get("/api/config/tables", params={"camera_id": "cam01"}).json()
            assert body["source"] == "automatic" and body["layout"]["tables"][0]["id"] == "A1"
            live = c.get("/api/occupancy/tables/A1").json()
            assert live["state"] == "occupied" and live["party"] == 1
    finally:
        service.stop()
    with TestClient(create_app(ctx)) as c:  # history recorded under the automatic layout
        assert [s["table_id"] for s in c.get("/api/history/sessions").json()["items"]] == ["A1"]


@pytest.mark.parametrize("enabled", [True, False])
def test_config_switch(enabled: bool) -> None:
    config = load_auto_layout_config().model_copy(update={"enabled": enabled})
    engine = CameraEngine("x", 3.0, None, SeatedGuest(), Furniture(), auto_layout=config)
    assert (engine.auto_config is not None) is enabled


# ------------------------------------------------------------------ any kind of table


class AnyTable:
    """Fake open-vocabulary detector: a desk the COCO model would not call a table."""

    name = "fake-yoloe"

    def predict(self, frame: Image) -> DetectionResult:
        from restaurant_ai.detection.open_vocab import TABLE, TABLE_CLASS_ID

        h, w = frame.shape[:2]
        desk = Detection(
            TABLE_CLASS_ID, TABLE, 0.5, BoundingBox(0.62 * w, 0.36 * h, 0.82 * w, 0.52 * h)
        )
        return DetectionResult((desk,), w, h, InferenceTiming(0, 1, 0), "fake-yoloe")


class NoTables:
    name = "fake-coco"

    def predict(self, frame: Image) -> DetectionResult:
        h, w = frame.shape[:2]
        return DetectionResult((), w, h, InferenceTiming(0, 1, 0), "fake-coco")


class TestAnyKindOfTable:
    def test_config_prompts_any_table(self) -> None:
        config = load_auto_layout_config()
        assert "table" in config.table_classes and "dining table" in config.table_classes
        td = config.table_detector
        assert td.weights.startswith("yoloe-") and {"desk", "counter"} <= set(td.prompts)

    def test_open_vocabulary_tables_are_discovered(self) -> None:
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), NoTables(), timer_scale=0.1,
                              auto_layout=auto_cfg(), table_detector=AnyTable())  # fmt: skip
        outs = [engine.process(f) for f in frames(60)]
        assert engine.layout is not None and [t.id for t in engine.layout.tables] == ["A1"]
        a1 = {t.table_id: t for t in outs[-1].tables}["A1"]
        assert a1.state is TableState.OCCUPIED  # the guest at the desk is counted

    def test_converts_ultralytics_results(self) -> None:
        import numpy as np

        from restaurant_ai.detection.open_vocab import TABLE, to_result

        class Arr:
            def __init__(self, a: Any) -> None:
                self.a = np.asarray(a)

            def cpu(self) -> Arr:
                return self

            def numpy(self) -> Any:
                return self.a

        class Boxes:
            xyxy = Arr([[10, 20, 110, 90], [5, 5, 4, 50]])  # second box inverted
            conf = Arr([0.8, 0.3])

        class Result:
            boxes = Boxes()
            speed: ClassVar[dict[str, float]] = {"inference": 12.0}

        r = to_result(Result(), 640, 360, "yoloe")
        assert [d.class_name for d in r.detections] == [TABLE, TABLE]
        assert r.detections[1].box.x2 >= r.detections[1].box.x1
        assert r.timing.inference_ms == 12.0

    def test_unavailable_detector_falls_back(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        from restaurant_ai.pipeline import factory

        def offline(*_: Any, **__: Any) -> Any:
            raise OSError("no internet")

        monkeypatch.setattr(factory, "OpenVocabDetector", offline)
        assert factory._table_detector("cam01", load_auto_layout_config()) is None
        assert "dining table' detections only" in caplog.text
        off = load_auto_layout_config()
        off = off.model_copy(
            update={"table_detector": off.table_detector.model_copy(update={"enabled": False})}
        )
        assert factory._table_detector("cam01", off) is None
        assert factory._table_detector("cam01", None) is None


def test_weights_in_their_own_folder(tmp_path: Path) -> None:
    from restaurant_ai.detection.config import ModelTask
    from restaurant_ai.detection.weights import resolve_weights

    (tmp_path / "open_vocab").mkdir()
    (tmp_path / "open_vocab" / "yoloe-26s-seg.pt").write_bytes(b"weights")
    path = resolve_weights("yoloe-26s-seg.pt", ModelTask.DETECT, root=tmp_path,
                           allow_download=False, subdir="open_vocab")  # fmt: skip
    assert path.parent.name == "open_vocab"
    assert "open_vocab/yoloe-26s-seg.pt" in (tmp_path / "manifest.json").read_text()


class FakeYoloe:
    """Counts the text-encoder calls (the encoder is the 254 MB mobileclip file)."""

    def __init__(self) -> None:
        self.calls = 0

    def get_text_pe(self, prompts: list[str]) -> Any:
        import torch

        self.calls += 1
        return torch.arange(len(prompts) * 4, dtype=torch.float32).reshape(1, len(prompts), 4)


class TestPromptEmbeddings:
    """The text encoder runs once; later starts read the cached embeddings."""

    def test_cached_after_the_first_start(self, tmp_path: Path) -> None:
        import torch

        from restaurant_ai.detection.open_vocab import embeddings_path, prompt_embeddings

        weights, prompts = tmp_path / "yoloe-26s-seg.pt", ["table", "desk"]
        first, second = FakeYoloe(), FakeYoloe()
        a = prompt_embeddings(first, prompts, weights)
        b = prompt_embeddings(second, prompts, weights)
        assert first.calls == 1 and second.calls == 0  # no encoder on the second start
        assert torch.equal(a, b) and embeddings_path(weights, prompts).exists()

    def test_new_prompts_or_weights_get_their_own_cache(self, tmp_path: Path) -> None:
        from restaurant_ai.detection.open_vocab import embeddings_path

        w = tmp_path / "yoloe-26s-seg.pt"
        base = embeddings_path(w, ["table", "desk"])
        assert embeddings_path(w, ["table", "counter"]) != base
        assert embeddings_path(tmp_path / "yoloe-26m-seg.pt", ["table", "desk"]) != base
        assert base.parent == tmp_path and base.name.startswith("yoloe-26s-seg.prompts-")

    def test_a_damaged_or_wrong_cache_is_rebuilt(self, tmp_path: Path) -> None:
        import torch

        from restaurant_ai.detection.open_vocab import embeddings_path, prompt_embeddings

        weights, prompts = tmp_path / "yoloe-26s-seg.pt", ["table", "desk"]
        path = embeddings_path(weights, prompts)
        path.write_bytes(b"not a tensor")
        model = FakeYoloe()
        assert prompt_embeddings(model, prompts, weights).shape == (1, 2, 4)
        assert model.calls == 1
        torch.save(torch.zeros(1, 5, 4), path)  # wrong number of prompts
        model = FakeYoloe()
        prompt_embeddings(model, prompts, weights)
        assert model.calls == 1
        assert torch.load(path, weights_only=True).shape == (1, 2, 4)  # repaired


# ------------------------------------------------------------------ the camera is turned


def scene(seed: int, shift: float = 0.0, size: tuple[int, int] = (W, H)) -> Any:
    """A textured static scene (furniture, walls); ``shift`` pans it (fraction of width)."""
    import cv2
    import numpy as np

    w, h = size
    rng = np.random.default_rng(seed)
    big = rng.integers(0, 255, (h // 4, (w * 2) // 4, 3), dtype=np.uint8)
    big = cv2.resize(big, (w * 2, h), interpolation=cv2.INTER_NEAREST)
    x0 = int(shift * w)
    return np.ascontiguousarray(big[:, x0 : x0 + w])


def with_person(image: Any, seed: int) -> tuple[Any, list[Detection]]:
    """A 'person' (a random patch) somewhere in the view, and its detection."""
    import numpy as np

    rng = np.random.default_rng(seed)
    out = image.copy()
    x, y = int(rng.integers(0, W - 60)), int(rng.integers(0, H - 80))
    out[y : y + 80, x : x + 60] = rng.integers(0, 255, (80, 60, 3), dtype=np.uint8)
    return out, [Detection(0, "person", 0.9, BoundingBox(x, y, x + 60, y + 80))]


class TestViewMonitor:
    def test_local_changes_are_not_a_move(self) -> None:
        """What fooled the first version on the phone: light, noise, compression."""
        import cv2
        import numpy as np

        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        base = scene(1, size=(640, 360))
        view.observe(base, [])
        rng = np.random.default_rng(0)
        variants = [
            (base * 0.4).astype(np.uint8),  # darker
            np.clip(base + rng.normal(0, 15, base.shape), 0, 255).astype(np.uint8),  # noise
            cv2.imdecode(cv2.imencode(".jpg", base, [cv2.IMWRITE_JPEG_QUALITY, 30])[1], 1),
        ]
        for image in variants * 3:
            assert view.observe(image, []) is False
            assert view.last is not None and view.last.verdict == "same"

    def test_too_little_evidence_is_never_acted_on(self) -> None:
        import numpy as np

        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        view.observe(scene(1), [])
        plain = np.full((H, W, 3), 128, np.uint8)  # a bare wall, or a dropped stream
        assert not any(view.observe(plain, []) for _ in range(10))
        assert view.last is None  # blank frames give no verdict at all

    def test_a_blank_frame_never_becomes_the_reference(self) -> None:
        import numpy as np

        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        view.observe(np.zeros((H, W, 3), np.uint8), [])  # the stream starts black
        assert not view.has_reference
        view.observe(scene(1), [])
        assert view.has_reference

    def test_people_moving_in_a_fixed_view_are_not_a_move(self) -> None:
        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        base = scene(1)
        for i in range(30):
            image, people = with_person(base, seed=i)
            assert view.observe(image, people) is False
        assert view.last is not None and view.last.verdict == "same"
        assert view.last.shift is not None and view.last.shift < 0.01

    def test_a_turned_camera_is_detected_after_three_checks(self) -> None:
        from restaurant_ai.layout_discovery.view import ViewMonitor

        for moved in (scene(1, shift=0.2), scene(2)):  # a pan; another view entirely
            view = ViewMonitor()
            for _ in range(5):
                assert view.observe(scene(1), []) is False
            results = [view.observe(moved, []) for _ in range(6)]
            assert results.index(True) == 2  # three checks in a row: never on one frame
            assert results.count(True) == 1  # then the new view is the reference

    def test_a_covered_lens_is_not_a_new_view(self) -> None:
        import numpy as np

        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        for _ in range(5):
            view.observe(scene(1), [])
        black = np.zeros((H, W, 3), np.uint8)
        assert not any(view.observe(black, []) for _ in range(10))

    def test_reference_survives_a_restart(self) -> None:
        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        for _ in range(4):
            view.observe(scene(1), [])
        again = ViewMonitor()
        again.restore(view.snapshot())
        assert again.has_reference
        assert any(again.observe(scene(3), []) for _ in range(6))  # turned while off


class SceneFrames:
    """Textured frames for the engine, the scene switchable mid-run."""

    def __init__(self) -> None:
        self.seed, self.shift = 1, 0.0

    def frames(self, n: int, start: Any) -> list[Any]:
        from restaurant_ai.camera.types import Frame

        return [
            Frame(camera_id="cam01", sequence=i, timestamp=start + timedelta(seconds=i / 3),
                  captured_monotonic=float(i), image=scene(self.seed, self.shift))
            for i in range(n)
        ]  # fmt: skip


class MovedFurniture(Furniture):
    """The table is elsewhere in the picture after the camera was turned."""

    def __init__(self) -> None:
        super().__init__()
        self.moved = False

    def predict(self, frame: Image) -> DetectionResult:
        if not self.moved:
            return super().predict(frame)
        h, w = frame.shape[:2]
        table = Detection(60, "dining table", 0.8, BoundingBox(0.1 * w, 0.6 * h, 0.3 * w, 0.8 * h))
        return DetectionResult((table,), w, h, InferenceTiming(0, 1, 0), "fake")


def warning_of(engine: CameraEngine) -> str | None:
    return engine.view_warning


class TestCameraTurned:
    def test_automatic_layout_is_learned_again(self, tmp_path: Path) -> None:
        cam, objects = SceneFrames(), MovedFurniture()
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), objects, timer_scale=0.1,
                              db_path=tmp_path / "db.sqlite", auto_layout=auto_cfg(),
                              auto_state_path=tmp_path / "auto.json")  # fmt: skip
        for f in cam.frames(60, T0):
            engine.process(f)
        assert engine.layout is not None and [t.id for t in engine.layout.tables] == ["A1"]
        cam.seed, objects.moved = 7, True  # the camera is turned
        outs = [engine.process(f) for f in cam.frames(90, T0 + timedelta(seconds=20))]
        assert engine.view_changed_at is not None
        assert engine.layout is not None
        ids = [t.id for t in engine.layout.tables]
        # the old table is gone, the table of the new view is learned (the fake guest keeps
        # sitting at the old spot, which correctly becomes a seating area)
        assert "A1" not in ids and sum(i.startswith("A") for i in ids) == 1
        assert all(v.table_id != "A1" for v in outs[-1].tables)
        report = engine.finish()
        assert report.consistency and report.consistency["ok"]
        repo = Repository.open(tmp_path / "db.sqlite")
        a1 = [s for s in repo.sessions("cam01") if s["table_id"] == "A1"]
        assert a1 and all(s["status"] != "open" for s in a1)  # closed, not left hanging
        repo.close()

    def test_hand_drawn_layout_gets_a_warning(self) -> None:
        from restaurant_ai.table_mapping import load_layout
        from restaurant_ai.table_mapping.io import layout_path

        cam = SceneFrames()
        engine = CameraEngine("cam01", 3.0, load_layout(layout_path("cam01")), SeatedGuest(),
                              timer_scale=0.1)  # fmt: skip
        for f in cam.frames(30, T0):
            engine.process(f)
        assert engine.view_warning is None
        cam.seed = 7
        for f in cam.frames(40, T0 + timedelta(seconds=10)):
            engine.process(f)
        warning = warning_of(engine)  # re-read: mypy keeps the earlier None narrowing
        assert warning is not None and "hand-drawn" in warning
        assert engine.layout is not None and len(engine.layout.tables) == 5  # unchanged


class CountingFurniture(Furniture):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def predict(self, frame: Image) -> DetectionResult:
        self.calls += 1
        return super().predict(frame)


class TestLatency:
    def test_fast_checks_only_while_learning(self) -> None:
        d = LayoutDiscovery("c", cfg(burst_s=20.0), (W, H))
        assert d.learning(T0)  # just started
        feed(d, 6, [det("dining table", TABLE)])
        assert d.update(T0, set()) is not None
        assert d.learning(T0 + timedelta(seconds=10))  # within the burst window
        assert not d.learning(T0 + timedelta(seconds=30))  # settled: normal pace
        later = T0 + timedelta(seconds=40)
        new = det("dining table", (0.05, 0.05, 0.2, 0.2))
        for i in range(2):  # a new table seen twice: confirm it fast
            d.observe_objects(later + timedelta(seconds=i), [det("dining table", TABLE), new])
        assert d.learning(later + timedelta(seconds=2))
        d.reset()  # the camera was turned
        assert d.learning(later + timedelta(seconds=3))

    def test_engine_checks_every_frame_while_learning_then_every_2_s(self) -> None:
        objects = CountingFurniture()
        config = load_auto_layout_config()  # production pace: burst, then every 2 s
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), objects, auto_layout=config)
        first_seen = None
        for f in frames(30):  # first 10 s: learning
            engine.process(f)
            if first_seen is None and engine.layout is not None and engine.layout.tables:
                first_seen = (f.timestamp - T0).total_seconds()
        assert engine.layout is not None and objects.calls >= 28  # every frame
        assert first_seen is not None and first_seen <= 2.5  # the table within ~2 s
        early = objects.calls
        for f in frames(60, start=T0 + timedelta(seconds=30)):  # 20 s, settled
            engine.process(f)
        assert objects.calls - early <= 12  # about every 2 s


class TestPhoneFindings:
    """Rules added after the phone test of 2026-12-09 (capacity 20, ids changing,
    updates only every 30 s, one table covering the whole picture)."""

    def test_an_absent_table_leaves_unless_in_use(self) -> None:
        d = LayoutDiscovery("c", cfg(history=10), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        feed(d, 10, [], start=6)  # gone for 10 checks
        later = T0 + timedelta(seconds=40)
        assert d.build(later, {"A1"}) is not None  # in use: kept (guests hide it)
        assert d.build(later, set()) is None  # not in use and absent: gone

    def test_a_returning_table_gets_its_id_back(self) -> None:
        d = LayoutDiscovery("c", cfg(history=10), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        feed(d, 10, [], start=6)
        assert d.build(T0 + timedelta(seconds=40), set()) is None
        feed(d, 6, [det("dining table", TABLE)], start=20)
        layout = d.build(T0 + timedelta(seconds=60), set())
        assert layout is not None and [t.id for t in layout.tables] == ["A1"]

    def test_a_drifting_box_keeps_the_older_id(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        bigger = (0.38, 0.38, 0.66, 0.66)  # the same table, a looser box (IoU < 0.6)
        feed(d, 20, [det("dining table", bigger)], start=6)
        layout = d.build(T0 + timedelta(seconds=60), set())
        assert layout is not None and [t.id for t in layout.tables] == ["A1"]

    def test_stale_chairs_stop_counting(self) -> None:
        d = LayoutDiscovery("c", cfg(history=10), (W, H))
        chairs = [det("chair", (0.30 + 0.05 * i, 0.61, 0.34 + 0.05 * i, 0.70)) for i in range(5)]
        feed(d, 12, [det("dining table", TABLE), *chairs])
        assert d.build(T0 + timedelta(seconds=24), set()).tables[0].effective_capacity >= 4  # type: ignore[union-attr]
        fresh = LayoutDiscovery("c", cfg(history=10), (W, H))  # same scene, chairs gone later
        feed(fresh, 12, [det("dining table", TABLE), *chairs])
        feed(fresh, 10, [det("dining table", TABLE)], start=12)
        fresh._capacity = {}  # what the stale chairs alone would hold up
        layout = fresh.build(T0 + timedelta(seconds=44), set())
        assert layout is not None and layout.tables[0].effective_capacity == 2

    def test_no_table_covers_most_of_the_picture(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", (0.0, 0.0, 0.95, 0.95))])
        assert d.build(T0, set()) is None

    def test_changes_are_published_without_waiting(self) -> None:
        d = LayoutDiscovery("c", cfg(publish_interval_s=30.0), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        assert d.update(T0, set()) is not None
        feed(d, 6, [det("dining table", TABLE), det("dining table", (0.05, 0.05, 0.2, 0.2))], 6)
        assert d.update(T0 + timedelta(seconds=1), set()) is not None  # 1 s later, not 30


# ------------------------------------------------------------------ a hand-held camera


def capacity_of(layout: Any) -> int:
    assert layout is not None
    return int(layout.tables[0].effective_capacity)


def top_x(layout: Any) -> float:
    assert layout is not None and layout.tables[0].tabletop is not None
    return float(min(p[0] for p in layout.tables[0].tabletop.points))


class PannedFurniture(Furniture):
    """Furniture fixed in the room; the camera pans by ``shift`` (fraction of width)."""

    def __init__(self) -> None:
        super().__init__()
        self.shift = 0.0

    def predict(self, frame: Image) -> DetectionResult:
        h, w = frame.shape[:2]
        x1, x2 = (0.62 - self.shift) * w, (0.82 - self.shift) * w
        table = Detection(60, "dining table", 0.8, BoundingBox(x1, 0.36 * h, x2, 0.52 * h))
        return DetectionResult((table,), w, h, InferenceTiming(0, 1, 0), "fake")


class TestHandHeld:
    """Phone re-test 2026-12-09: capacity 2 -> 10 in 17 s from wobble duplicates, and
    every small move (5-51 %) erased the layout."""

    def test_chairs_count_only_once_seen_steadily(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        chairs = [det("chair", (0.30 + 0.05 * i, 0.61, 0.34 + 0.05 * i, 0.70)) for i in range(5)]
        for i in range(40):  # every 0.3 s, like the learning burst
            d.observe_objects(
                T0 + timedelta(seconds=0.3 * i), [det("dining table", TABLE), *chairs]
            )
        assert capacity_of(d.build(T0 + timedelta(seconds=9), set())) == 2  # seen 9 s: not yet
        assert capacity_of(d.build(T0 + timedelta(seconds=12), set())) >= 4

    def test_wobble_duplicates_never_add_places(self) -> None:
        """3 real chairs seen at two alternating spots (6 tracks): 3 places, not 6."""
        d = LayoutDiscovery("c", cfg(), (W, H))
        for i in range(60):  # every 0.5 s for 30 s
            dx = 0.03 * (i % 2)
            chairs = [det("chair", (0.40 + 0.08 * k + dx, 0.61, 0.44 + 0.08 * k + dx, 0.70))
                      for k in range(3)]  # fmt: skip
            d.observe_objects(
                T0 + timedelta(seconds=0.5 * i), [det("dining table", TABLE), *chairs]
            )
        assert sum(t.confirmed for t in d._seats) == 6  # the duplicates are there
        assert capacity_of(d.build(T0 + timedelta(seconds=30), set())) == 3

    def test_the_layout_follows_a_small_move(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        chairs = [det("chair", (0.30 + 0.05 * i, 0.61, 0.34 + 0.05 * i, 0.70)) for i in range(5)]
        feed(d, 14, [det("dining table", TABLE), *chairs])
        before = d.update(T0 + timedelta(seconds=28), set())
        assert before is not None and capacity_of(before) >= 4
        d.follow(lambda x, y: (x - 0.1, y), T0 + timedelta(seconds=29))
        after = d.update(T0 + timedelta(seconds=29), set())  # published at once
        assert after is not None
        assert [t.id for t in after.tables] == [t.id for t in before.tables]
        assert top_x(after) == pytest.approx(top_x(before) - 0.1, abs=0.011)
        assert capacity_of(after) == capacity_of(before)
        assert d.learning(T0 + timedelta(seconds=30))  # checks fast again for a while

    def test_what_leaves_the_picture_is_dropped(self) -> None:
        d = LayoutDiscovery("c", cfg(), (W, H))
        feed(d, 6, [det("dining table", TABLE)])
        assert d.update(T0 + timedelta(seconds=12), set()) is not None
        d.follow(lambda x, y: (x + 0.5, y), T0 + timedelta(seconds=13))
        assert d.build(T0 + timedelta(seconds=13), set()) is None

    def test_view_monitor_measures_the_move(self) -> None:
        from restaurant_ai.layout_discovery.view import ViewMonitor

        view = ViewMonitor()
        for _ in range(3):
            view.observe(scene(1), [])
        assert any(view.observe(scene(1, shift=0.1), []) for _ in range(4))
        change = view.change
        assert change is not None and change.verdict == "moved" and change.matrix is not None
        x, y = change.apply(0.5, 0.5)
        assert x == pytest.approx(0.4, abs=0.01) and y == pytest.approx(0.5, abs=0.01)

    def test_engine_keeps_the_table_through_a_small_pan(self, tmp_path: Path) -> None:
        cam, objects = SceneFrames(), PannedFurniture()
        engine = CameraEngine("cam01", 3.0, None, SeatedGuest(), objects, timer_scale=0.1,
                              db_path=tmp_path / "db.sqlite", auto_layout=auto_cfg(),
                              auto_state_path=tmp_path / "auto.json")  # fmt: skip
        for f in cam.frames(60, T0):
            engine.process(f)
        assert engine.layout is not None
        before = [t.id for t in engine.layout.tables if t.id.startswith("A")]
        x_before = min(p[0] for t in engine.layout.tables if t.id == before[0]
                       for p in t.tabletop.points)  # type: ignore[union-attr]  # fmt: skip
        cam.shift = objects.shift = 0.1  # the phone moves a little
        for f in cam.frames(30, T0 + timedelta(seconds=20)):
            engine.process(f)
        assert engine.view_changed_at is not None
        assert engine.layout is not None
        assert [t.id for t in engine.layout.tables if t.id.startswith("A")] == before
        x_after = min(p[0] for t in engine.layout.tables if t.id == before[0]
                      for p in t.tabletop.points)  # type: ignore[union-attr]  # fmt: skip
        assert x_after == pytest.approx(x_before - 0.1, abs=0.02)
        report = engine.finish()
        assert report.consistency and report.consistency["ok"]
