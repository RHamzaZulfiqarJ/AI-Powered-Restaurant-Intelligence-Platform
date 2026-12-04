"""Loading and saving camera layouts (``config/layouts/<camera_id>.json``)."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from restaurant_ai.core.files import atomic_write_text
from restaurant_ai.core.paths import config_dir
from restaurant_ai.table_mapping.model import CameraLayout

logger = logging.getLogger(__name__)


def layouts_dir() -> Path:
    return config_dir() / "layouts"


def layout_path(camera_id: str) -> Path:
    return layouts_dir() / f"{camera_id}.json"


def load_layout(path: Path) -> CameraLayout:
    """Load and validate a layout; plausibility warnings are logged, not raised."""
    layout = CameraLayout.model_validate_json(path.read_text(encoding="utf-8"))
    for warning in layout.warnings():
        logger.warning("Layout %s: %s", path.name, warning)
    return layout


def find_layout(camera_id: str) -> CameraLayout | None:
    """The layout for ``camera_id``, or ``None`` if the camera has not been mapped."""
    path = layout_path(camera_id)
    if not path.is_file():
        return None
    layout = load_layout(path)
    if layout.camera_id != camera_id:
        raise ValueError(f"{path} declares camera_id {layout.camera_id!r}, expected {camera_id!r}")
    return layout


_POINT = re.compile(r"\[\s+(-?[0-9.eE+-]+),\s+(-?[0-9.eE+-]+)\s+\]")


def save_layout(path: Path, layout: CameraLayout) -> None:
    """Write a layout atomically; each [x, y] point on one line for readable diffs."""
    data = layout.model_dump(mode="json", exclude_none=True)
    text = _POINT.sub(r"[\1, \2]", json.dumps(data, indent=2))
    atomic_write_text(path, text + "\n")


def layout_json_schema() -> dict[str, object]:
    """JSON Schema of the layout file (published in ``config/schemas/``)."""
    return CameraLayout.model_json_schema(mode="validation")
