"""Modules 2.4 / 2.5 — posture or role labelling, one detected person at a time.

Shows every person the pipeline counts (confidence >= 0.25 after duplicate removal)
at positions every ``--every`` seconds: the whole frame on the left (current person
highlighted) and an enlarged crop on the right. Labels are saved immediately to
``--out`` (resumable; other clips in the file are kept). Frames are shown locally only.

Usage:
    python scripts/label_posture.py --video data/raw/public_mixkit/mixkit_4385-1080.mp4
        --out data/ground_truth/public_mixkit_posture.json --labeler NAME [--every 1.5]
    python scripts/label_posture.py --task role --video ... --out ..._roles.json ...

Keys:  S = sitting   T = standing   U = can't tell      (saves, moves to the next person)
       1 / 2 / 3 = view front / side / back    L = leaning on/off   (optional tags)
       N / Space = next   P = previous   J = next unlabelled   H = help   Q / Esc = quit
Roles: C = customer   W = staff (worker)   O = other (passer-by, delivery)   U = can't tell
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.dedup import DedupConfig, load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.evaluation.ground_truth import (
    Box,
    PostureLabelValue,
    RoleLabelValue,
    View,
)
from restaurant_ai.evaluation.labelling import (
    FrameReader,
    PostureStore,
    RoleStore,
    label_positions,
)

WINDOW = "label_posture"
FRAME_AREA = (1100, 800)
CROP_AREA = (420, 640)
POSTURE_KEYS: dict[int, PostureLabelValue] = {
    ord("s"): "sitting",
    ord("t"): "standing",
    ord("u"): "unknown",
}
VIEW_KEYS: dict[int, View] = {ord("1"): "front", ord("2"): "side", ord("3"): "back"}
ROLE_KEYS: dict[int, RoleLabelValue] = {
    ord("c"): "customer",
    ord("w"): "staff",
    ord("o"): "other",
    ord("u"): "unknown",
}
COLOURS = {
    "sitting": (60, 200, 60),
    "standing": (0, 160, 255),
    "customer": (60, 200, 60),
    "staff": (40, 40, 230),
    "other": (0, 160, 255),
    "unknown": (160, 160, 160),
    None: (230, 230, 230),
}
YELLOW, WHITE = (0, 230, 255), (255, 255, 255)


@dataclass(frozen=True, slots=True)
class Item:
    frame_index: int
    box: Box


def build_items(
    log: list[DetectionRecord],
    positions: list[int],
    min_confidence: float,
    dedup: DedupConfig,
) -> list[Item]:
    by_frame = {r.frame_index: r for r in log}
    items = []
    for frame in positions:
        record = by_frame.get(frame)
        if record is None:
            continue
        people = [p.to_detection() for p in record.people if p.confidence >= min_confidence]
        kept = remove_duplicates(people, dedup).kept
        for det in sorted(kept, key=lambda d: d.box.x1):
            items.append(Item(frame, det.box.as_tuple()))
    return items


class PostureLabeller:
    help_prefixes: tuple[str, ...] = ("Keys", "S =", "1 /", "N /")

    def __init__(self, reader: FrameReader, items: list[Item], store: PostureStore) -> None:
        if not items:
            raise ValueError("no people to label at the chosen positions")
        self.reader, self.items, self.store = reader, items, store
        self.index = 0
        self.show_help = True
        self.message = ""
        self.draft_view: View | None = None
        self.draft_leaning = False
        self.next_unlabelled()

    @property
    def item(self) -> Item:
        return self.items[self.index]

    def label_of(self, item: Item) -> str | None:
        label = self.store.get(item.frame_index, item.box)
        return None if label is None else label.posture

    def move(self, step: int) -> None:
        self.index = max(0, min(len(self.items) - 1, self.index + step))
        self.draft_view, self.draft_leaning = None, False

    def next_unlabelled(self) -> None:
        for k in range(len(self.items)):
            i = (self.index + k) % len(self.items)
            if self.label_of(self.items[i]) is None:
                self.index = i
                self.draft_view, self.draft_leaning = None, False
                return
        self.message = "All people labelled"

    def on_key(self, key: int) -> bool:
        """Handle one key; returns False to quit."""
        if key in (27, ord("q")):
            return False
        item = self.item
        saved = self.store.get(item.frame_index, item.box)
        if key in POSTURE_KEYS:
            view = self.draft_view if saved is None else (self.draft_view or saved.view)
            leaning = self.draft_leaning if saved is None else saved.leaning ^ self.draft_leaning
            self.store.put(
                item.frame_index, item.box, POSTURE_KEYS[key], view=view, leaning=leaning
            )
            self.message = f"Saved: {POSTURE_KEYS[key]}"
            if self.index == len(self.items) - 1:
                self.next_unlabelled()
            else:
                self.move(1)
        elif key in VIEW_KEYS or key == ord("l"):
            if key == ord("l"):
                self.draft_leaning = not self.draft_leaning
            else:
                self.draft_view = VIEW_KEYS[key]
            if saved is not None:  # tag an existing label right away
                leaning = saved.leaning ^ self.draft_leaning
                view = self.draft_view or saved.view
                self.store.put(
                    item.frame_index, item.box, saved.posture, view=view, leaning=leaning
                )
                self.draft_view, self.draft_leaning = None, False
        elif key in (ord("n"), 32):
            self.move(1)
        elif key == ord("p"):
            self.move(-1)
        elif key == ord("j"):
            self.next_unlabelled()
        elif key == ord("h"):
            self.show_help = not self.show_help
        return True

    def render(self) -> Image:
        item = self.item
        image = self.reader.read(item.frame_index)
        h, w = image.shape[:2]
        scale = min(FRAME_AREA[0] / w, FRAME_AREA[1] / h)
        view = cv2.resize(image, (round(w * scale), round(h * scale)))
        for other in self.items:
            if other.frame_index != item.frame_index:
                continue
            x1, y1, x2, y2 = (round(v * scale) for v in other.box)
            current = other == item
            colour = YELLOW if current else COLOURS[self.label_of(other)]
            cv2.rectangle(view, (x1, y1), (x2, y2), colour, 3 if current else 1)

        x1, y1, x2, y2 = item.box
        pad_x, pad_y = 0.25 * (x2 - x1), 0.15 * (y2 - y1)
        region = image[
            max(0, int(y1 - pad_y)) : min(h, int(y2 + pad_y)),
            max(0, int(x1 - pad_x)) : min(w, int(x2 + pad_x)),
        ]
        cs = min(CROP_AREA[0] / region.shape[1], CROP_AREA[1] / region.shape[0])
        crop = cv2.resize(
            region, (max(1, round(region.shape[1] * cs)), max(1, round(region.shape[0] * cs)))
        )
        canvas = np.zeros(
            (max(view.shape[0], CROP_AREA[1] + 160), view.shape[1] + CROP_AREA[0] + 20, 3), np.uint8
        )
        canvas[: view.shape[0], : view.shape[1]] = view
        ox = view.shape[1] + 10
        canvas[: crop.shape[0], ox : ox + crop.shape[1]] = crop

        tags = self.describe(item)
        draft = (self.draft_view or "") + (" leaning" if self.draft_leaning else "")
        done = sum(1 for it in self.items if self.label_of(it) is not None)
        lines = [
            f"person {self.index + 1}/{len(self.items)} | frame {item.frame_index} "
            f"| {done} labelled",
            f"label: {tags or '-'}" + (f"   pending tags: {draft}" if draft.strip() else ""),
            self.message,
        ]
        if self.show_help:
            lines += [
                ln.strip()
                for ln in (__doc__ or "").splitlines()
                if ln.strip().startswith(self.help_prefixes)
            ]
        y = CROP_AREA[1] + 20
        for text in lines:
            cv2.putText(
                canvas, text, (ox, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, WHITE, 1, cv2.LINE_AA
            )
            y += 20
        return canvas

    def describe(self, item: Item) -> str:
        saved = self.store.get(item.frame_index, item.box)
        if saved is None:
            return ""
        return (
            f"{saved.posture}"
            + (f", {saved.view}" if saved.view else "")
            + (", leaning" if saved.leaning else "")
        )

    def run(self) -> None:
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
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
        print(f"{self.store.labelled()} people labelled for {self.store.clip} in {self.store.path}")


class RoleLabeller(PostureLabeller):
    """Customer / staff / other: same items and screen, role keys only (no tags)."""

    help_prefixes = ("Roles", "N /")

    def __init__(self, reader: FrameReader, items: list[Item], store: RoleStore) -> None:
        self.role_store = store
        super().__init__(reader, items, store)  # type: ignore[arg-type]

    def label_of(self, item: Item) -> str | None:
        label = self.role_store.get(item.frame_index, item.box)
        return None if label is None else label.role

    def describe(self, item: Item) -> str:
        return self.label_of(item) or ""

    def on_key(self, key: int) -> bool:
        if key in ROLE_KEYS:
            item = self.item
            self.role_store.put(item.frame_index, item.box, ROLE_KEYS[key])
            self.message = f"Saved: {ROLE_KEYS[key]}"
            if self.index == len(self.items) - 1:
                self.next_unlabelled()
            else:
                self.move(1)
            return True
        if key in POSTURE_KEYS or key in VIEW_KEYS or key == ord("l"):
            return True  # posture keys do nothing here (U is handled as a role above)
        return super().on_key(key)


def main() -> int:
    parser = argparse.ArgumentParser(description="Posture / role labelling (Modules 2.4, 2.5)")
    parser.add_argument("--task", choices=["posture", "role"], default="posture")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="Label file (JSON)")
    parser.add_argument("--labeler", required=True)
    parser.add_argument("--log", type=Path, help="detections.jsonl (default: the clip's log)")
    parser.add_argument("--every", type=float, default=1.5, help="Seconds between frames")
    parser.add_argument("--min-conf", type=float, default=0.25)
    args = parser.parse_args()
    if not args.video.is_file():
        parser.error(f"video not found: {args.video}")
    clip = args.video.stem
    log_path = args.log or data_dir() / "processed" / "detections" / clip / "detections.jsonl"
    reader = FrameReader(args.video)
    positions = label_positions(reader.frame_count, reader.fps, args.every)
    items = build_items(read_detection_log(log_path), positions, args.min_conf, load_dedup_config())
    if args.task == "role":
        RoleLabeller(reader, items, RoleStore(args.out, clip, args.labeler)).run()
    else:
        PostureLabeller(reader, items, PostureStore(args.out, clip, args.labeler)).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
