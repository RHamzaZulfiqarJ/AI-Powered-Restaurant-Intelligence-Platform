"""Staff and non-customer filtering, anchors and the per-frame pipeline (Module 2.5)."""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.detection.types import NUM_KEYPOINTS, BoundingBox, Detection, Keypoints
from restaurant_ai.detection.types import CocoKeypoint as K
from restaurant_ai.evaluation.ground_truth import RoleLabel, RoleLabels, load_role_labels
from restaurant_ai.evaluation.labelling import FrameReader, RoleStore
from restaurant_ai.occupancy.anchor import AnchorSource, anchor_point
from restaurant_ai.occupancy.pipeline import PersonPipeline
from restaurant_ai.occupancy.staff_filter import (
    Exclusion,
    StaffFilter,
    StaffFilterConfig,
    load_staff_filter_config,
)
from restaurant_ai.posture import Posture, PostureConfig
from restaurant_ai.table_mapping import CameraLayout
from restaurant_ai.tracking import Track, TrackingConfig

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
SIZE = (1000, 1000)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def rect(x1: float, y1: float, x2: float, y2: float) -> list[list[float]]:
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def table(tid: str, x: float) -> dict[str, Any]:
    return {
        "id": tid,
        "polygon": rect(x, 0.5, x + 0.1, 0.6),
        "seats": [{"id": f"{tid}-S1", "polygon": rect(x, 0.6, x + 0.1, 0.7)}],
    }


LAYOUT = CameraLayout.model_validate(
    {
        "camera_id": "test",
        "reference": {"width": 1000, "height": 1000, "source": "synthetic"},
        "tables": [table("T1", 0.1), table("T2", 0.3), table("T3", 0.5)],
        "zones": [
            {"id": "Z-BAR", "kind": "staff_only", "polygon": rect(0.8, 0.0, 1.0, 0.3)},
            {"id": "Z-AISLE", "kind": "walkway", "polygon": rect(0.7, 0.4, 0.8, 1.0)},
            {"id": "Z-WIN", "kind": "ignore", "polygon": rect(0.0, 0.0, 0.3, 0.1)},
        ],
    }
)


def person(x: float, y: float, *, hips: bool = True) -> Detection:
    """Person whose hips (or box anchor) are at normalised (x, y)."""
    px, py = x * SIZE[0], y * SIZE[1]
    xy = np.zeros((NUM_KEYPOINTS, 2), np.float32)
    conf = np.zeros(NUM_KEYPOINTS, np.float32)
    if hips:
        for k in (K.LEFT_HIP, K.RIGHT_HIP):
            xy[k] = (px, py)
            conf[k] = 0.9
    height = 200.0
    box = BoundingBox(px - 40, py - 0.6 * height, px + 40, py + 0.4 * height)
    return Detection(0, "person", 0.9, box, Keypoints(xy, conf))


def track(tid: int, det: Detection, ts: datetime, *, still: bool = True) -> Track:
    return Track(tid, det, ts, T0, None, 0.0, T0 if still else None, place_since=T0)


class TestAnchor:
    def test_hips_then_box(self) -> None:
        a = anchor_point(person(0.2, 0.65))
        assert a.source is AnchorSource.HIPS and a.normalised(*SIZE) == pytest.approx((0.2, 0.65))
        b = anchor_point(person(0.2, 0.65, hips=False))
        assert b.source is AnchorSource.BOX
        assert b.normalised(*SIZE) == pytest.approx((0.2, 0.65))  # 0.6 down the box
        with pytest.raises(ValueError):
            b.normalised(0, 10)


class TestStaffFilter:
    def filt(self, **cfg: Any) -> StaffFilter:
        return StaffFilter(StaffFilterConfig(**cfg), LAYOUT, SIZE)

    def test_seated_customer_is_eligible(self) -> None:
        (d,) = self.filt().update(at(0), (track(1, person(0.15, 0.65), at(0)),), {})
        assert d.eligible and d.exclusions == () and d.table_id == "T1" and d.zones == ()

    def test_moving_standing_walkway_ignore(self) -> None:
        f = self.filt()
        moving = track(1, person(0.15, 0.65), at(0), still=False)
        aisle = track(2, person(0.75, 0.8), at(0))
        window = track(3, person(0.1, 0.05), at(0))
        seated = track(4, person(0.35, 0.65), at(0))
        out = f.update(at(0), (moving, aisle, window, seated), {4: Posture.STANDING})
        assert [d.exclusions for d in out] == [
            (Exclusion.MOVING,),
            (Exclusion.WALKWAY,),
            (Exclusion.IGNORE_ZONE,),
            (Exclusion.STANDING,),
        ]

    def test_staff_zone_becomes_sticky_staff(self) -> None:
        f = self.filt(staff_zone_seconds=1.0)
        behind_bar = person(0.9, 0.2)
        d0 = f.update(at(0), (track(7, behind_bar, at(0)),), {})[0]
        assert d0.exclusions == (Exclusion.STAFF_ZONE,) and d0.staff_reason is None
        for k in range(1, 5):  # 1.33 s behind the bar at 3 FPS
            f.update(at(k / 3), (track(7, behind_bar, at(k / 3)),), {})
        assert f.is_staff(7)
        at_table = f.update(at(3), (track(7, person(0.15, 0.65), at(3)),), {})[0]
        assert not at_table.eligible and at_table.exclusions == (Exclusion.STAFF,)
        assert at_table.staff_reason == "staff-only zone"

    def test_gaps_do_not_count_as_time_in_zone(self) -> None:
        f = self.filt(staff_zone_seconds=1.0, max_gap_seconds=0.5)
        behind_bar = person(0.9, 0.2)
        f.update(at(0), (track(7, behind_bar, at(0)),), {})
        f.update(at(5), (track(7, behind_bar, at(5)),), {})  # 5 s gap counts as 0.5 s
        assert not f.is_staff(7)

    def test_table_hopping(self) -> None:
        f = self.filt(hop_tables=3)
        for k, x in enumerate((0.15, 0.35, 0.55)):
            f.update(at(k), (track(9, person(x, 0.55), at(k)),), {})
        assert f.is_staff(9)
        off = self.filt()
        for k, x in enumerate((0.15, 0.35, 0.55)):
            off.update(at(k), (track(9, person(x, 0.55), at(k)),), {})
        assert not off.is_staff(9)

    def test_no_layout_and_forget(self) -> None:
        f = StaffFilter(StaffFilterConfig(), None, SIZE)
        (d,) = f.update(at(0), (track(1, person(0.9, 0.2), at(0)),), {})
        assert d.eligible and d.table_id is None and d.zones == ()
        f.forget(set())
        assert not f.is_staff(1)

    def test_config(self) -> None:
        cfg = load_staff_filter_config()
        assert cfg.hop_tables is None or cfg.hop_tables >= 2
        with pytest.raises(ValidationError):
            StaffFilterConfig(hop_tables=1)
        with pytest.raises(ValidationError):
            StaffFilterConfig.model_validate({"unknown": 1})


def test_pipeline_tracks_posture_and_candidacy() -> None:
    pipeline = PersonPipeline(
        fps=3,
        image_size=SIZE,
        layout=LAYOUT,
        tracking=TrackingConfig(),
        posture=PostureConfig(),
        staff=StaffFilterConfig(),
    )
    guest, bartender = person(0.15, 0.65), person(0.9, 0.2)
    states = []
    for k in range(10):  # 3.3 s, both still
        states = pipeline.update(at(k / 3), [guest, replace(bartender)]).people
    g, b = states
    assert g.track is not None and g.candidate is not None and g.candidate.eligible
    assert g.posture is not None and g.posture_value is Posture.UNKNOWN  # no legs drawn
    assert b.candidate is not None and b.candidate.exclusions == (Exclusion.STAFF,)
    first = PersonPipeline(
        fps=3, image_size=SIZE, layout=None, tracking=TrackingConfig(),
        posture=PostureConfig(), staff=StaffFilterConfig(),
    ).update(at(0), [guest]).people  # fmt: skip
    assert first[0].track is not None  # the very first frame starts tracks immediately
    assert [s.detection for s in states] == [guest, states[1].detection]


# ------------------------------------------------------------------ role labels


def test_role_store_roundtrip_and_validation(tmp_path: Path) -> None:
    path = tmp_path / "roles.json"
    store = RoleStore(path, "clipA", "tester")
    store.put(3, (1.0, 2.0, 30.0, 90.0), "staff")
    store.put(3, (1.0, 2.0, 30.0, 90.0), "customer")  # relabel
    RoleStore(path, "clipB", "tester").put(0, (0.0, 0.0, 5.0, 5.0), "other")
    labels = load_role_labels(path)
    assert len(labels.crops) == 2 and labels.for_clip("clipA")[0].role == "customer"
    label = RoleLabel(clip="c", frame_index=0, box=(0, 0, 1, 1), role="staff", labeler="x")
    with pytest.raises(ValidationError):
        RoleLabels(crops=(label, label))
    with pytest.raises(ValidationError):
        RoleLabel(clip="c", frame_index=0, box=(0, 0, 1, 1), role="chef", labeler="x")  # type: ignore[arg-type]


def load_script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_role_labelling_tool_headless(tmp_path: Path) -> None:
    lp = load_script("label_posture")
    video = tmp_path / "clip.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter.fourcc(*"MJPG"), 10, (320, 240))
    for i in range(5):
        writer.write(np.full((240, 320, 3), i * 10, np.uint8))
    writer.release()
    items = [lp.Item(0, (10.0, 10.0, 60.0, 200.0)), lp.Item(0, (100.0, 20.0, 160.0, 220.0))]
    store = RoleStore(tmp_path / "r.json", "clip", "tester")
    tool = lp.RoleLabeller(FrameReader(video), items, store)
    try:
        tool.on_key(ord("s"))  # posture key: ignored in role mode
        assert store.get(0, items[0].box) is None
        tool.on_key(ord("w"))
        tool.on_key(ord("c"))
        assert tool.render().ndim == 3 and tool.describe(items[0]) == "staff"
    finally:
        tool.reader.close()
    first, second = (store.get(i.frame_index, i.box) for i in items)
    assert first is not None and first.role == "staff"
    assert second is not None and second.role == "customer"
