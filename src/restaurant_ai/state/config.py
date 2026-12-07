"""Table state machine parameters (``config/table_states.json``, plan section 7).

All durations are seconds. The plan's initial defaults are kept; they are meant to be
calibrated on restaurant footage (stock clips are 10 to 15 s long).
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir
from restaurant_ai.state.locked_count import LockedCountConfig


class StateTimers(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    t_enter: float = Field(default=20.0, ge=0, description="Seated presence to confirm Occupied")
    t_absent: float = Field(default=30.0, ge=0, description="No seated person before Away")
    t_away_grace: float = Field(
        default=300.0, ge=0, description="Max time Away (from when the table emptied)"
    )
    t_clean_confirm: float = Field(
        default=30.0, ge=0, description="Tabletop clear to confirm Empty after Needs Cleaning"
    )
    t_unknown: float = Field(default=10.0, gt=0, description="No observations before Unknown")
    t_verify: float = Field(default=60.0, ge=0, description="Conflict before Needs Verification")
    evidence_window: float = Field(
        default=5.0, gt=0, description="Seconds of observations summarised per decision"
    )
    presence_ratio: float = Field(
        default=0.3, gt=0, le=1, description="Share of frames with someone seated = present"
    )
    clean_without_tabletop: bool = Field(
        default=True,
        description="When Away expires and the tabletop is not observed: Empty (True) or "
        "Needs Cleaning (False)",
    )

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.t_away_grace < self.t_absent:
            raise ValueError("t_away_grace must be >= t_absent")
        return self

    def scaled(self, factor: float) -> StateTimers:
        """All durations multiplied by ``factor`` (replays of short clips)."""
        if factor <= 0:
            raise ValueError("factor must be > 0")
        names = ("t_enter", "t_absent", "t_away_grace", "t_clean_confirm", "t_unknown", "t_verify")
        return self.model_copy(update={n: getattr(self, n) * factor for n in names})


class TableStatesConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1, le=1)
    default: StateTimers = StateTimers()
    per_camera: dict[str, StateTimers] = Field(default_factory=dict)
    locked_count: LockedCountConfig = LockedCountConfig()
    notes: str = ""

    def for_camera(self, camera_id: str) -> StateTimers:
        return self.per_camera.get(camera_id, self.default)


def load_table_states_config(path: Path | None = None) -> TableStatesConfig:
    path = path or config_dir() / "table_states.json"
    return TableStatesConfig.model_validate_json(path.read_text(encoding="utf-8"))
