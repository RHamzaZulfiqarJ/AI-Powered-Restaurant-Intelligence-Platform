"""Central logging configuration.

Call :func:`setup_logging` once at process start (service entry point, CLI,
notebook). Library modules only ever do ``logger = logging.getLogger(__name__)``.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from restaurant_ai.core.paths import logs_dir
from restaurant_ai.core.settings import RuntimeSettings, get_settings

_TEXT_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; extra ``logger.info(..., extra={...})`` fields are kept."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def setup_logging(
    settings: RuntimeSettings | None = None,
    *,
    log_file_name: str = "restaurant_ai.log",
    log_directory: Path | None = None,
) -> None:
    """Configure the root logger (idempotent: existing handlers are replaced)."""
    settings = settings or get_settings()
    formatter: logging.Formatter = (
        JsonFormatter() if settings.log_json else logging.Formatter(_TEXT_FORMAT)
    )

    handlers: list[logging.Handler] = []
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    handlers.append(console)

    if settings.log_to_file:
        directory = log_directory or logs_dir()
        directory.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            directory / log_file_name,
            maxBytes=settings.log_max_bytes,
            backupCount=settings.log_backup_count,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(settings.log_level.value)

    # Third-party libraries are noisy at INFO; keep them at WARNING unless debugging.
    if settings.log_level.value != "DEBUG":
        # httpx logs every request at INFO: one line per bridge batch (Module 3.9)
        for noisy in ("ultralytics", "urllib3", "matplotlib", "PIL", "httpx", "httpcore"):
            logging.getLogger(noisy).setLevel(logging.WARNING)

    logging.captureWarnings(True)
