"""Object detection log and the objects model config (Module 2.9)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from restaurant_ai.detection.config import ModelsConfig, load_models_config
from restaurant_ai.detection.objects_log import (
    ObjectLogWriter,
    ObjectRecord,
    read_object_log,
)
from restaurant_ai.detection.types import (
    BoundingBox,
    Detection,
    DetectionResult,
    InferenceTiming,
)

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def test_roundtrip(tmp_path: Path) -> None:
    objects = (
        Detection(41, "cup", 0.8123456, BoundingBox(10.04, 20, 30, 40)),
        Detection(40, "wine glass", 0.31, BoundingBox(50, 60, 70, 90)),
    )
    result = DetectionResult(objects, 1920, 1080, InferenceTiming(1, 2, 3), "yolo26s@960")
    path = tmp_path / "objects.jsonl"
    with ObjectLogWriter(path) as log:
        log.write(ObjectRecord.from_result(7, T0, result))
    (record,) = read_object_log(path)
    assert record.frame_index == 7 and record.timestamp == T0 and record.model == "yolo26s@960"
    assert [o.class_name for o in record.objects] == ["cup", "wine glass"]
    assert record.objects[0].confidence == pytest.approx(0.8123, abs=1e-4)
    assert record.objects[0].box.x1 == pytest.approx(10.0)
    assert json.loads(path.read_text("utf-8"))["v"] == 1
    with pytest.raises(ValueError, match="version"):
        ObjectRecord.from_dict({"v": 2})


def test_objects_model_config() -> None:
    spec = load_models_config().objects
    assert spec is not None and spec.task.value == "detect"
    data = json.loads(load_models_config().model_dump_json())
    data["objects"] = data["people"]  # a pose model is not an object detector
    with pytest.raises(ValidationError, match="detection model"):
        ModelsConfig.model_validate(data)
