"""Object detections per frame as JSON Lines (Module 2.9).

Separate from the people log (``records.py``): written by the object detector,
which runs less often, and holding every COCO class so that tabletop analysis can be
tuned offline on CPU (which classes count, which confidence) without re-running it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from restaurant_ai.detection.types import BoundingBox, Detection, DetectionResult

SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class ObjectRecord:
    frame_index: int
    timestamp: datetime
    model: str
    objects: tuple[Detection, ...]

    @classmethod
    def from_result(
        cls, frame_index: int, timestamp: datetime, result: DetectionResult
    ) -> ObjectRecord:
        return cls(frame_index, timestamp, result.model_name, result.detections)

    def as_dict(self) -> dict[str, Any]:
        return {
            "v": SCHEMA_VERSION,
            "frame": self.frame_index,
            "ts": self.timestamp.isoformat(),
            "model": self.model,
            "objects": [
                {
                    "cls": d.class_id,
                    "name": d.class_name,
                    "conf": round(d.confidence, 4),
                    "box": [round(v, 1) for v in d.box.as_tuple()],
                }
                for d in self.objects
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ObjectRecord:
        if data.get("v") != SCHEMA_VERSION:
            raise ValueError(f"unsupported objects log version {data.get('v')}")
        objects = tuple(
            Detection(int(o["cls"]), str(o["name"]), float(o["conf"]), BoundingBox(*o["box"]))
            for o in data["objects"]
        )
        return cls(
            int(data["frame"]), datetime.fromisoformat(data["ts"]), str(data["model"]), objects
        )


class ObjectLogWriter:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._handle = path.open("w", encoding="utf-8")

    def write(self, record: ObjectRecord) -> None:
        self._handle.write(json.dumps(record.as_dict(), separators=(",", ":")) + "\n")

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> ObjectLogWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_object_log(path: Path) -> list[ObjectRecord]:
    with path.open(encoding="utf-8") as handle:
        return [ObjectRecord.from_dict(json.loads(line)) for line in handle if line.strip()]
