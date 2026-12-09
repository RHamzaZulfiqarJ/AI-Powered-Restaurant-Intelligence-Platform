"""Layouts set by the ASP.NET Core server (Module 3.10, command ``set_layout_override``).

Kept apart from the hand-drawn files of ``config/layouts/`` (deployment settings, in
git): an override is runtime data in ``data/layout_overrides/<camera_id>.json``
(git-ignored). It is used instead of the hand-drawn or automatic layout until the
server clears it, also after a restart.
"""

from __future__ import annotations

from pathlib import Path

from restaurant_ai.core.paths import data_dir
from restaurant_ai.table_mapping.io import load_layout, save_layout
from restaurant_ai.table_mapping.model import CameraLayout


def override_path(camera_id: str, root: Path | None = None) -> Path:
    return (root or data_dir() / "layout_overrides") / f"{camera_id}.json"


def load_override(camera_id: str, root: Path | None = None) -> CameraLayout | None:
    path = override_path(camera_id, root)
    if not path.is_file():
        return None
    layout = load_layout(path)
    if layout.camera_id != camera_id:
        raise ValueError(f"{path} declares camera_id {layout.camera_id!r}, expected {camera_id!r}")
    return layout


def save_override(layout: CameraLayout, root: Path | None = None) -> Path:
    path = override_path(layout.camera_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    save_layout(path, layout)
    return path


def clear_override(camera_id: str, root: Path | None = None) -> bool:
    """Remove the override; True if there was one."""
    path = override_path(camera_id, root)
    if not path.is_file():
        return False
    path.unlink()
    return True


def has_override(camera_id: str, root: Path | None = None) -> bool:
    return override_path(camera_id, root).is_file()
