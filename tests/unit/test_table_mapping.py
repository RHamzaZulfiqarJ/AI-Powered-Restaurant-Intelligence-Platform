"""Table, seat and zone mapping (Module 2.1)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import cv2
import jsonschema
import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.analytics.capacity import CapacitySource, resolve_capacity
from restaurant_ai.annotation.layout_overlay import SEAT_COLORS, draw_layout
from restaurant_ai.core.paths import config_dir, project_root
from restaurant_ai.core.venue import CapacitySettings
from restaurant_ai.table_mapping import (
    CameraLayout,
    Polygon,
    SeatType,
    find_layout,
    load_layout,
    save_layout,
)
from restaurant_ai.table_mapping.editor import LayoutDraft
from restaurant_ai.table_mapping.io import layout_json_schema, layouts_dir


def rect(x1: float, y1: float, x2: float, y2: float) -> list[list[float]]:
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


def spec(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "camera_id": "cam9",
        "reference": {"width": 1920, "height": 1080, "source": "test"},
        "tables": [
            {
                "id": "T1",
                "polygon": rect(0.4, 0.4, 0.6, 0.6),
                "tabletop": rect(0.42, 0.42, 0.58, 0.58),
                "seats": [
                    {"id": "T1-S1", "type": "chair", "polygon": rect(0.3, 0.4, 0.4, 0.6)},
                    {"id": "T1-S2", "type": "booth", "polygon": rect(0.6, 0.4, 0.7, 0.6)},
                ],
            }
        ],
        "zones": [{"id": "Z1", "kind": "staff_only", "polygon": rect(0.0, 0.0, 0.2, 0.2)}],
    }
    base.update(changes)
    return base


# ----------------------------------------------------------------------- geometry


class TestPolygon:
    def test_valid_polygon(self) -> None:
        p = Polygon(rect(0.1, 0.1, 0.3, 0.5))
        assert p.area == pytest.approx(0.08)
        assert p.centroid == pytest.approx((0.2, 0.3))
        assert p.contains(0.2, 0.3) and p.contains(0.1, 0.1)  # boundary counts
        assert not p.contains(0.5, 0.5)
        assert p.distance(0.5, 0.3) == pytest.approx(0.2)

    @pytest.mark.parametrize(
        ("points", "message"),
        [
            ([[0.1, 0.1], [0.2, 0.2]], "at least 3"),
            ([[0.1, 0.1], [1.2, 0.1], [0.1, 0.5]], "normalised"),
            ([[0.1, 0.1], [0.5, 0.5], [0.5, 0.1], [0.1, 0.5]], "self-intersecting"),
            ([[0.1, 0.1], [0.101, 0.1], [0.1, 0.101]], "below the minimum"),
            ([[0.1, 0.1, 0.0], [0.2, 0.2, 0.0], [0.1, 0.3, 0.0]], "pairs"),
        ],
    )
    def test_invalid(self, points: list[list[float]], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            Polygon(points)

    def test_pixels_overlap_distance(self) -> None:
        a = Polygon(rect(0.0, 0.0, 0.5, 0.5))
        b = Polygon(rect(0.25, 0.0, 0.5, 0.25))
        assert a.to_pixels(200, 100).tolist() == [[0, 0], [100, 0], [100, 50], [0, 50]]
        assert a.overlap_fraction(b) == pytest.approx(1.0)  # b entirely inside a
        assert Polygon(rect(0.6, 0.0, 0.7, 0.1)).distance_to(a) == pytest.approx(0.1)
        assert a == Polygon(rect(0.0, 0.0, 0.5, 0.5)) and hash(a) == hash(Polygon(a.points))


# ------------------------------------------------------------------------- model


class TestLayoutModel:
    def test_valid_layout(self) -> None:
        layout = CameraLayout.model_validate(spec())
        assert layout.capacity == 2
        assert layout.seat_owner() == {"T1-S1": "T1", "T1-S2": "T1"}
        assert [z.id for z in layout.zones_at(0.1, 0.1)] == ["Z1"]
        assert layout.warnings() == []
        with pytest.raises(KeyError):
            layout.table("T9")

    def test_explicit_capacity(self) -> None:
        s = spec()
        s["tables"][0]["capacity"] = 4  # e.g. an extra chair is usually added
        assert CameraLayout.model_validate(s).capacity == 4

    @pytest.mark.parametrize("dup", ["T1", "T1-S1", "Z1"])
    def test_duplicate_ids_rejected(self, dup: str) -> None:
        s = spec()
        s["zones"].append({"id": dup, "kind": "walkway", "polygon": rect(0.8, 0.8, 0.9, 0.9)})
        with pytest.raises(ValidationError, match="duplicate ids"):
            CameraLayout.model_validate(s)

    def test_overlapping_seats_rejected(self) -> None:
        s = spec()
        s["tables"][0]["seats"][1]["polygon"] = rect(0.32, 0.4, 0.42, 0.6)  # 80 % overlap
        with pytest.raises(ValidationError, match="overlap"):
            CameraLayout.model_validate(s)

    def test_slightly_touching_seats_allowed(self) -> None:
        s = spec()
        s["tables"][0]["seats"][1]["polygon"] = rect(0.39, 0.4, 0.49, 0.6)  # 10 % overlap
        CameraLayout.model_validate(s)

    @pytest.mark.parametrize(
        "change",
        [
            {"camera_id": "bad id!"},
            {"unknown": 1},
            {"version": 2},
            {"tables": [{"id": "T1", "polygon": rect(0.4, 0.4, 0.6, 0.6), "seats": []}]},
            {"zones": [{"id": "Z1", "kind": "kitchen", "polygon": rect(0, 0, 0.2, 0.2)}]},
            {"zones": [{"id": "Z1", "kind": "ignore", "polygon": "not a polygon"}]},
        ],
    )
    def test_invalid_layouts(self, change: dict[str, Any]) -> None:
        with pytest.raises(ValidationError):
            CameraLayout.model_validate(spec(**change))

    def test_warnings(self) -> None:
        s = spec()
        s["tables"][0]["seats"][0]["polygon"] = rect(0.05, 0.4, 0.15, 0.6)  # far from table
        s["tables"][0]["tabletop"] = rect(0.7, 0.7, 0.9, 0.9)  # outside table
        s["tables"][0]["capacity"] = 1  # fewer than seats drawn
        s["zones"].append({"id": "Z2", "kind": "staff_only", "polygon": rect(0.6, 0.4, 0.7, 0.6)})
        warnings = CameraLayout.model_validate(s).warnings()
        assert any("far from its table" in w for w in warnings)
        assert any("tabletop" in w for w in warnings)
        assert any("capacity 1 < 2" in w for w in warnings)
        assert any("T1-S2 lies inside staff_only" in w for w in warnings)

    def test_content_hash(self) -> None:
        base = CameraLayout.model_validate(spec()).content_hash()
        noted = CameraLayout.model_validate(spec(notes="x", author="y")).content_hash()
        moved = spec()
        moved["zones"][0]["polygon"] = rect(0.0, 0.0, 0.25, 0.2)
        assert base == noted  # metadata does not change the layout identity
        assert base != CameraLayout.model_validate(moved).content_hash()


# ---------------------------------------------------------------------------- io


class TestLayoutFiles:
    def test_roundtrip_and_compact_points(self, tmp_path: Path) -> None:
        layout = CameraLayout.model_validate(spec())
        path = tmp_path / "cam9.json"
        save_layout(path, layout)
        assert load_layout(path) == layout
        assert "[0.4, 0.4]," in path.read_text(encoding="utf-8")

    def test_find_layout(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("restaurant_ai.table_mapping.io.layouts_dir", lambda: tmp_path)
        assert find_layout("cam9") is None
        save_layout(tmp_path / "cam9.json", CameraLayout.model_validate(spec()))
        assert find_layout("cam9") is not None
        save_layout(tmp_path / "other.json", CameraLayout.model_validate(spec()))
        with pytest.raises(ValueError, match="declares camera_id"):
            find_layout("other")

    def test_committed_schema_is_current(self) -> None:
        committed = json.loads((config_dir() / "schemas" / "layout.schema.json").read_text("utf-8"))
        assert committed == layout_json_schema(), "run scripts/export/export_schemas.py"

    @pytest.mark.parametrize("path", sorted(layouts_dir().glob("*.json")), ids=lambda p: p.name)
    def test_repository_layouts(self, path: Path) -> None:
        layout = load_layout(path)
        assert layout.camera_id == path.stem
        assert layout.warnings() == []
        jsonschema.validate(json.loads(path.read_text("utf-8")), layout_json_schema())


# ----------------------------------------------------------------------- capacity


class TestCapacityResolution:
    LAYOUT = CameraLayout.model_validate(spec())

    def test_precedence(self) -> None:
        s = CapacitySettings(max_people=40, per_camera={"cam9": 12})
        assert resolve_capacity("cam9", s, self.LAYOUT, override=5) == (5, CapacitySource.OVERRIDE)
        assert resolve_capacity("cam9", s, self.LAYOUT) == (12, CapacitySource.SETTINGS_CAMERA)
        assert resolve_capacity("cam1", s, self.LAYOUT) == (40, CapacitySource.SETTINGS_VENUE)
        empty = CapacitySettings()
        assert resolve_capacity("cam9", empty, self.LAYOUT) == (2, CapacitySource.LAYOUT)
        assert resolve_capacity("cam9", empty, None) == (None, CapacitySource.NONE)

    def test_invalid_override(self) -> None:
        with pytest.raises(ValueError, match="override"):
            resolve_capacity("cam9", CapacitySettings(), override=0)


# ------------------------------------------------------------------------ overlay


def test_overlay_draws_seats_in_type_colour() -> None:
    layout = CameraLayout.model_validate(spec())
    image = np.zeros((1080, 1920, 3), np.uint8)
    draw_layout(image, layout, show_labels=False)
    # inside seat T1-S1 (chair) the fill is tinted with the chair colour
    pixel = image[540, 700].astype(int)
    expected = (np.array(SEAT_COLORS[SeatType.CHAIR]) * 0.3).astype(int)
    assert np.abs(pixel - expected).max() <= 1
    assert not image[1000:, 1500:].any()  # nothing drawn far from the layout
    custom = np.zeros_like(image)
    draw_layout(custom, layout, seat_colors={"T1-S1": (0, 0, 255)}, show_labels=False)
    assert custom[540, 700, 2] > custom[540, 700, 0]
    # table state colour on the outline (top edge of the table at y = 0.4)
    state = np.zeros_like(image)
    draw_layout(state, layout, table_colors={"T1": (0, 255, 0)}, show_labels=False)
    edge = state[432, 900]
    assert edge[1] == 255 and edge[0] == 0 and edge[2] == 0
    labelled = np.zeros_like(image)
    draw_layout(labelled, layout, table_text={"T1": "T1 occupied 2"})
    assert labelled.any()


# ------------------------------------------------------------------------- editor


class TestEditor:
    def test_roundtrip_preserves_layout(self) -> None:
        layout = CameraLayout.model_validate(spec())
        rebuilt = LayoutDraft.from_layout(layout).build()
        assert rebuilt.content_hash() == layout.content_hash()

    def test_ids_and_delete(self) -> None:
        draft = LayoutDraft.from_layout(CameraLayout.model_validate(spec()))
        table = draft.add_table(rect(0.7, 0.7, 0.8, 0.8))  # type: ignore[arg-type]
        assert table.id == "T2"
        seat = draft.add_seat(table, SeatType.STOOL, rect(0.8, 0.7, 0.9, 0.8))  # type: ignore[arg-type]
        assert seat.id == "T2-S1"
        assert draft.build().capacity == 3
        draft.delete(seat)
        with pytest.raises(ValidationError):  # a table needs at least one seat
            draft.build()
        draft.delete(table)
        assert draft.build().capacity == 2


# --------------------------------------------------------- mapping tool (headless)


@pytest.fixture
def video(tmp_path: Path) -> Path:
    path = tmp_path / "view.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10.0, (640, 360))
    for _ in range(30):
        writer.write(np.full((360, 640, 3), 80, np.uint8))
    writer.release()
    return path


def _mapper(video: Path | None, out: Path, image: Path | None = None) -> Any:
    spec_ = importlib.util.spec_from_file_location(
        "map_layout", project_root() / "scripts" / "layout" / "map_layout.py"
    )
    assert spec_ is not None and spec_.loader is not None
    module = importlib.util.module_from_spec(spec_)
    sys.modules["map_layout"] = module
    spec_.loader.exec_module(module)
    args = argparse.Namespace(
        video=video, image=image, camera_id="cam9", layout=out, frame=5, author="t"
    )
    return module.Mapper(args)


def _click_polygon(tool: Any, *points: tuple[int, int]) -> None:
    for x, y in points:
        tool.on_mouse(cv2.EVENT_LBUTTONDOWN, x, y, 0, None)
    tool.on_key(13)


class TestMapLayoutHeadless:
    def test_draw_save_and_reload(self, video: Path, tmp_path: Path) -> None:
        out = tmp_path / "cam9.json"
        tool = _mapper(video, out)
        tool.on_key(ord("s"))  # seat without a table: refused
        assert tool.mode is None
        tool.on_key(ord("t"))
        _click_polygon(tool, (200, 100), (400, 100), (400, 250), (200, 250))
        tool.on_key(ord("s"))
        _click_polygon(tool, (120, 100), (195, 100), (195, 250), (120, 250))
        tool.on_key(ord("y"))  # chair -> booth
        tool.on_key(ord("s"))
        _click_polygon(tool, (405, 100), (480, 100), (480, 250), (405, 250))
        tool.on_key(ord("k"))  # staff_only -> walkway
        tool.on_key(ord("z"))
        _click_polygon(tool, (0, 300), (640, 300), (640, 360), (0, 360))
        tool.on_mouse(cv2.EVENT_RBUTTONDOWN, 300, 180, 0, None)  # select table
        for key in "3c":
            tool.on_key(ord(key))
        assert tool.render().shape[2] == 3
        assert tool.on_key(ord("q"))  # unsaved changes: the first Q only warns
        tool.on_key(ord("w"))
        assert not tool.dirty
        layout = load_layout(out)
        assert [s.type for s in layout.tables[0].seats] == [SeatType.CHAIR, SeatType.BOOTH]
        assert layout.tables[0].capacity == 3
        assert layout.zones[0].kind.value == "walkway"
        assert layout.reference.width == 640 and layout.reference.source.endswith("#frame=5")
        reopened = _mapper(video, out)
        assert reopened.draft.build().content_hash() == layout.content_hash()

    def test_draws_on_a_still_picture(self, tmp_path: Path) -> None:
        picture = tmp_path / "ipcam_reference.jpg"
        cv2.imwrite(str(picture), np.full((720, 1280, 3), 90, np.uint8))
        out = tmp_path / "ipcam.json"
        tool = _mapper(None, out, image=picture)
        assert tool.reader.frame_count == 1
        tool.on_key(ord("f"))  # stepping in time is harmless on a picture
        tool.on_key(ord("t"))
        _click_polygon(tool, (200, 100), (400, 100), (400, 250), (200, 250))
        tool.on_key(ord("s"))
        _click_polygon(tool, (120, 100), (195, 100), (195, 250), (120, 250))
        tool.on_key(ord("w"))
        layout = load_layout(out)
        assert (layout.reference.width, layout.reference.height) == (1280, 720)
        assert layout.reference.source.endswith("ipcam_reference.jpg#frame=0")
        assert len(layout.tables) == 1 and len(layout.tables[0].seats) == 1

    def test_invalid_polygon_and_undo(self, video: Path, tmp_path: Path) -> None:
        tool = _mapper(video, tmp_path / "x.json")
        tool.on_key(ord("t"))
        _click_polygon(tool, (10, 10), (20, 20))  # 2 points: refused, still drawing
        assert tool.mode == "table" and "Invalid" in tool.message
        tool.on_mouse(cv2.EVENT_LBUTTONDOWN, 10, 40, 0, None)
        tool.on_key(8)  # backspace removes the last point
        assert len(tool.points) == 2
        tool.on_key(27)  # cancel
        assert tool.mode is None and tool.draft.tables == []

    def test_save_refuses_invalid_layout(self, video: Path, tmp_path: Path) -> None:
        out = tmp_path / "x.json"
        tool = _mapper(video, out)
        tool.on_key(ord("t"))
        _click_polygon(tool, (200, 100), (400, 100), (400, 250))  # table without seats
        tool.on_key(ord("w"))
        assert not out.exists() and "NOT saved" in tool.message
        tool.on_key(ord("x"))  # delete selected table
        assert tool.draft.tables == []
        assert tool.on_key(ord("q"))  # unsaved deletion: first Q only warns
        assert not tool.on_key(ord("q"))
