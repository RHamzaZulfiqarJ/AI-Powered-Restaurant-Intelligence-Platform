"""Shared pytest configuration."""

from __future__ import annotations

import sys
from pathlib import Path


def pytest_report_header() -> list[str]:
    # Makes a wrong interpreter (e.g. system Python instead of yolo26) obvious in every run.
    return [f"interpreter: {sys.executable}", f"environment: {Path(sys.prefix).name}"]
