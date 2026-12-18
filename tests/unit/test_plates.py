"""Plates on tables (Module 4.2): settings, plate check, engine, live picture, factory.

The models are faked on synthetic frames: a plate is a white square, food a grey dot in
its middle. The fake detector finds white squares in each crop (so the crop-to-frame
mapping is tested for real) and the fake classifier reads the dot.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.detection.types import BoundingBox, CocoKeypoint, Detection, Keypoints
from restaurant_ai.pipeline import factory
from restaurant_ai.pipeline.engine import CameraEngine, EngineConfigs
from restaurant_ai.pipeline.render import draw_plates
from restaurant_ai.plates import (
    PlateAnalyzer,
    PlatesConfig,
    PlateState,
    PlateView,
    load_plates_config,
)
from restaurant_ai.plates.analyzer import box_iou, contained, covered_share
from restaurant_ai.plates.models import PlateBox
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout
from tests.unit.service_fakes import SeatedGuest

W, H = 1280, 720
T0 = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)
PLATE = 30  # px


class FakePlates:
    """White squares are plates; a grey dot in the middle means food."""

    def __init__(self) -> None:
        self.detect_calls = 0
        self.crops: list[tuple[int, int]] = []

    def detect(self, crops: Sequence[Image]) -> list[list[PlateBox]]:
        self.detect_calls += 1
        out: list[list[PlateBox]] = []
        for crop in crops:
            self.crops.append((crop.shape[1], crop.shape[0]))
            mask = (crop.min(axis=2) >= 200).astype(np.uint8)
            n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
            out.append(
                [
                    (float(x), float(y), float(x + w), float(y + h), 0.9)
                    for x, y, w, h, area in stats[1:n]
                    if area >= 20
                ]
            )
        return out

    def classify(self, crops: Sequence[Image]) -> list[float]:
        out = []
        for crop in crops:
            h, w = crop.shape[:2]
            middle = crop[h // 2 - 2 : h // 2 + 3, w // 2 - 2 : w // 2 + 3]
            out.append(0.1 if 100 <= float(middle.mean()) <= 160 else 0.95)
        return out


def cam01() -> CameraLayout:
    return load_layout(layout_path("cam01"))


def centre(layout: CameraLayout, table_id: str) -> tuple[int, int]:
    table = layout.table(table_id)
    surface = table.tabletop if table.tabletop is not None else table.polygon
    cx, cy = surface.centroid
    return int(cx * W), int(cy * H)


def draw(
    image: Image, at: tuple[int, int], food: bool, size: int = PLATE
) -> tuple[int, int, int, int]:
    x0, y0 = at[0] - size // 2, at[1] - size // 2
    cv2.rectangle(image, (x0, y0), (x0 + size - 1, y0 + size - 1), (255, 255, 255), -1)
    if food:
        cv2.circle(image, at, 4, (128, 128, 128), -1)
    return x0, y0, x0 + size, y0 + size


def blank() -> Image:
    return np.zeros((H, W, 3), np.uint8)


def config(**kw: object) -> PlatesConfig:
    return PlatesConfig.model_validate({"tables_per_check": 5} | kw)


def run(analyzer: PlateAnalyzer, images: Sequence[Image], people: Sequence[Detection] = ()) -> None:
    for i, image in enumerate(images):
        analyzer.check(T0 + timedelta(seconds=2 * i), image, people)


def plates_of(analyzer: PlateAnalyzer, table_id: str) -> tuple[PlateView, ...]:
    return analyzer.tables()[table_id].plates


class TestConfig:
    def test_repository_settings_load(self) -> None:
        cfg = load_plates_config()
        assert cfg.enabled
        assert cfg.empty_threshold >= 0.8 and cfg.confirm_checks >= 2

    def test_missing_file_turns_the_check_off(self, tmp_path: Path) -> None:
        assert not load_plates_config(tmp_path / "plates.json").enabled

    @pytest.mark.parametrize(
        "bad",
        [
            {"min_plate_size": 0.5, "max_plate_size": 0.4},
            {"detector_weights": "../x.pt"},
            {"classifier_weights": "x.txt"},
            {"empty_threshold": 0.5},
            {"unknown": 1},
        ],
    )
    def test_rejects(self, bad: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            PlatesConfig.model_validate(bad)

    def test_scaled_changes_time_only(self) -> None:
        cfg = PlatesConfig().scaled(0.1)
        assert cfg.interval_seconds == pytest.approx(0.2)
        assert cfg.confirm_checks == PlatesConfig().confirm_checks


class TestGeometry:
    def test_iou(self) -> None:
        assert box_iou((0, 0, 1, 1), (0, 0, 1, 1)) == pytest.approx(1.0)
        assert box_iou((0, 0, 1, 1), (2, 2, 3, 3)) == 0.0
        assert box_iou((0, 0, 2, 1), (1, 0, 3, 1)) == pytest.approx(1 / 3)

    def test_contained(self) -> None:
        assert contained((0, 0, 4, 4), (1, 1, 2, 2)) == pytest.approx(1.0)
        assert contained((0, 0, 1, 1), (0.5, 0, 1.5, 1)) == pytest.approx(0.5)
        assert contained((0, 0, 1, 1), (2, 2, 3, 3)) == 0.0

    def test_covered_share(self) -> None:
        assert covered_share((0, 0, 1, 1), []) == 0.0
        assert covered_share((0, 0, 1, 1), [(-1, -1, 2, 2)]) == pytest.approx(1.0)
        assert covered_share((0, 0, 1, 1), [(0.5, -1, 2, 2)]) == pytest.approx(0.5, abs=0.07)


class TestPlateCheck:
    def test_plate_found_mapped_back_and_given_a_seat(self) -> None:
        layout = cam01()
        image = blank()
        x0, y0, x1, y1 = draw(image, centre(layout, "T1"), food=True)
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [image])
        (plate,) = plates_of(analyzer, "T1")
        for got, want in zip(plate.box, (x0 / W, y0 / H, x1 / W, y1 / H), strict=True):
            assert got == pytest.approx(want, abs=1.5 / W)
        assert plate.seat_id in {s.id for s in layout.table("T1").seats}
        assert plate.visible and plate.table_id == "T1"
        assert all(not plates_of(analyzer, t) for t in ("T2", "T3", "T4"))

    def test_state_needs_agreeing_checks(self) -> None:
        image = blank()
        draw(image, centre(cam01(), "T2"), food=True)
        analyzer = PlateAnalyzer(cam01(), config(confirm_checks=3), (W, H), FakePlates())
        run(analyzer, [image, image])
        assert plates_of(analyzer, "T2")[0].state is PlateState.UNKNOWN
        run(analyzer, [image])
        assert plates_of(analyzer, "T2")[0].state is PlateState.HAS_FOOD

    def test_one_doubtful_reading_never_flips_a_plate(self) -> None:
        layout = cam01()
        food, empty = blank(), blank()
        draw(food, centre(layout, "T3"), food=True)
        draw(empty, centre(layout, "T3"), food=False)
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [food, food, food, empty, food, empty, empty])
        (plate,) = plates_of(analyzer, "T3")
        assert plate.state is PlateState.HAS_FOOD  # never 3 empty readings in a row
        assert plate.p_empty > 0.8  # but the last reading is kept
        run(analyzer, [empty, empty, empty])
        assert plates_of(analyzer, "T3")[0].state is PlateState.EMPTY
        assert plates_of(analyzer, "T3")[0].plate_id == plate.plate_id  # the same plate

    def test_covered_plate_is_hidden_not_gone(self) -> None:
        layout = cam01()
        at = centre(layout, "T1")
        seen = blank()
        x0, y0, x1, y1 = draw(seen, at, food=True)
        person = Detection(0, "person", 0.9, BoundingBox(x0 - 20, y0 - 40, x1 + 20, y1 + 40))
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [seen, seen, seen])
        for i in range(10):  # covered: not found, but kept with its state
            analyzer.check(T0 + timedelta(seconds=20 + 2 * i), blank(), [person])
        (plate,) = plates_of(analyzer, "T1")
        assert not plate.visible and plate.state is PlateState.HAS_FOOD
        run(analyzer, [blank()] * 2)  # in plain view and not there
        assert len(plates_of(analyzer, "T1")) == 1
        run(analyzer, [blank()])
        assert plates_of(analyzer, "T1") == ()

    def test_readings_with_a_hand_over_the_plate_do_not_count(self) -> None:
        """A hand reads as food (or hides the food): its readings never change a plate."""
        layout = cam01()
        at = centre(layout, "T2")
        food, empty = blank(), blank()
        draw(food, at, food=True)
        draw(empty, at, food=False)
        xy = np.zeros((17, 2), np.float32)
        conf = np.zeros(17, np.float32)
        xy[CocoKeypoint.RIGHT_WRIST] = at
        conf[CocoKeypoint.RIGHT_WRIST] = 0.9
        arm = BoundingBox(at[0] - 5, at[1] - 300, at[0] + 200, at[1] + 5)
        hand = Detection(0, "person", 0.9, arm, Keypoints(xy, conf))
        analyzer = PlateAnalyzer(layout, config(hidden_coverage=1.0), (W, H), FakePlates())
        run(analyzer, [food] * 3)
        for i in range(4):
            analyzer.check(T0 + timedelta(seconds=10 + 2 * i), empty, [hand])
        (plate,) = plates_of(analyzer, "T2")
        assert plate.state is PlateState.HAS_FOOD and plate.visible
        run(analyzer, [empty] * 3)  # the hand gone: now the readings count
        assert plates_of(analyzer, "T2")[0].state is PlateState.EMPTY
        only_hands = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        for i in range(6):  # never seen without a hand: decided after 6 agreeing readings
            assert plates_of(only_hands, "T2") == () or (
                plates_of(only_hands, "T2")[0].state is PlateState.UNKNOWN
            )
            only_hands.check(T0 + timedelta(seconds=2 * i), food, [hand])
        assert plates_of(only_hands, "T2")[0].state is PlateState.HAS_FOOD
        weak = Detection(0, "person", 0.9, hand.box, Keypoints(xy, conf * 0.1))
        fresh = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        for i in range(3):  # a wrist below hand_conf does not stop readings
            fresh.check(T0 + timedelta(seconds=2 * i), food, [weak])
        assert plates_of(fresh, "T2")[0].state is PlateState.HAS_FOOD

    def test_covered_for_long_is_gone(self) -> None:
        """Seated guests overlap plates in slanted views: a cleared table keeps no ghosts."""
        layout = cam01()
        seen = blank()
        x0, y0, x1, y1 = draw(seen, centre(layout, "T1"), food=True)
        person = Detection(0, "person", 0.9, BoundingBox(x0 - 20, y0 - 40, x1 + 20, y1 + 40))
        analyzer = PlateAnalyzer(layout, config(drop_after_hidden=5), (W, H), FakePlates())
        run(analyzer, [seen])
        for i in range(4):
            analyzer.check(T0 + timedelta(seconds=10 + 2 * i), blank(), [person])
        assert len(plates_of(analyzer, "T1")) == 1
        analyzer.check(T0 + timedelta(seconds=30), blank(), [person])
        assert plates_of(analyzer, "T1") == ()

    def test_a_plate_whose_box_grows_stays_the_same_plate(self) -> None:
        layout = cam01()
        at = centre(layout, "T3")
        small, large = blank(), blank()
        draw(small, at, food=True, size=16)
        draw(large, at, food=True, size=44)  # IoU 0.13, but the small box lies inside
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [small, large, small])
        (plate,) = plates_of(analyzer, "T3")
        assert plate.state is PlateState.HAS_FOOD and plate.visible

    def test_a_plate_belongs_to_one_table_only(self) -> None:
        """Overlapping outlines (automatic layouts can overlap): a plate on T4's tabletop
        that also lies inside T3's enlarged outline is T4's alone, counted once."""
        data = json.loads(cam01().model_dump_json())
        for t in data["tables"]:
            if t["id"] == "T3":
                t["polygon"] = [[0.56, 0.53], [0.70, 0.53], [0.70, 0.80], [0.56, 0.80]]
        layout = CameraLayout.model_validate(data)
        t4 = layout.table("T4").tabletop
        assert t4 is not None
        pts = t4.to_pixels(W, H)
        (x0, y0), x1 = pts.min(axis=0), pts.max(axis=0)[0]
        at = (int(x0 + 0.1 * (x1 - x0)) + PLATE // 2, int(y0) + PLATE // 2 + 4)
        assert layout.table("T3").polygon.contains(at[0] / W, at[1] / H)  # both claim it
        image = blank()
        draw(image, at, food=True)
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [image])
        assert [p.table_id for p in analyzer.views()] == ["T4"]

    def test_off_table_and_implausible_sizes_ignored(self) -> None:
        layout = cam01()
        image = blank()
        draw(image, (60, 60), food=True)  # far from every table
        draw(image, centre(layout, "T1"), food=True, size=5)  # crumb-sized
        draw(image, centre(layout, "T4"), food=True, size=400)  # bigger than the table
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [image])
        assert analyzer.views() == ()

    def test_tables_take_turns(self) -> None:
        layout = cam01()
        models = FakePlates()
        analyzer = PlateAnalyzer(layout, config(tables_per_check=2), (W, H), models)
        order = [t.id for t in layout.tables]
        seen: list[str] = []
        for i in range(3):
            due = analyzer.due_tables()
            assert len(due) == 2
            seen += due
            analyzer.check(T0 + timedelta(seconds=i), blank(), [])
        assert seen[: len(order)] == order  # every table looked at in turn
        assert len(models.crops) == 6

    def test_two_plates_two_seats(self) -> None:
        layout = cam01()
        table = layout.table("T4")
        surface = table.tabletop
        assert surface is not None
        pts = surface.to_pixels(W, H)
        (x0, y0), (x1, y1) = pts.min(axis=0), pts.max(axis=0)
        image = blank()
        draw(image, (int(x0 + 0.3 * (x1 - x0)), int(y0 + 0.15 * (y1 - y0))), food=True)
        draw(image, (int(x0 + 0.3 * (x1 - x0)), int(y0 + 0.85 * (y1 - y0))), food=False)
        analyzer = PlateAnalyzer(layout, config(), (W, H), FakePlates())
        run(analyzer, [image] * 3)
        plates = plates_of(analyzer, "T4")
        assert {p.state for p in plates} == {PlateState.HAS_FOOD, PlateState.EMPTY}
        assert len({p.seat_id for p in plates}) == 2
        summary = analyzer.tables()["T4"]
        assert (summary.with_food, summary.empty, summary.not_visible) == (1, 1, 0)


def plate_frames(n: int, layout: CameraLayout, step: float = 1 / 3) -> Iterator[Frame]:
    image = blank()
    draw(image, centre(layout, "T1"), food=True)
    for i in range(n):
        yield Frame("cam01", i, T0 + timedelta(seconds=i * step), float(i), image.copy())


class TestEngine:
    def configs(self, **kw: object) -> EngineConfigs:
        return dataclasses.replace(EngineConfigs.load(), plates=config(**kw))

    def test_plates_checked_every_interval(self) -> None:
        layout, models = cam01(), FakePlates()
        engine = CameraEngine(
            "cam01", 3.0, layout, SeatedGuest(), configs=self.configs(interval_seconds=2.0),
            plate_models=models,
        )  # fmt: skip
        outs = [engine.process(f) for f in plate_frames(30, layout)]  # 10 s
        assert models.detect_calls == 5  # at 0, 2, 4, 6, 8 s
        assert sum(o.plates_ms is not None for o in outs) == 5
        (plate,) = outs[-1].plates
        assert plate.table_id == "T1" and plate.state is PlateState.HAS_FOOD
        assert outs[-1].stages.get("plates") is None  # not a check frame
        engine.finish()

    def test_without_plate_models_nothing_changes(self) -> None:
        layout = cam01()
        engine = CameraEngine("cam01", 3.0, layout, SeatedGuest(), configs=self.configs())
        out = [engine.process(f) for f in plate_frames(10, layout)][-1]
        assert out.plates == () and out.plates_ms is None
        engine.finish()

    def test_disabled_in_settings(self) -> None:
        layout, models = cam01(), FakePlates()
        engine = CameraEngine(
            "cam01", 3.0, layout, SeatedGuest(), configs=self.configs(enabled=False),
            plate_models=models,
        )  # fmt: skip
        for f in plate_frames(10, layout):
            engine.process(f)
        assert models.detect_calls == 0
        engine.finish()

    def test_new_layout_starts_afresh(self) -> None:
        layout, models = cam01(), FakePlates()
        engine = CameraEngine(
            "cam01", 3.0, layout, SeatedGuest(), configs=self.configs(interval_seconds=1.0),
            plate_models=models,
        )  # fmt: skip
        fs = list(plate_frames(30, layout))
        for f in fs[:12]:
            engine.process(f)
        assert engine.plate_views()
        override = layout.model_copy(update={"tables": layout.tables[1:2]})  # T2 only
        engine.set_layout_override(override, fs[12].timestamp)
        assert engine.plate_views() == ()  # T1's plate belonged to the old layout
        for f in fs[12:]:
            engine.process(f)
        assert engine.plate_views() == ()  # no plate on T2
        engine.finish()


class TestLivePicture:
    def test_plates_drawn(self) -> None:
        image = blank()
        plate = PlateView(
            1, "T1", "T1-B1", (0.5, 0.5, 0.6, 0.6), PlateState.EMPTY, 0.9, True, T0
        )  # fmt: skip
        hidden = dataclasses.replace(plate, plate_id=2, box=(0.1, 0.1, 0.2, 0.2), visible=False)
        draw_plates(image, (plate, hidden))
        assert image[int(0.5 * H) :, int(0.5 * W) :].any()
        assert image[: int(0.3 * H), : int(0.3 * W)].any()

    def test_view_as_dict(self) -> None:
        plate = PlateView(3, "T2", None, (0.1, 0.2, 0.3, 0.4), PlateState.HAS_FOOD, 0.12345,
                          False, T0)  # fmt: skip
        d = plate.as_dict()
        assert d["state"] == "has_food" and d["p_empty"] == 0.123 and d["visible"] is False


class TestFactory:
    def test_missing_weights_turn_the_check_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        missing = PlatesConfig(detector_weights="missing_plate_model.pt")
        monkeypatch.setattr(factory, "load_plates_config", lambda: missing)
        assert factory._plate_models("cam01") is None

    def test_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(factory, "load_plates_config", lambda: PlatesConfig(enabled=False))
        assert factory._plate_models("cam01") is None
