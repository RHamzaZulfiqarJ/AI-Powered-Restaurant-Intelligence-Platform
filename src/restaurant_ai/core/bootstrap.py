"""Process start-up: one call that every entry point (service, CLI, notebook) makes."""

from __future__ import annotations

import logging

from restaurant_ai.core.logging_setup import setup_logging
from restaurant_ai.core.performance import apply_cpu_affinity
from restaurant_ai.core.settings import RuntimeSettings, get_settings

logger = logging.getLogger(__name__)


def _quiet_opencv(*, debug: bool) -> None:
    """OpenCV's native warnings go straight to stderr, bypassing our logging; limit them.

    Connection failures are still reported through our own logs (CameraReader).
    """
    import cv2

    level = cv2.utils.logging.LOG_LEVEL_WARNING if debug else cv2.utils.logging.LOG_LEVEL_ERROR
    cv2.utils.logging.setLogLevel(level)


def init_process(
    settings: RuntimeSettings | None = None, *, log_file_name: str | None = None
) -> RuntimeSettings:
    """Configure logging and CPU affinity. Returns the settings used."""
    settings = settings or get_settings()
    if log_file_name:
        setup_logging(settings, log_file_name=log_file_name)
    else:
        setup_logging(settings)
    apply_cpu_affinity(settings.cpu_affinity)
    _quiet_opencv(debug=settings.log_level.value == "DEBUG")
    logger.info("Process initialised (env=%s)", settings.env.value)
    return settings
