"""Bridge settings (``config/bridge.json``, Module 3.9). The pipeline key is a secret:
it is read from ``RAI_SERVER_KEY`` (environment or ``.env``), never from this file."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from restaurant_ai.core.paths import config_dir

KEY_ENV = "RAI_SERVER_KEY"


class BridgeConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    enabled: bool = Field(default=False, description="Send to the ASP.NET Core server")
    server_url: str | None = Field(
        default=None, description="Base URL of the server, e.g. https://restaurant-server:5001"
    )
    pipeline_id: str = Field(default="restaurant-01", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    batch_size: int = Field(default=100, ge=1, le=500)
    poll_interval_s: float = Field(default=1.0, gt=0, description="How often new events are read")
    max_backoff_s: float = Field(default=60.0, gt=0)
    refused_retry_s: float = Field(
        default=60.0, gt=0, description="After 400/401/409: wait this long before trying again"
    )
    live_interval_s: float = Field(default=0.2, gt=0, description="How often live state is checked")
    heartbeat_s: float = Field(default=5.0, gt=0)
    link_max_backoff_s: float = Field(default=30.0, gt=0)
    prune_every: int = Field(
        default=20, ge=1, description="Forget confirmed changes after this many batches"
    )
    notes: str = ""

    @model_validator(mode="after")
    def _url_when_enabled(self) -> BridgeConfig:
        if self.enabled and not self.server_url:
            raise ValueError("bridge enabled but server_url is not set")
        if self.server_url and not self.server_url.startswith(("http://", "https://")):
            raise ValueError("server_url must start with http:// or https://")
        return self


def load_bridge_config(path: Path | None = None) -> BridgeConfig:
    path = path or config_dir() / "bridge.json"
    if not path.exists():
        return BridgeConfig(version=1)
    return BridgeConfig.model_validate_json(path.read_text(encoding="utf-8"))
