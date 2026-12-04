"""Ground-truth formats for the evaluation harness (Module 1.7).

========================  ==========================  ===================================
File                      Granularity                 Used to score
========================  ==========================  ===================================
``*counts*.csv``          people per labelled frame   counting (1.5) — see ``counting.py``
``*boxes*.json``          person boxes per frame      detection precision / recall (1.4)
``*table_states*.csv``    state per table every N s   table occupancy (Phase 2)
``*posture*.json``        posture per person crop     sitting / standing (2.4)
========================  ==========================  ===================================

All loaders validate strictly (unknown states, negative counts, duplicate keys,
inverted boxes are errors) because silently wrong ground truth produces confidently
wrong accuracy numbers. Writers are atomic (temp file + rename) so an interrupted
labelling session never leaves a truncated file.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from restaurant_ai.core.files import atomic_write_text
from restaurant_ai.detection.types import BoundingBox
from restaurant_ai.occupancy.states import TableState

Box = tuple[float, float, float, float]


# --------------------------------------------------------------------------- boxes


class FrameBoxes(BaseModel):
    """All people in one labelled frame. ``ignore`` regions are neither rewarded nor
    penalised (e.g. people behind glass, crowds too dense to box individually)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip: str = Field(min_length=1)
    frame_index: int = Field(ge=0)
    people: tuple[Box, ...] = ()
    ignore: tuple[Box, ...] = ()
    labeler: str = Field(min_length=1)
    prefilled: bool = Field(
        default=False, description="Started from model predictions and corrected by a human"
    )

    @field_validator("people", "ignore")
    @classmethod
    def _valid_boxes(cls, boxes: tuple[Box, ...]) -> tuple[Box, ...]:
        for x1, y1, x2, y2 in boxes:
            if not (0 <= x1 < x2 and 0 <= y1 < y2):
                raise ValueError(f"invalid box {(x1, y1, x2, y2)}")
        return boxes

    def people_boxes(self) -> list[BoundingBox]:
        return [BoundingBox(*b) for b in self.people]

    def ignore_boxes(self) -> list[BoundingBox]:
        return [BoundingBox(*b) for b in self.ignore]


class BoxLabels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    frames: tuple[FrameBoxes, ...] = ()

    @field_validator("frames")
    @classmethod
    def _unique(cls, frames: tuple[FrameBoxes, ...]) -> tuple[FrameBoxes, ...]:
        keys = [(f.clip, f.frame_index) for f in frames]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate (clip, frame_index) in box labels")
        return frames

    def for_clip(self, clip: str) -> dict[int, FrameBoxes]:
        return {f.frame_index: f for f in self.frames if f.clip == clip}


def load_box_labels(path: Path) -> BoxLabels:
    return BoxLabels.model_validate_json(path.read_text(encoding="utf-8"))


def save_box_labels(path: Path, labels: BoxLabels) -> None:
    ordered = BoxLabels(frames=tuple(sorted(labels.frames, key=lambda f: (f.clip, f.frame_index))))
    atomic_write_text(path, ordered.model_dump_json(indent=1) + "\n")


# --------------------------------------------------------------------------- posture

PostureLabelValue = Literal["sitting", "standing", "unknown"]
View = Literal["front", "side", "back"]


class PostureLabel(BaseModel):
    """Human posture label for one detected person (identified by its box in the
    detection log). ``unknown`` means the labeller could not tell either."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip: str = Field(min_length=1)
    frame_index: int = Field(ge=0)
    box: Box
    posture: PostureLabelValue
    view: View | None = None
    leaning: bool = False
    labeler: str = Field(min_length=1)

    @field_validator("box")
    @classmethod
    def _valid_box(cls, box: Box) -> Box:
        x1, y1, x2, y2 = box
        if not (0 <= x1 < x2 and 0 <= y1 < y2):
            raise ValueError(f"invalid box {box}")
        return box

    @property
    def key(self) -> tuple[str, int, Box]:
        return (self.clip, self.frame_index, self.box)


class PostureLabels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    crops: tuple[PostureLabel, ...] = ()

    @field_validator("crops")
    @classmethod
    def _unique(cls, crops: tuple[PostureLabel, ...]) -> tuple[PostureLabel, ...]:
        keys = [c.key for c in crops]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate (clip, frame_index, box) in posture labels")
        return crops

    def for_clip(self, clip: str) -> list[PostureLabel]:
        return [c for c in self.crops if c.clip == clip]


def load_posture_labels(path: Path) -> PostureLabels:
    return PostureLabels.model_validate_json(path.read_text(encoding="utf-8"))


def save_posture_labels(path: Path, labels: PostureLabels) -> None:
    ordered = sorted(labels.crops, key=lambda c: (c.clip, c.frame_index, c.box))
    text = PostureLabels(crops=tuple(ordered)).model_dump_json(indent=1)
    atomic_write_text(path, text + "\n")


# ----------------------------------------------------------------------------- roles

RoleLabelValue = Literal["customer", "staff", "other", "unknown"]
"""``other``: a non-customer who is not staff (passer-by, delivery, someone at the
door); ``unknown``: the labeller could not tell."""


class RoleLabel(BaseModel):
    """Human role label for one detected person (identified by its box in the log)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clip: str = Field(min_length=1)
    frame_index: int = Field(ge=0)
    box: Box
    role: RoleLabelValue
    labeler: str = Field(min_length=1)

    @field_validator("box")
    @classmethod
    def _valid_box(cls, box: Box) -> Box:
        x1, y1, x2, y2 = box
        if not (0 <= x1 < x2 and 0 <= y1 < y2):
            raise ValueError(f"invalid box {box}")
        return box

    @property
    def key(self) -> tuple[str, int, Box]:
        return (self.clip, self.frame_index, self.box)


class RoleLabels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    crops: tuple[RoleLabel, ...] = ()

    @field_validator("crops")
    @classmethod
    def _unique(cls, crops: tuple[RoleLabel, ...]) -> tuple[RoleLabel, ...]:
        keys = [c.key for c in crops]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate (clip, frame_index, box) in role labels")
        return crops

    def for_clip(self, clip: str) -> list[RoleLabel]:
        return [c for c in self.crops if c.clip == clip]


def load_role_labels(path: Path) -> RoleLabels:
    return RoleLabels.model_validate_json(path.read_text(encoding="utf-8"))


def save_role_labels(path: Path, labels: RoleLabels) -> None:
    ordered = sorted(labels.crops, key=lambda c: (c.clip, c.frame_index, c.box))
    text = RoleLabels(crops=tuple(ordered)).model_dump_json(indent=1)
    atomic_write_text(path, text + "\n")


# --------------------------------------------------------------------- table states

TABLE_STATE_COLUMNS = ("clip", "time_s", "table_id", "state", "seated_count", "labeler")


@dataclass(frozen=True, slots=True)
class TableStateLabel:
    clip: str
    time_s: float  # position in the clip
    table_id: str
    state: TableState
    seated_count: int
    labeler: str

    def __post_init__(self) -> None:
        if self.time_s < 0:
            raise ValueError(f"negative time in {self}")
        if self.seated_count < 0:
            raise ValueError(f"negative seated_count in {self}")
        if not self.table_id or not self.clip:
            raise ValueError(f"empty clip or table_id in {self}")


def load_table_state_labels(path: Path) -> list[TableStateLabel]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = set(TABLE_STATE_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        labels = []
        for line, row in enumerate(reader, start=2):
            try:
                labels.append(
                    TableStateLabel(
                        clip=row["clip"],
                        time_s=float(row["time_s"]),
                        table_id=row["table_id"],
                        state=TableState(row["state"]),
                        seated_count=int(row["seated_count"]),
                        labeler=row["labeler"],
                    )
                )
            except ValueError as exc:
                raise ValueError(f"{path}:{line}: {exc}") from exc
    keys = [(lab.clip, lab.time_s, lab.table_id) for lab in labels]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate (clip, time_s, table_id) rows in {path}")
    return labels


def save_table_state_labels(path: Path, labels: Iterable[TableStateLabel]) -> None:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(TABLE_STATE_COLUMNS)
    for lab in sorted(labels, key=lambda x: (x.clip, x.time_s, x.table_id)):
        writer.writerow(
            [lab.clip, f"{lab.time_s:.3f}", lab.table_id, lab.state.value, lab.seated_count,
             lab.labeler]
        )  # fmt: skip
    atomic_write_text(path, buffer.getvalue())


# --------------------------------------------------------------------------- counts

COUNT_COLUMNS = (
    "clip", "frame_index", "people_certain", "people_uncertain", "seated_certain", "labeler",
    "notes",
)  # fmt: skip


def save_count_rows(path: Path, rows: Sequence[dict[str, object]]) -> None:
    """Write count labels in the format read by :func:`evaluation.counting.load_count_labels`."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, COUNT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda r: (str(r["clip"]), int(str(r["frame_index"])))):
        writer.writerow({k: row.get(k, "") for k in COUNT_COLUMNS})
    atomic_write_text(path, buffer.getvalue())
