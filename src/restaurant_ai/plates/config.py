"""Settings of the plate check (Module 4.2): ``config/plates.json``."""

from __future__ import annotations

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir


class PlatesConfig(BaseModel):
    """Contents of ``config/plates.json``. Sizes are relative to the table, never pixels,
    so the same settings fit any camera and any restaurant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    enabled: bool = True
    detector_weights: str = Field(
        default="plate_detector_r1.pt", description="In models/plates/ (git-ignored)"
    )
    classifier_weights: str = Field(
        default="plate_classifier_r3.pt", description="In models/plates/ (git-ignored)"
    )
    device: str = Field(default="auto", description="'auto', 'cpu', 'cuda:0', ...")
    detect_imgsz: int = Field(default=640, ge=64, le=1920, multiple_of=32)
    detect_conf: float = Field(default=0.4, gt=0, lt=1, description="Plate detector confidence")
    classify_imgsz: int = Field(default=224, ge=32, le=640, multiple_of=32)
    empty_threshold: float = Field(
        default=0.8, gt=0.5, lt=1, description="P(empty) at or above which a plate looks empty"
    )
    interval_seconds: float = Field(default=2.0, gt=0, description="Time between checks")
    tables_per_check: int = Field(
        default=4, ge=1, description="Tables looked at per check; more tables take turns"
    )
    crop_margin: float = Field(
        default=0.2, ge=0, le=1, description="Added around the tabletop, share of its longer side"
    )
    min_plate_size: float = Field(
        default=0.06, gt=0, lt=1, description="Plate's longer side / tabletop's longer side"
    )
    max_plate_size: float = Field(default=0.8, gt=0, le=2)
    plate_margin: float = Field(
        default=0.1, ge=0, le=1, description="Context around a plate for the classifier"
    )
    match_iou: float = Field(default=0.3, gt=0, lt=1, description="Same plate at the next check")
    match_contained: float = Field(
        default=0.6,
        gt=0,
        le=1,
        description="Also the same plate when this share of the smaller box lies in the other",
    )
    confirm_checks: int = Field(
        default=3, ge=1, le=20, description="Checks in a row that must agree to change a plate"
    )
    drop_after_misses: int = Field(
        default=3,
        ge=1,
        le=50,
        description="Checks a plate can go unseen (not hidden) before it is gone",
    )
    drop_after_hidden: int = Field(
        default=15,
        ge=1,
        le=500,
        description="Checks a plate can stay unseen even while covered (seated guests "
        "overlap plates in slanted views; a cleared table must not keep ghost plates)",
    )
    hand_conf: float = Field(
        default=0.3,
        gt=0,
        le=1,
        description="Wrist keypoint confidence: while a hand is over a plate it keeps its "
        "state (a hand reads as food)",
    )
    hand_confirm_checks: int = Field(
        default=6,
        ge=1,
        le=50,
        description="A plate only ever seen with a hand over it (a camera at table height) gets "
        "a state after this many agreeing readings",
    )
    hidden_coverage: float = Field(
        default=0.3, gt=0, le=1, description="Share of a plate covered by people: hidden, not gone"
    )
    notes: str = ""

    @model_validator(mode="after")
    def _sizes(self) -> Self:
        if self.min_plate_size >= self.max_plate_size:
            raise ValueError("min_plate_size must be below max_plate_size")
        for name in (self.detector_weights, self.classifier_weights):
            if Path(name).name != name or not name.endswith((".pt", ".onnx", ".engine")):
                raise ValueError(f"weights must be a bare .pt/.onnx/.engine file name: {name}")
        return self

    def scaled(self, factor: float) -> PlatesConfig:
        """Time settings multiplied by ``factor`` (accelerated tests)."""
        return self.model_copy(update={"interval_seconds": self.interval_seconds * factor})


def load_plates_config(path: Path | None = None) -> PlatesConfig:
    path = path or config_dir() / "plates.json"
    if not path.is_file():
        return PlatesConfig(enabled=False, notes=f"{path.name} missing: plate check off")
    return PlatesConfig.model_validate_json(path.read_text(encoding="utf-8"))
