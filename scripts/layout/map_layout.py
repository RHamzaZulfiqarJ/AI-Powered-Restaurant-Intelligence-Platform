"""Module 2.1 — click-to-draw table / seat / zone mapping for one camera.

Usage:
    python scripts/layout/map_layout.py --video V --camera-id cam01 [--frame 168]
    python scripts/layout/map_layout.py --image I --camera-id ipcam    # a still picture, e.g.
                                       # from scripts/layout/capture_reference.py
    python scripts/layout/map_layout.py --video V --camera-id cam01
        --layout config/layouts/cam01.json

Keys:   T = draw table    S = draw seat for the selected table    O = draw tabletop
        Z = draw zone     Y = cycle seat type    K = cycle zone kind
        left-click = add point    Enter = finish polygon    Backspace = undo point
        Esc = cancel polygon      right-click = select item    Tab = next table
        X = delete selected       digits + C = capacity of selected table
        F / B = frame +1 s / -1 s W = save (validated)    L = labels on/off
        Q = quit (twice if there are unsaved changes)
Coordinates are stored normalised to [0, 1]; the layout works at any resolution.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
from pydantic import ValidationError

from restaurant_ai.annotation.layout_overlay import SEAT_COLORS, ZONE_COLORS, draw_layout
from restaurant_ai.camera.types import Image
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.table_mapping.editor import LayoutDraft, SeatDraft, TableDraft, ZoneDraft
from restaurant_ai.table_mapping.geometry import NormPoint, Polygon
from restaurant_ai.table_mapping.io import layout_path, load_layout, save_layout
from restaurant_ai.table_mapping.model import ReferenceFrame, SeatType, ZoneKind

WINDOW = "map_layout"
MAX_DISPLAY = (1600, 900)
SEAT_TYPES = list(SeatType)
ZONE_KINDS = list(ZoneKind)
HIGHLIGHT = (0, 255, 255)

Item = TableDraft | SeatDraft | ZoneDraft


class ImageReader:
    """A still picture as a one-frame "video" (``--image``)."""

    fps = 1.0
    frame_count = 1

    def __init__(self, path: Path) -> None:
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise FileNotFoundError(f"Cannot read image {path}")
        self.image: Image = np.ascontiguousarray(image, dtype=np.uint8)

    def read(self, index: int) -> Image:
        return self.image

    def close(self) -> None:
        pass


class Mapper:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        image_path: Path | None = getattr(args, "image", None)
        self.source: Path = image_path or args.video
        self.reader: FrameReader | ImageReader = (
            ImageReader(image_path) if image_path else FrameReader(args.video)
        )
        self.frame_index = min(args.frame, self.reader.frame_count - 1)
        self.out: Path = args.layout or layout_path(args.camera_id)
        image = self.reader.read(self.frame_index)
        if self.out.is_file():
            self.draft = LayoutDraft.from_layout(load_layout(self.out))
        else:
            self.draft = LayoutDraft(
                camera_id=args.camera_id,
                reference=self.reference(image),
                author=args.author,
            )
        self.mode: str | None = None  # "table" | "seat" | "tabletop" | "zone" while drawing
        self.points: list[NormPoint] = []
        self.seat_type = SeatType.CHAIR
        self.zone_kind = ZoneKind.STAFF_ONLY
        self.selected: Item | None = self.draft.tables[0] if self.draft.tables else None
        self.digits = ""
        self.message = f"Editing {self.out}"
        self.dirty = False
        self.quit_armed = False
        self.labels = True
        self.scale = 1.0

    def reference(self, image: Image) -> ReferenceFrame:
        return ReferenceFrame(
            width=image.shape[1],
            height=image.shape[0],
            source=f"{self.source.as_posix()}#frame={self.frame_index}",
        )

    # ------------------------------------------------------------------ helpers

    @property
    def selected_table(self) -> TableDraft | None:
        if isinstance(self.selected, TableDraft):
            return self.selected
        if isinstance(self.selected, SeatDraft):
            for t in self.draft.tables:
                if self.selected in t.seats:
                    return t
        return None

    def items(self) -> list[Item]:
        out: list[Item] = [*self.draft.zones]
        for t in self.draft.tables:
            out.append(t)
            out.extend(t.seats)
        return out

    def item_at(self, x: float, y: float) -> Item | None:
        """Smallest item whose polygon contains the normalised point."""
        hits = []
        for item in self.items():
            try:
                poly = Polygon(item.points)
            except ValueError:
                continue
            if poly.contains(x, y):
                hits.append((poly.area, item))
        return min(hits, key=lambda h: h[0])[1] if hits else None

    def start(self, mode: str) -> None:
        if mode in ("seat", "tabletop") and self.selected_table is None:
            self.message = "Select a table first (right-click or Tab)"
            return
        self.mode, self.points = mode, []
        detail = {"seat": self.seat_type.value, "zone": self.zone_kind.value}.get(mode, "")
        self.message = f"Drawing {mode} {detail}: click points, Enter to finish"

    def finish(self) -> None:
        if self.mode is None:
            return
        try:
            Polygon(self.points)
        except ValueError as exc:
            self.message = f"Invalid polygon: {exc}"
            return
        table = self.selected_table
        if self.mode == "table":
            self.selected = self.draft.add_table(self.points)
        elif self.mode == "seat" and table is not None:
            self.selected = self.draft.add_seat(table, self.seat_type, self.points)
        elif self.mode == "tabletop" and table is not None:
            table.tabletop = list(self.points)
        elif self.mode == "zone":
            self.selected = self.draft.add_zone(self.zone_kind, self.points)
        self.message = f"Added {self.mode}"
        self.mode, self.points = None, []
        self.dirty = True

    def save(self) -> bool:
        try:
            layout = self.draft.build()
        except ValidationError as exc:
            first = exc.errors()[0]
            self.message = f"NOT saved: {first['msg']} at {'.'.join(map(str, first['loc']))}"
            return False
        save_layout(self.out, layout)
        warnings = layout.warnings()
        self.message = f"Saved {self.out.name} (capacity {layout.capacity})" + (
            f"; {len(warnings)} warning(s): {warnings[0]}" if warnings else ""
        )
        self.dirty = False
        return True

    # ------------------------------------------------------------------ input

    def on_key(self, key: int) -> bool:
        """Handle one key; returns False to quit."""
        if key == ord("q"):
            if self.dirty and not self.quit_armed:
                self.quit_armed = True
                self.message = "Unsaved changes: W to save, Q again to discard"
                return True
            return False
        self.quit_armed = False
        if ord("0") <= key <= ord("9"):
            self.digits += chr(key)
        elif key == 13:
            self.finish()
        elif key == 8:
            if self.points:
                self.points.pop()
            else:
                self.digits = ""
        elif key == 27:
            self.mode, self.points = None, []
            self.message = "Cancelled"
        elif key in (ord("t"), ord("s"), ord("o"), ord("z")):
            self.start({"t": "table", "s": "seat", "o": "tabletop", "z": "zone"}[chr(key)])
        elif key == ord("y"):
            self.seat_type = SEAT_TYPES[(SEAT_TYPES.index(self.seat_type) + 1) % len(SEAT_TYPES)]
            self.message = f"Seat type: {self.seat_type.value}"
        elif key == ord("k"):
            self.zone_kind = ZONE_KINDS[(ZONE_KINDS.index(self.zone_kind) + 1) % len(ZONE_KINDS)]
            self.message = f"Zone kind: {self.zone_kind.value}"
        elif key == 9 and self.draft.tables:
            tables = self.draft.tables
            current = self.selected_table
            i = (tables.index(current) + 1) % len(tables) if current in tables else 0
            self.selected = tables[i]
        elif key == ord("x") and self.selected is not None:
            self.draft.delete(self.selected)
            self.message = f"Deleted {self.selected.id}"
            self.selected = None
            self.dirty = True
        elif key == ord("c"):
            self.set_capacity()
        elif key in (ord("f"), ord("b")):
            step = round(self.reader.fps) * (1 if key == ord("f") else -1)
            self.frame_index = max(0, min(self.reader.frame_count - 1, self.frame_index + step))
        elif key == ord("w"):
            self.save()
        elif key == ord("l"):
            self.labels = not self.labels
        return True

    def set_capacity(self) -> None:
        table = self.selected_table
        if table is None or not self.digits:
            self.message = "Select a table and type its capacity first"
            return
        value = int(self.digits)
        self.digits = ""
        table.capacity = value if value > 0 else None
        self.message = f"{table.id} capacity = {table.capacity or 'number of seats'}"
        self.dirty = True

    def on_mouse(self, event: int, x: int, y: int, _flags: int, _: object) -> None:
        image = self.reader.read(self.frame_index)
        nx = min(1.0, max(0.0, x / self.scale / image.shape[1]))
        ny = min(1.0, max(0.0, y / self.scale / image.shape[0]))
        if event == cv2.EVENT_LBUTTONDOWN and self.mode is not None:
            self.points.append((round(nx, 5), round(ny, 5)))
        elif event == cv2.EVENT_RBUTTONDOWN:
            self.selected = self.item_at(nx, ny)
            self.message = f"Selected {self.selected.id}" if self.selected else "Nothing there"

    # ------------------------------------------------------------------ render

    def render(self) -> Image:
        image = self.reader.read(self.frame_index).copy()
        h, w = image.shape[:2]
        try:
            draw_layout(image, self.draft.build(), show_labels=self.labels)
        except ValidationError:
            # Half-finished or invalid drafts: draw raw outlines so work stays visible.
            for item in self.items():
                pts = np.round(np.asarray(item.points) * (w, h)).astype(np.int32)
                cv2.polylines(image, [pts], True, (0, 0, 255), 2)
        if self.selected is not None:
            pts = np.round(np.asarray(self.selected.points) * (w, h)).astype(np.int32)
            cv2.polylines(image, [pts], True, HIGHLIGHT, 4, cv2.LINE_AA)
        if self.points:
            color = (
                SEAT_COLORS[self.seat_type] if self.mode == "seat"
                else ZONE_COLORS[self.zone_kind] if self.mode == "zone" else (255, 255, 255)
            )  # fmt: skip
            pts = np.round(np.asarray(self.points) * (w, h)).astype(np.int32)
            cv2.polylines(image, [pts], False, color, 2, cv2.LINE_AA)
            for p in pts:
                cv2.circle(image, (int(p[0]), int(p[1])), 5, color, -1)
        self.scale = min(1.0, MAX_DISPLAY[0] / w, MAX_DISPLAY[1] / h)
        view = cv2.resize(image, (round(w * self.scale), round(h * self.scale)))
        sel = self.selected.id if self.selected else "-"
        lines = [
            f"{self.draft.camera_id} | frame {self.frame_index} | tables {len(self.draft.tables)} "
            f"| zones {len(self.draft.zones)} | selected {sel} | seat type {self.seat_type.value} "
            f"| zone kind {self.zone_kind.value}{' | UNSAVED' if self.dirty else ''}",
            f"input: {self.digits}   {self.message}",
        ]
        panel = view[: 22 * len(lines) + 10, :]
        panel[:] = (panel * 0.35).astype(np.uint8)
        for i, text in enumerate(lines):
            cv2.putText(
                view, text, (10, 22 * (i + 1)), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (255, 255, 255), 1, cv2.LINE_AA,
            )  # fmt: skip
        return np.asarray(view, dtype=np.uint8)

    def run(self) -> None:
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(WINDOW, self.on_mouse)
        try:
            while True:
                cv2.imshow(WINDOW, self.render())
                key = cv2.waitKey(30) & 0xFF
                if key != 255 and not self.on_key(key):
                    break
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    break
        finally:
            cv2.destroyAllWindows()
            self.reader.close()
        if self.dirty:
            print("WARNING: unsaved changes were discarded")


def main() -> int:
    parser = argparse.ArgumentParser(description="Table/seat/zone mapping (Module 2.1)")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--video", type=Path, help="Recording of the camera view")
    source.add_argument(
        "--image", type=Path, help="A still picture of the camera view (capture_reference.py)"
    )
    parser.add_argument("--camera-id", required=True)
    parser.add_argument(
        "--layout", type=Path, help="Layout file (default config/layouts/<id>.json)"
    )
    parser.add_argument("--frame", type=int, default=0, help="Reference frame index")
    parser.add_argument("--author", default="", help="Recorded in the layout")
    args = parser.parse_args()
    path = args.image or args.video
    if not path.is_file():
        parser.error(f"file not found: {path}")
    Mapper(args).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
