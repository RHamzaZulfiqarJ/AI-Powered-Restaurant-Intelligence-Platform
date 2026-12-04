"""Privacy configuration (``config/privacy.json``)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.annotation.face_detector import YuNetFaceDetector
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.core.paths import config_dir


class FaceDetectorConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = True
    score_threshold: float = Field(default=0.6, gt=0, lt=1)
    max_width: int | None = Field(default=None, ge=160)


class PrivacyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    method: BlurMethod = BlurMethod.PIXELATE
    candidate_conf: float | None = Field(default=None, gt=0, lt=1)
    """Also anonymise person detections down to this confidence (below the counting
    threshold). ``None`` = only counted people."""
    face_detector: FaceDetectorConfig = FaceDetectorConfig()
    notes: str = ""

    def build_filter(self) -> PrivacyFilter:
        detector = (
            YuNetFaceDetector(
                self.face_detector.score_threshold, max_width=self.face_detector.max_width
            )
            if self.face_detector.enabled
            else None
        )
        return PrivacyFilter(self.method, detector)


def load_privacy_config(path: Path | None = None) -> PrivacyConfig:
    path = path or config_dir() / "privacy.json"
    return PrivacyConfig.model_validate_json(path.read_text(encoding="utf-8"))
