"""Module 1.7 — keyboard-driven ground-truth labelling for one video clip.

Three modes, each writing one ground-truth file (resumable; saved after every edit):

    counts   people per frame (certain / uncertain / seated)       -> *_counts.csv
    boxes    one box per person, plus "ignore" regions             -> *_boxes.json
    tables   state + seated count per table every N seconds        -> *_table_states.csv

Examples (V = video file, GT = data/ground_truth/<name>):
    python scripts/label_clip.py counts --video V --out GT_counts.csv --every 10 --labeler me
    python scripts/label_clip.py boxes --video V --out GT_boxes.json --every 1 --labeler me
        [--prefill data/processed/detections/<clip>/detections.jsonl]
    python scripts/label_clip.py tables --video V --out GT_table_states.csv --every 10
        --tables T1,T2,T3 --labeler me [--layout config/layouts/<camera>.json]

Keys (all modes):  N / Space = next position   P = previous   A = accept (save) and next
                   H = help on/off             Q / Esc = quit (everything is already saved)
Counts:            type digits, then C = set certain, U = uncertain, S = seated; Backspace clears
Boxes:             drag = add person   Ctrl+drag = add ignore region   right-click = delete box
                   R = reset to the prefill / saved state
Tables:            [ / ] = select table   E/O/W/K/U/V = empty / occupied / away (W) /
                   needs cleaning (K) / unknown / needs verification; digits + S = seated count

Nothing is recorded for a position until it is accepted (A), or for counts until C is pressed.
Frames are shown locally only; footage never leaves the machine.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from restaurant_ai.annotation.layout_overlay import draw_layout
from restaurant_ai.camera.types import Image
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.evaluation.ground_truth import Box
from restaurant_ai.evaluation.labelling import (
    BoxStore,
    CountStore,
    FrameReader,
    TableEntry,
    TableStore,
    box_at,
    label_positions,
    normalise_box,
    prefill_boxes,
)
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.table_mapping import load_layout

WINDOW = "label_clip"
MAX_DISPLAY = (1600, 900)
STATE_KEYS = {
    ord("e"): TableState.EMPTY,
    ord("o"): TableState.OCCUPIED,
    ord("w"): TableState.AWAY,
    ord("k"): TableState.NEEDS_CLEANING,
    ord("u"): TableState.UNKNOWN,
    ord("v"): TableState.NEEDS_VERIFICATION,
}
GREEN, ORANGE, RED, WHITE, GREY = (
    (60, 200, 60),
    (0, 160, 255),
    (40, 40, 230),
    (255, 255, 255),
    (160, 160, 160),
)


@dataclass
class BoxDraft:
    people: list[Box] = field(default_factory=list)
    ignore: list[Box] = field(default_factory=list)
    prefilled: bool = False
    dirty: bool = False  # edited since last accept


class Labeller:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.mode: str = args.mode
        self.reader = FrameReader(args.video)
        self.clip = args.video.stem
        self.positions = label_positions(self.reader.frame_count, self.reader.fps, args.every)
        self.pos = 0
        self.digits = ""
        self.show_help = True
        self.message = ""
        self.scale = 1.0
        self.drag_start: tuple[int, int] | None = None
        self.drag_now: tuple[int, int] | None = None
        self.drag_ignore = False

        self.counts = (
            CountStore(args.out, self.clip, args.labeler) if args.mode == "counts" else None
        )
        self.boxes = BoxStore(args.out, self.clip, args.labeler) if args.mode == "boxes" else None
        self.tables = (
            TableStore(args.out, self.clip, args.labeler, self.reader.fps)
            if args.mode == "tables"
            else None
        )
        self.table_ids: list[str] = [t for t in (args.tables or "").split(",") if t]
        if args.mode == "tables" and not self.table_ids:
            raise SystemExit("--tables T1,T2,... is required in tables mode")
        self.selected_table = 0
        self.layout = load_layout(args.layout) if getattr(args, "layout", None) else None
        self.prefill: dict[int, DetectionRecord] = {}
        if args.prefill:
            self.prefill = {r.frame_index: r for r in read_detection_log(args.prefill)}
        self.box_draft = BoxDraft()
        self.box_drafts: dict[int, BoxDraft] = {}
        self.table_draft: dict[str, TableEntry] = {}
        self.load_drafts()

    # ------------------------------------------------------------------ state

    @property
    def frame_index(self) -> int:
        return self.positions[self.pos]

    def labelled(self) -> set[int]:
        store: Any = self.counts or self.boxes or self.tables
        return set(store.labelled())

    def initial_box_draft(self) -> BoxDraft:
        assert self.boxes is not None
        saved = self.boxes.get(self.frame_index)
        if saved is not None:
            return BoxDraft(list(saved.people), list(saved.ignore), saved.prefilled)
        if self.frame_index in self.prefill:
            people = prefill_boxes(self.prefill[self.frame_index], self.args.prefill_conf)
            return BoxDraft(people, [], prefilled=True)
        return BoxDraft()

    def load_drafts(self) -> None:
        if self.boxes is not None:
            # Unaccepted edits survive navigation for the whole session.
            if self.frame_index not in self.box_drafts:
                self.box_drafts[self.frame_index] = self.initial_box_draft()
            self.box_draft = self.box_drafts[self.frame_index]
        if self.tables is not None:
            saved_tables = self.tables.get(self.frame_index)
            if saved_tables:
                self.table_draft = saved_tables
            # else keep the previous position's draft: table states usually persist

    def move(self, step: int) -> None:
        new = max(0, min(len(self.positions) - 1, self.pos + step))
        self.digits = ""
        if new == self.pos:
            self.message = "First position" if step < 0 else "Last position"
            return
        self.pos = new
        self.load_drafts()

    def unsaved_positions(self) -> list[int]:
        return sorted(f for f, d in self.box_drafts.items() if d.dirty)

    def accept(self) -> None:
        if self.boxes is not None:
            d = self.box_draft
            self.boxes.put(self.frame_index, d.people, d.ignore, prefilled=d.prefilled)
            d.dirty = False
        elif self.tables is not None:
            missing = [t for t in self.table_ids if t not in self.table_draft]
            if missing:
                self.message = f"Set a state for {', '.join(missing)} first"
                return
            self.tables.put(self.frame_index, dict(self.table_draft))
        elif self.counts is not None and self.counts.get(self.frame_index) is None:
            self.message = "Set the certain count (digits + C) first"
            return
        self.message = f"Saved frame {self.frame_index}"
        self.move(1)

    # ------------------------------------------------------------------ input

    def on_key(self, key: int) -> bool:
        """Handle one key; returns False to quit."""
        if key in (27, ord("q")):
            return False
        if ord("0") <= key <= ord("9"):
            self.digits += chr(key)
        elif key == 8:  # backspace
            self.digits = ""
        elif key in (ord("n"), 32):
            self.move(1)
        elif key == ord("p"):
            self.move(-1)
        elif key == ord("a"):
            self.accept()
        elif key == ord("h"):
            self.show_help = not self.show_help
        elif self.counts is not None and key in (ord("c"), ord("u"), ord("s")):
            self.set_count(chr(key))
        elif self.boxes is not None and key == ord("r"):
            self.box_drafts.pop(self.frame_index, None)
            self.load_drafts()
        elif self.tables is not None:
            self.table_key(key)
        return True

    def set_count(self, which: str) -> None:
        assert self.counts is not None
        if not self.digits:
            self.message = "Type a number first"
            return
        value = int(self.digits)
        self.digits = ""
        row = self.counts.get(self.frame_index)
        certain = int(str(row["people_certain"])) if row else 0
        uncertain = int(str(row["people_uncertain"])) if row else 0
        seated = int(str(row["seated_certain"])) if row else 0
        if which == "c":
            certain = value
        elif which == "u":
            uncertain = value
        else:
            seated = value
        if which != "c" and row is None:
            self.message = "Set the certain count (C) first"
            return
        try:
            self.counts.put(self.frame_index, certain, uncertain, min(seated, certain))
            self.message = f"Saved frame {self.frame_index}"
        except ValueError as exc:
            self.message = str(exc)

    def table_key(self, key: int) -> None:
        tid = self.table_ids[self.selected_table]
        if key == ord("]"):
            self.selected_table = (self.selected_table + 1) % len(self.table_ids)
        elif key == ord("["):
            self.selected_table = (self.selected_table - 1) % len(self.table_ids)
        elif key in STATE_KEYS:
            seated = self.table_draft[tid].seated if tid in self.table_draft else 0
            self.table_draft[tid] = TableEntry(STATE_KEYS[key], seated)
        elif key == ord("s") and self.digits:
            state = self.table_draft[tid].state if tid in self.table_draft else TableState.OCCUPIED
            self.table_draft[tid] = TableEntry(state, int(self.digits))
            self.digits = ""

    def on_mouse(self, event: int, x: int, y: int, flags: int, _: object) -> None:
        if self.boxes is None:
            return
        ox, oy = x / self.scale, y / self.scale
        if event == cv2.EVENT_LBUTTONDOWN:
            self.drag_start, self.drag_now = (x, y), (x, y)
            self.drag_ignore = bool(flags & cv2.EVENT_FLAG_CTRLKEY)
        elif event == cv2.EVENT_MOUSEMOVE and self.drag_start is not None:
            self.drag_now = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self.drag_start is not None:
            sx, sy = self.drag_start
            image = self.reader.read(self.frame_index)
            box = normalise_box(
                sx / self.scale, sy / self.scale, ox, oy, image.shape[1], image.shape[0]
            )
            if box is not None:
                (self.box_draft.ignore if self.drag_ignore else self.box_draft.people).append(box)
                self.box_draft.dirty = True
            self.drag_start = self.drag_now = None
        elif event == cv2.EVENT_RBUTTONDOWN:
            for group in (self.box_draft.people, self.box_draft.ignore):
                i = box_at(group, ox, oy)
                if i is not None:
                    group.pop(i)
                    self.box_draft.dirty = True
                    return

    # ------------------------------------------------------------------ render

    def render(self) -> Image:
        image = self.reader.read(self.frame_index)
        if self.layout is not None:  # where the tables and seats are (tables mode)
            image = image.copy()
            draw_layout(image, self.layout)
        h, w = image.shape[:2]
        self.scale = min(1.0, MAX_DISPLAY[0] / w, MAX_DISPLAY[1] / h)
        display = (round(w * self.scale), round(h * self.scale))
        view: Image = np.ascontiguousarray(cv2.resize(image, display), dtype=np.uint8)
        if self.boxes is not None:
            for b in self.box_draft.people:
                self.rect(view, b, GREEN)
            for b in self.box_draft.ignore:
                self.rect(view, b, GREY)
            if self.drag_start and self.drag_now:
                cv2.rectangle(
                    view, self.drag_start, self.drag_now, GREY if self.drag_ignore else GREEN, 1
                )
        done = self.frame_index in self.labelled()
        lines = [
            f"{self.mode} | {self.clip} | frame {self.frame_index} "
            f"({self.frame_index / self.reader.fps:.1f} s) | "
            f"position {self.pos + 1}/{len(self.positions)} "
            f"| {'LABELLED' if done else 'not labelled'} | {len(self.labelled())} done",
            self.mode_line(),
            f"input: {self.digits}   {self.message}",
        ]
        if self.show_help:
            lines += [
                ln
                for ln in (__doc__ or "").splitlines()
                if ln.startswith(("Keys", " " * 19, "Counts", "Boxes", "Tables"))
            ]
        font, size, step = cv2.FONT_HERSHEY_SIMPLEX, 0.55, 22
        width = max(cv2.getTextSize(t, font, size, 1)[0][0] for t in lines) + 20
        height = step * len(lines) + 10
        panel = view[:height, : min(width, view.shape[1])]
        panel[:] = (panel * 0.35).astype(np.uint8)  # dim the frame behind the text
        for i, text in enumerate(lines):
            colour = (GREEN if done else ORANGE) if i == 0 else WHITE
            cv2.putText(view, text, (10, step * (i + 1)), font, size, colour, 1, cv2.LINE_AA)
        return view

    def rect(self, view: Image, b: Box, colour: tuple[int, int, int]) -> None:
        s = self.scale
        cv2.rectangle(
            view, (round(b[0] * s), round(b[1] * s)), (round(b[2] * s), round(b[3] * s)), colour, 2
        )

    def mode_line(self) -> str:
        if self.counts is not None:
            row = self.counts.get(self.frame_index)
            if row is None:
                return "certain: -  uncertain: -  seated: -"
            return (
                f"certain: {row['people_certain']}  uncertain: {row['people_uncertain']}  "
                f"seated: {row['seated_certain']}"
            )
        if self.boxes is not None:
            d = self.box_draft
            prefilled = "  (prefilled from model - review every box)" if d.prefilled else ""
            unsaved = "  UNSAVED edits - press A to accept" if d.dirty else ""
            return f"people: {len(d.people)}  ignore regions: {len(d.ignore)}{prefilled}{unsaved}"
        parts = []
        for i, tid in enumerate(self.table_ids):
            entry = self.table_draft.get(tid)
            text = f"{tid}={entry.state.value}/{entry.seated}" if entry else f"{tid}=?"
            parts.append(f"[{text}]" if i == self.selected_table else text)
        return "  ".join(parts)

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
        print(f"{len(self.labelled())} positions labelled in {self.args.out}")
        if self.unsaved_positions():
            print(f"WARNING: edits not accepted (not saved) at frames {self.unsaved_positions()}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ground-truth labelling (Module 1.7)")
    parser.add_argument("mode", choices=["counts", "boxes", "tables"])
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, required=True, help="Ground-truth file to create/extend"
    )
    parser.add_argument("--labeler", required=True, help="Who is labelling (recorded per row)")
    parser.add_argument("--every", type=float, default=10.0, help="Seconds between positions")
    parser.add_argument("--tables", help="Comma-separated table ids (tables mode)")
    parser.add_argument("--prefill", type=Path, help="detections.jsonl to start box labels from")
    parser.add_argument("--layout", type=Path, help="Layout to draw (tables mode: table ids)")
    parser.add_argument("--prefill-conf", type=float, default=0.25)
    args = parser.parse_args()
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")
    Labeller(args).run()
    return 0


if __name__ == "__main__":
    np.seterr(all="ignore")
    raise SystemExit(main())
