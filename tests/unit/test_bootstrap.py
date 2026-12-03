from __future__ import annotations

import logging
from collections.abc import Iterator

import cv2
import pytest

from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.settings import LogLevel, RuntimeSettings


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    cv_level = cv2.utils.logging.getLogLevel()
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)
    cv2.utils.logging.setLogLevel(cv_level)


def test_init_process_configures_logging_and_opencv() -> None:
    settings = RuntimeSettings(_env_file=None, log_to_file=False, cpu_affinity=None)
    assert init_process(settings) is settings
    assert logging.getLogger().level == logging.INFO
    assert cv2.utils.logging.getLogLevel() == cv2.utils.logging.LOG_LEVEL_ERROR


def test_debug_keeps_opencv_warnings() -> None:
    settings = RuntimeSettings(
        _env_file=None, log_to_file=False, cpu_affinity=None, log_level=LogLevel.DEBUG
    )
    init_process(settings)
    assert cv2.utils.logging.getLogLevel() == cv2.utils.logging.LOG_LEVEL_WARNING
