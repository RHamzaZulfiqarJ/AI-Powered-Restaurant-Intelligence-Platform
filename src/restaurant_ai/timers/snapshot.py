"""Camera state snapshots for restart recovery (Module 2.10, I-12, risk MR-08).

Written atomically every ``interval`` seconds (plan: 30 s): per table the state
machine (2.7) and locked count (2.8), the open sessions, and the tabletop settings
learned in 2.9. On start the snapshot is restored if it belongs to the same camera
and the same layout (content hash); otherwise the camera starts fresh.

Reconciling: the time between the snapshot and the first new observation was not
observed. Each restored table shows *Unknown* from its last observation until it is
seen again; the gap counts as unobserved time, never as empty time, and an Occupied
table must be seen empty afresh before it becomes Away.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from restaurant_ai.core.files import atomic_write_text

SNAPSHOT_VERSION = 1


def build_snapshot(
    *,
    camera_id: str,
    layout_hash: str,
    taken_at: datetime,
    tables: dict[str, Any],
    sessions: dict[str, Any],
    tabletop_baselines: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    """The snapshot as a JSON-ready dict (stored in a file, or in the database: 3.1)."""
    return {
        "version": SNAPSHOT_VERSION,
        "camera_id": camera_id,
        "layout_hash": layout_hash,
        "taken_at": taken_at.isoformat(),
        "tables": tables,
        "sessions": sessions,
        "tabletop_baselines": tabletop_baselines or {},
    }


def usable_snapshot(data: object, *, camera_id: str, layout_hash: str) -> dict[str, Any] | None:
    """``data`` if it is a snapshot of this version, camera and layout, else ``None``."""
    if (
        not isinstance(data, dict)
        or data.get("version") != SNAPSHOT_VERSION
        or data.get("camera_id") != camera_id
        or data.get("layout_hash") != layout_hash
    ):
        return None
    return data


def save_snapshot(
    path: Path,
    *,
    camera_id: str,
    layout_hash: str,
    taken_at: datetime,
    tables: dict[str, Any],
    sessions: dict[str, Any],
    tabletop_baselines: dict[str, dict[str, int]] | None = None,
) -> None:
    data = build_snapshot(
        camera_id=camera_id, layout_hash=layout_hash, taken_at=taken_at, tables=tables,
        sessions=sessions, tabletop_baselines=tabletop_baselines,
    )  # fmt: skip
    atomic_write_text(path, json.dumps(data, indent=1) + "\n")


def load_snapshot(path: Path, *, camera_id: str, layout_hash: str) -> dict[str, Any] | None:
    """The snapshot, or ``None`` if missing, unreadable or for another camera / layout."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return usable_snapshot(data, camera_id=camera_id, layout_hash=layout_hash)
