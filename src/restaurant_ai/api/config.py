"""API settings (``config/api.json``, Module 3.3)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir


class ApiConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    host: str = Field(
        default="127.0.0.1",
        description="Bind address. 127.0.0.1 = this machine only; 0.0.0.0 = the local "
        "network (no authentication in the MVP: never expose it to the internet)",
    )
    port: int = Field(default=8000, ge=1, le=65535)
    start_pipeline: bool = Field(
        default=True, description="Start the camera services with the API (False: history only)"
    )
    auto_layout_only: bool = Field(
        default=False,
        description="Ignore hand-drawn layouts: every camera discovers its tables (testing)",
    )
    cameras: tuple[str, ...] | None = Field(
        default=None, description="Cameras to run; None = all enabled in config/cameras.json"
    )
    default_limit: int = Field(default=500, ge=1, description="History rows per request")
    max_limit: int = Field(default=5000, ge=1, description="Upper bound for ?limit=")
    notes: str = ""


def load_api_config(path: Path | None = None) -> ApiConfig:
    path = path or config_dir() / "api.json"
    return ApiConfig.model_validate_json(path.read_text(encoding="utf-8"))
