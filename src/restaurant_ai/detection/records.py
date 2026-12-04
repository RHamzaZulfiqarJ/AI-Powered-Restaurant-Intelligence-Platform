"""Serialisable per-frame detection records (JSON Lines).

The detection log is the hand-off format between online detection and offline
analysis (counting stability, evaluation against ground truth).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import IO, Any

from restaurant_ai.detection.types import DetectionResult

SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class PersonRecord:
    box: tuple[float, float, float, float]
    confidence: float
    keypoints_visible: int  # keypoints with confidence >= 0.5

    def as_dict(self) -> dict[str, Any]:
        return {
            "box": [round(v, 1) for v in self.box],
            "conf": round(self.confidence, 4),
            "kp_visible": self.keypoints_visible,
        }


@dataclass(frozen=True, slots=True)
class DetectionRecord:
    camera_id: str
    frame_index: int
    timestamp: datetime
    model: str
    people: tuple[PersonRecord, ...]
    inference_ms: float
    total_ms: float

    @classmethod
    def from_result(
        cls, camera_id: str, frame_index: int, timestamp: datetime, result: DetectionResult
    ) -> DetectionRecord:
        people = tuple(
            PersonRecord(
                box=p.box.as_tuple(),
                confidence=p.confidence,
                keypoints_visible=int((p.keypoints.confidence >= 0.5).sum()) if p.keypoints else 0,
            )
            for p in result.people
        )
        return cls(
            camera_id=camera_id,
            frame_index=frame_index,
            timestamp=timestamp,
            model=result.model_name,
            people=people,
            inference_ms=result.timing.inference_ms,
            total_ms=result.timing.total_ms,
        )

    @property
    def people_count(self) -> int:
        return len(self.people)

    def as_dict(self) -> dict[str, Any]:
        return {
            "v": SCHEMA_VERSION,
            "camera_id": self.camera_id,
            "frame": self.frame_index,
            "ts": self.timestamp.isoformat(),
            "model": self.model,
            "count": self.people_count,
            "people": [p.as_dict() for p in self.people],
            "inference_ms": round(self.inference_ms, 2),
            "total_ms": round(self.total_ms, 2),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DetectionRecord:
        if data.get("v") != SCHEMA_VERSION:
            raise ValueError(f"unsupported detection record version: {data.get('v')}")
        return cls(
            camera_id=data["camera_id"],
            frame_index=int(data["frame"]),
            timestamp=datetime.fromisoformat(data["ts"]),
            model=data["model"],
            people=tuple(
                PersonRecord(
                    box=(p["box"][0], p["box"][1], p["box"][2], p["box"][3]),
                    confidence=float(p["conf"]),
                    keypoints_visible=int(p["kp_visible"]),
                )
                for p in data["people"]
            ),
            inference_ms=float(data["inference_ms"]),
            total_ms=float(data["total_ms"]),
        )


class DetectionLogWriter:
    """Append-only JSON Lines writer (one record per line, flushed per record)."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._handle: IO[str] = path.open("w", encoding="utf-8", newline="\n")
        self.records = 0

    def write(self, record: DetectionRecord) -> None:
        self._handle.write(json.dumps(record.as_dict(), separators=(",", ":")) + "\n")
        self._handle.flush()
        self.records += 1

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> DetectionLogWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_detection_log(path: Path) -> list[DetectionRecord]:
    with path.open(encoding="utf-8") as handle:
        return [DetectionRecord.from_dict(json.loads(line)) for line in handle if line.strip()]
