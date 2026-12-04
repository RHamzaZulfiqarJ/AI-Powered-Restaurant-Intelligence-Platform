"""Serialisable per-frame detection records (JSON Lines).

The detection log is the hand-off format between online detection and offline
analysis (counting stability, evaluation against ground truth, posture and seat
association replayed on CPU).

Schema versions:
    1  boxes, confidence, number of visible keypoints
    2  + full pose: ``kp`` = 17 x [x, y, confidence] (pixels, COCO order) per person
Version-1 logs remain readable (``keypoints`` is ``None``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import IO, Any

import numpy as np

from restaurant_ai.detection.types import (
    NUM_KEYPOINTS,
    BoundingBox,
    CocoClass,
    Detection,
    DetectionResult,
    Keypoints,
)

SCHEMA_VERSION = 2
READABLE_VERSIONS = (1, 2)

KeypointTriple = tuple[float, float, float]  # x, y (pixels), confidence


@dataclass(frozen=True, slots=True)
class PersonRecord:
    box: tuple[float, float, float, float]
    confidence: float
    keypoints_visible: int  # keypoints with confidence >= 0.5
    keypoints: tuple[KeypointTriple, ...] | None = None  # 17 COCO keypoints (schema >= 2)

    def __post_init__(self) -> None:
        if self.keypoints is not None and len(self.keypoints) != NUM_KEYPOINTS:
            raise ValueError(f"expected {NUM_KEYPOINTS} keypoints, got {len(self.keypoints)}")

    @staticmethod
    def keypoints_from(kp: Keypoints | None) -> tuple[KeypointTriple, ...] | None:
        if kp is None:
            return None
        return tuple(
            (round(float(x), 1), round(float(y), 1), round(float(c), 3))
            for (x, y), c in zip(kp.xy, kp.confidence, strict=True)
        )

    def to_keypoints(self) -> Keypoints | None:
        if self.keypoints is None:
            return None
        arr = np.asarray(self.keypoints, dtype=np.float32)
        return Keypoints(xy=arr[:, :2].copy(), confidence=arr[:, 2].copy())

    def to_detection(self) -> Detection:
        """Back to the in-memory type, so offline replay runs the same code as live."""
        return Detection(
            class_id=int(CocoClass.PERSON),
            class_name="person",
            confidence=self.confidence,
            box=BoundingBox(*self.box),
            keypoints=self.to_keypoints(),
        )

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "box": [round(v, 1) for v in self.box],
            "conf": round(self.confidence, 4),
            "kp_visible": self.keypoints_visible,
        }
        if self.keypoints is not None:
            out["kp"] = [list(k) for k in self.keypoints]
        return out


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
                keypoints=PersonRecord.keypoints_from(p.keypoints),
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
        if data.get("v") not in READABLE_VERSIONS:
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
                    keypoints=(
                        tuple((float(k[0]), float(k[1]), float(k[2])) for k in p["kp"])
                        if "kp" in p
                        else None
                    ),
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
