"""Validated model configuration."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir


class ModelTask(StrEnum):
    DETECT = "detect"
    POSE = "pose"


class ModelSpec(BaseModel):
    """Everything needed to load and run one YOLO model reproducibly."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    weights: str = Field(description="Weights file name, e.g. 'yolo26s.pt' or 'yolo26s-pose.pt'.")
    task: ModelTask
    imgsz: int = Field(default=640, ge=32, le=4096, multiple_of=32)
    conf: float = Field(default=0.25, ge=0.0, le=1.0)
    iou: float = Field(default=0.5, ge=0.0, le=1.0, description="NMS IoU (ignored when nms_free).")
    max_det: int = Field(default=300, ge=1)
    classes: tuple[int, ...] | None = Field(
        default=None, description="Restrict output to these COCO class ids (None = all)."
    )
    device: str = Field(default="auto", description="'auto', 'cpu', 'cuda:0', ...")
    half: bool = Field(default=False, description="FP16 inference (GPU only).")
    nms_free: bool = Field(
        default=False,
        description="Use YOLO26's one-to-one (NMS-free) head instead of one-to-many + NMS.",
    )

    @model_validator(mode="after")
    def _check_task_matches_weights(self) -> Self:
        is_pose_file = "-pose" in self.weights
        if is_pose_file != (self.task is ModelTask.POSE):
            raise ValueError(f"weights '{self.weights}' do not match task '{self.task}'")
        if not self.weights.endswith((".pt", ".onnx", ".engine")):
            raise ValueError(f"unsupported weights format: '{self.weights}'")
        return self

    @property
    def name(self) -> str:
        """Short identifier used in logs and reports, e.g. 'yolo26s@640' or 'yolo26s@640/e2e'."""
        stem = self.weights.rsplit(".", 1)[0]
        return f"{stem}@{self.imgsz}{'/e2e' if self.nms_free else ''}{'/fp16' if self.half else ''}"


class ModelsConfig(BaseModel):
    """Contents of ``config/models.json``: which models the pipeline runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    selected_on: str
    evidence: str
    status: str
    people: ModelSpec
    people_fallback: ModelSpec | None = None
    objects: ModelSpec | None = Field(
        default=None, description="COCO object detector for tabletops (Module 2.9)"
    )

    @model_validator(mode="after")
    def _people_models_must_be_pose(self) -> Self:
        for label, spec in (("people", self.people), ("people_fallback", self.people_fallback)):
            if spec is not None and spec.task is not ModelTask.POSE:
                raise ValueError(f"'{label}' must be a pose model (keypoints are required)")
        if self.objects is not None and self.objects.task is not ModelTask.DETECT:
            raise ValueError("'objects' must be a detection model")
        return self


def load_models_config(path: Path | None = None) -> ModelsConfig:
    """Load and validate ``config/models.json`` (or ``path``)."""
    path = path or config_dir() / "models.json"
    return ModelsConfig.model_validate_json(path.read_text(encoding="utf-8"))
