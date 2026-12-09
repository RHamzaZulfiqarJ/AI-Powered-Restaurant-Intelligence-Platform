"""Ground-truth label stores and a frame reader (Module 1.7).

The interactive labelling tools that wrote these files were retired on 2026-12-09 (no
more manual labelling); the stores still read the existing labels for the evaluations,
and the frame reader serves the evaluation and layout scripts.

Each store owns one ground-truth file, edits only the rows of its clip (other clips
in the same file are preserved) and saves atomically, so a session can be stopped
and resumed at any time. Nothing is recorded for a position until the labeller
explicitly confirms it — skipping a frame never creates a label.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.camera.types import Image
from restaurant_ai.detection.records import DetectionRecord
from restaurant_ai.evaluation.ground_truth import (
    Box,
    BoxLabels,
    FrameBoxes,
    PostureLabel,
    PostureLabels,
    PostureLabelValue,
    RoleLabel,
    RoleLabels,
    RoleLabelValue,
    TableStateLabel,
    View,
    load_box_labels,
    load_posture_labels,
    load_role_labels,
    load_table_state_labels,
    save_box_labels,
    save_count_rows,
    save_posture_labels,
    save_role_labels,
    save_table_state_labels,
)
from restaurant_ai.occupancy.states import TableState


def label_positions(
    frame_count: int, fps: float, every_s: float, start_s: float = 0.0
) -> list[int]:
    """Frame indices to label: one every ``every_s`` seconds from ``start_s``."""
    if frame_count <= 0 or fps <= 0:
        raise ValueError(f"invalid video: {frame_count} frames at {fps} fps")
    if every_s <= 0 or start_s < 0:
        raise ValueError("every_s must be > 0 and start_s >= 0")
    duration = frame_count / fps
    # Times strictly inside the clip: a position at exactly `duration` has no frame.
    steps = math.ceil((duration - start_s) / every_s - 1e-9) if start_s < duration else 0
    indices = [min(frame_count - 1, round((start_s + i * every_s) * fps)) for i in range(steps)]
    return sorted(set(indices))


def box_at(boxes: Sequence[Box], x: float, y: float) -> int | None:
    """Index of the smallest box containing (x, y) — the one a click most likely means."""
    hits = [(b[2] - b[0]) * (b[3] - b[1]) for b in boxes if b[0] <= x <= b[2] and b[1] <= y <= b[3]]
    if not hits:
        return None
    smallest = min(hits)
    return next(
        i
        for i, b in enumerate(boxes)
        if b[0] <= x <= b[2] and b[1] <= y <= b[3] and (b[2] - b[0]) * (b[3] - b[1]) == smallest
    )


def normalise_box(
    x1: float, y1: float, x2: float, y2: float, width: int, height: int
) -> Box | None:
    """Order corners and clip to the image; ``None`` for boxes too small to be deliberate."""
    a, b = sorted((x1, x2)), sorted((y1, y2))
    box = (max(0.0, a[0]), max(0.0, b[0]), min(float(width), a[1]), min(float(height), b[1]))
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        return None
    return box


class FrameReader:
    """Random access to video frames with exact indices (sequential decode, small cache)."""

    def __init__(self, path: Path, cache_size: int = 32) -> None:
        self.path = path
        self._capture = cv2.VideoCapture(str(path))
        if not self._capture.isOpened():
            raise FileNotFoundError(f"Cannot open video {path}")
        self.fps = float(self._capture.get(cv2.CAP_PROP_FPS)) or 25.0
        self.frame_count = int(self._capture.get(cv2.CAP_PROP_FRAME_COUNT))
        self._next = 0  # index of the frame the next read() returns
        self._cache: dict[int, Image] = {}
        self._cache_size = cache_size

    def read(self, index: int) -> Image:
        if index in self._cache:
            return self._cache[index]
        if index < self._next:  # seeking backwards is not frame-exact in all codecs: reopen
            self._capture.release()
            self._capture = cv2.VideoCapture(str(self.path))
            self._next = 0
        while self._next < index:
            if not self._capture.grab():
                raise IndexError(f"frame {index} beyond end of {self.path.name}")
            self._next += 1
        ok, raw = self._capture.read()
        if not ok:
            raise IndexError(f"frame {index} unreadable in {self.path.name}")
        self._next += 1
        image = np.ascontiguousarray(raw, dtype=np.uint8)
        if len(self._cache) >= self._cache_size:
            self._cache.pop(next(iter(self._cache)))
        self._cache[index] = image
        return image

    def close(self) -> None:
        self._capture.release()


# ---------------------------------------------------------------------------- stores


class CountStore:
    def __init__(self, path: Path, clip: str, labeler: str) -> None:
        self.path, self.clip, self.labeler = path, clip, labeler
        self._rows: dict[tuple[str, int], dict[str, object]] = {}
        if path.is_file():
            with path.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    self._rows[(row["clip"], int(row["frame_index"]))] = dict(row)

    def get(self, frame_index: int) -> dict[str, object] | None:
        return self._rows.get((self.clip, frame_index))

    def put(
        self, frame_index: int, certain: int, uncertain: int = 0, seated: int = 0, notes: str = ""
    ) -> None:
        if min(certain, uncertain, seated) < 0 or seated > certain:
            raise ValueError("counts must be >= 0 and seated <= certain")
        self._rows[(self.clip, frame_index)] = {
            "clip": self.clip, "frame_index": frame_index, "people_certain": certain,
            "people_uncertain": uncertain, "seated_certain": seated, "labeler": self.labeler,
            "notes": notes,
        }  # fmt: skip
        self.save()

    def labelled(self) -> set[int]:
        return {f for c, f in self._rows if c == self.clip}

    def save(self) -> None:
        save_count_rows(self.path, list(self._rows.values()))


class BoxStore:
    def __init__(self, path: Path, clip: str, labeler: str) -> None:
        self.path, self.clip, self.labeler = path, clip, labeler
        labels = load_box_labels(path) if path.is_file() else BoxLabels()
        self._frames = {(f.clip, f.frame_index): f for f in labels.frames}

    def get(self, frame_index: int) -> FrameBoxes | None:
        return self._frames.get((self.clip, frame_index))

    def put(
        self,
        frame_index: int,
        people: Sequence[Box],
        ignore: Sequence[Box] = (),
        *,
        prefilled: bool = False,
    ) -> None:
        self._frames[(self.clip, frame_index)] = FrameBoxes(
            clip=self.clip, frame_index=frame_index, people=tuple(people), ignore=tuple(ignore),
            labeler=self.labeler, prefilled=prefilled,
        )  # fmt: skip
        self.save()

    def labelled(self) -> set[int]:
        return {f for c, f in self._frames if c == self.clip}

    def save(self) -> None:
        save_box_labels(self.path, BoxLabels(frames=tuple(self._frames.values())))


class PostureStore:
    """Posture labels for one clip; a label is keyed by frame and detection box."""

    def __init__(self, path: Path, clip: str, labeler: str) -> None:
        self.path, self.clip, self.labeler = path, clip, labeler
        labels = load_posture_labels(path) if path.is_file() else PostureLabels()
        self._crops = {c.key: c for c in labels.crops}

    def get(self, frame_index: int, box: Box) -> PostureLabel | None:
        return self._crops.get((self.clip, frame_index, box))

    def put(
        self,
        frame_index: int,
        box: Box,
        posture: PostureLabelValue,
        *,
        view: View | None = None,
        leaning: bool = False,
    ) -> PostureLabel:
        label = PostureLabel(
            clip=self.clip, frame_index=frame_index, box=box, posture=posture, view=view,
            leaning=leaning, labeler=self.labeler,
        )  # fmt: skip
        self._crops[label.key] = label
        self.save()
        return label

    def labelled(self) -> int:
        return sum(1 for c, _, _ in self._crops if c == self.clip)

    def save(self) -> None:
        save_posture_labels(self.path, PostureLabels(crops=tuple(self._crops.values())))


class RoleStore:
    """Role labels for one clip; a label is keyed by frame and detection box."""

    def __init__(self, path: Path, clip: str, labeler: str) -> None:
        self.path, self.clip, self.labeler = path, clip, labeler
        labels = load_role_labels(path) if path.is_file() else RoleLabels()
        self._crops = {c.key: c for c in labels.crops}

    def get(self, frame_index: int, box: Box) -> RoleLabel | None:
        return self._crops.get((self.clip, frame_index, box))

    def put(self, frame_index: int, box: Box, role: RoleLabelValue) -> RoleLabel:
        label = RoleLabel(
            clip=self.clip, frame_index=frame_index, box=box, role=role, labeler=self.labeler
        )
        self._crops[label.key] = label
        self.save()
        return label

    def labelled(self) -> int:
        return sum(1 for c, _, _ in self._crops if c == self.clip)

    def save(self) -> None:
        save_role_labels(self.path, RoleLabels(crops=tuple(self._crops.values())))


@dataclass
class TableEntry:
    state: TableState
    seated: int


class TableStore:
    def __init__(self, path: Path, clip: str, labeler: str, fps: float) -> None:
        self.path, self.clip, self.labeler, self.fps = path, clip, labeler, fps
        rows = load_table_state_labels(path) if path.is_file() else []
        self._rows = {(r.clip, round(r.time_s, 3), r.table_id): r for r in rows}

    def time_of(self, frame_index: int) -> float:
        return round(frame_index / self.fps, 3)

    def get(self, frame_index: int) -> dict[str, TableEntry]:
        t = self.time_of(frame_index)
        return {
            tid: TableEntry(r.state, r.seated_count)
            for (c, rt, tid), r in self._rows.items()
            if c == self.clip and rt == t
        }

    def put(self, frame_index: int, entries: dict[str, TableEntry]) -> None:
        t = self.time_of(frame_index)
        for tid, entry in entries.items():
            if entry.seated < 0:
                raise ValueError("seated count must be >= 0")
            self._rows[(self.clip, t, tid)] = TableStateLabel(
                self.clip, t, tid, entry.state, entry.seated, self.labeler
            )
        self.save()

    def labelled(self) -> set[int]:
        return {round(t * self.fps) for c, t, _ in self._rows if c == self.clip}

    def save(self) -> None:
        save_table_state_labels(self.path, self._rows.values())


def prefill_boxes(record: DetectionRecord, min_confidence: float) -> list[Box]:
    """Model detections as a starting point for box labelling (must be reviewed)."""
    return [p.box for p in record.people if p.confidence >= min_confidence]
