"""Runtime settings sourced from environment variables and the optional ``.env`` file.

Only deployment-level values live here (environment name, log level, secrets).
Domain configuration (tables, thresholds, timers) lives in versioned JSON files
under ``config/`` and is loaded by the modules that own it.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from restaurant_ai.core.paths import project_root


class Environment(StrEnum):
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class RuntimeSettings(BaseSettings):
    """Deployment settings. Every field can be overridden with an ``RAI_*`` variable."""

    model_config = SettingsConfigDict(
        env_prefix="RAI_",
        env_file=str(project_root() / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Environment = Environment.DEVELOPMENT
    log_level: LogLevel = LogLevel.INFO
    log_json: bool = Field(
        default=False,
        description="Emit JSON log lines (recommended in production for log shipping).",
    )
    log_to_file: bool = True
    log_max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    log_backup_count: int = Field(default=10, ge=0)
    cpu_affinity: str | None = Field(
        default=None,
        description=(
            "CPUs to pin the inference process to, e.g. '0-15' (performance cores on hybrid "
            "Intel CPUs). Empty = OS default. See restaurant_ai.core.performance."
        ),
    )

    @property
    def is_production(self) -> bool:
        return self.env is Environment.PRODUCTION


@lru_cache(maxsize=1)
def get_settings() -> RuntimeSettings:
    """Return the process-wide settings instance (cached)."""
    return RuntimeSettings()
