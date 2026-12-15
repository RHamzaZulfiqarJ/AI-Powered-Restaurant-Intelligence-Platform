"""Runtime service settings (``config/service.json``, Module 3.2)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from restaurant_ai.core.paths import config_dir, project_root


class ServiceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(ge=1)
    database: str = Field(
        default="data/db/history.sqlite",
        description="History database, absolute or relative to the project root",
    )
    resume: bool = Field(default=True, description="Resume from the latest snapshot on start")
    live_frames: bool = Field(
        default=True, description="Keep an annotated, anonymised JPEG of the latest frame"
    )
    render_without_viewers: bool = Field(
        default=False,
        description="Render live frames even when nobody watches (costs 140-240 ms CPU each)",
    )
    live_demand_s: float = Field(
        default=10.0, gt=0, description="A snapshot request keeps frames coming this long"
    )
    max_viewers: int = Field(default=8, ge=1, description="Simultaneous live streams per camera")
    jpeg_quality: int = Field(default=80, ge=30, le=100)
    stream_max_width: int = Field(default=1280, ge=320, le=3840)
    draw_at_stream_size: bool = Field(
        default=True,
        description="Shrink to stream_max_width before blurring faces and drawing (4.1)",
    )
    full_cpu_speed: bool = Field(
        default=True,
        description="Opt out of Windows power throttling (efficiency cores when the window "
        "is not active); made every CPU step ~3x slower part of the time (4.1)",
    )
    thread_switch_ms: float | None = Field(
        default=0.5,
        gt=0,
        le=100,
        description="Python thread switch interval (default 5 ms); short keeps the live "
        "picture and camera reader from waiting on the processor (4.1). null = Python default",
    )
    health_interval_s: float = Field(
        default=10.0, gt=0, description="Camera health written to the database"
    )
    metrics_interval_s: float = Field(
        default=300.0, gt=0, description="Hourly metrics of the current and previous hour"
    )
    check_interval_s: float = Field(
        default=300.0, gt=0, description="Automatic consistency checks (decision 2026-12-07)"
    )
    retention_days: int = Field(default=365, ge=1, description="Plan D-07: events 12 months")
    min_fps_ratio: float = Field(
        default=0.8, gt=0, le=1, description="Warn when processing falls below this x target"
    )
    warmup_s: float = Field(default=60.0, ge=0, description="No rate warnings before this")
    no_frame_tick_s: float = Field(
        default=1.0, gt=0, description="Without frames, advance the table timers this often"
    )
    max_backlog: int = Field(default=1000, ge=1, description="Warn above this many queued writes")
    shutdown_timeout_s: float = Field(default=30.0, gt=0)
    memory_sample_s: float = Field(default=60.0, gt=0, description="Memory-growth watch sample")
    memory_warmup_s: float = Field(
        default=1800.0, ge=0, description="Not sampled: models, pools and buffers fill up"
    )
    memory_window_s: float = Field(
        default=21_600.0, gt=0, description="Trend window (6 h): a leak shows over hours"
    )
    memory_min_span_s: float = Field(
        default=7200.0, gt=0, description="No trend verdict before the samples span this"
    )
    memory_max_slope_mb_per_h: float = Field(
        default=20.0, gt=0, description="Warn above this growth (same as the soak criterion)"
    )
    memory_limit_mb: float | None = Field(
        default=None, gt=0, description="Optional absolute ceiling (error); machine dependent"
    )
    notes: str = ""

    def database_path(self) -> Path:
        path = Path(self.database)
        return path if path.is_absolute() else project_root() / path


def load_service_config(path: Path | None = None) -> ServiceConfig:
    path = path or config_dir() / "service.json"
    return ServiceConfig.model_validate_json(path.read_text(encoding="utf-8"))
