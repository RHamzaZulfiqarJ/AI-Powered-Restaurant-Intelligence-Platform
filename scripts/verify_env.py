"""Thin wrapper so the check can run before the package is installed in editable mode."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from restaurant_ai.core.environment import main

if __name__ == "__main__":
    raise SystemExit(main())
