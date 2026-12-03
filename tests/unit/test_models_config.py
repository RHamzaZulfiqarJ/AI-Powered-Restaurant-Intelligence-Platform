from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from restaurant_ai.detection.config import ModelTask, load_models_config


def test_repository_config_is_valid() -> None:
    config = load_models_config()
    assert config.people.task is ModelTask.POSE
    assert config.people.classes == (0,)
    assert config.people.nms_free is False  # NMS-free head produced duplicates (Module 1.2)


def _write(tmp_path: Path, people: dict[str, object]) -> Path:
    path = tmp_path / "models.json"
    path.write_text(
        json.dumps(
            {"version": 1, "selected_on": "x", "evidence": "x", "status": "x", "people": people}
        ),
        encoding="utf-8",
    )
    return path


def test_detect_model_rejected_for_people(tmp_path: Path) -> None:
    path = _write(tmp_path, {"weights": "yolo26s.pt", "task": "detect"})
    with pytest.raises(ValidationError, match="must be a pose model"):
        load_models_config(path)


def test_unknown_key_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path, {"weights": "yolo26s-pose.pt", "task": "pose", "typo": 1})
    with pytest.raises(ValidationError):
        load_models_config(path)
