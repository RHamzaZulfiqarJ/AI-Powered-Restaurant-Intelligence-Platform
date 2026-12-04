"""Venue settings (``config/settings.json``): domain parameters of the site.

Phase 1 holds capacity only; later phases add opening hours, time zone, state-machine
timers and alert rules as further sections. Unknown keys are rejected so a typo never
silently falls back to a default.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from restaurant_ai.core.paths import config_dir


class CapacitySettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_people: int | None = Field(
        default=None, gt=0, description="People capacity of the area a camera sees by default"
    )
    per_camera: dict[str, int] = Field(
        default_factory=dict,
        description="Capacity of the area seen by a specific camera (overrides max_people)",
    )
    near_full_percent: float = Field(default=90.0, gt=0, le=100)

    @field_validator("per_camera")
    @classmethod
    def _positive(cls, value: dict[str, int]) -> dict[str, int]:
        bad = {k: v for k, v in value.items() if v <= 0}
        if bad:
            raise ValueError(f"per-camera capacities must be > 0: {bad}")
        return value

    def for_camera(self, camera_id: str) -> int | None:
        """Capacity for ``camera_id``; ``None`` if not configured (readout = UNKNOWN)."""
        return self.per_camera.get(camera_id, self.max_people)


class VenueSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    capacity: CapacitySettings = CapacitySettings()
    notes: str = ""


def load_venue_settings(path: Path | None = None) -> VenueSettings:
    """Load ``config/settings.json`` (or ``path``). A missing file is an error, not a default."""
    path = path or config_dir() / "settings.json"
    return VenueSettings.model_validate_json(path.read_text(encoding="utf-8"))
