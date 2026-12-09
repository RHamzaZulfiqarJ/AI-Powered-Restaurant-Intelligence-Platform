"""What the API reads from: configuration, layouts, running services, the database."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from restaurant_ai.api.config import ApiConfig
from restaurant_ai.api.errors import ApiError, not_found
from restaurant_ai.camera.config import CameraConfig, CamerasConfig
from restaurant_ai.database import Repository
from restaurant_ai.database.connection import connect_readonly
from restaurant_ai.pipeline.live import FrameBuffer
from restaurant_ai.pipeline.service import LiveState
from restaurant_ai.table_mapping.model import CameraLayout


class ServiceLike(Protocol):
    """The part of ``CameraService`` the API uses (thread-safe snapshots only)."""

    @property
    def camera_id(self) -> str: ...

    def health(self) -> dict[str, Any]: ...

    def live_state(self) -> LiveState | None: ...

    @property
    def frames(self) -> FrameBuffer: ...

    @property
    def max_viewers(self) -> int: ...

    @property
    def layout(self) -> CameraLayout | None: ...


@dataclass
class ApiContext:
    config: ApiConfig
    cameras: CamerasConfig
    layouts: dict[str, CameraLayout]
    db_path: Path
    services: dict[str, ServiceLike] = field(default_factory=dict)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # camera -> (layout, its content hash): hashed once per layout, not per message
    _hashes: dict[str, tuple[CameraLayout, str]] = field(default_factory=dict, repr=False)

    def layout_hash(self, camera_id: str, layout: CameraLayout | None = None) -> str | None:
        """Content hash of ``layout`` (default: the layout in use), computed once per
        layout object."""
        layout = layout if layout is not None else self.current_layout(camera_id)
        if layout is None:
            return None
        cached = self._hashes.get(camera_id)
        if cached is None or cached[0] is not layout:
            cached = (layout, layout.content_hash())
            self._hashes[camera_id] = cached
        return cached[1]

    def camera(self, camera_id: str) -> CameraConfig:
        for c in self.cameras.cameras:
            if c.camera_id == camera_id:
                return c
        raise not_found("camera_not_found", f"No camera {camera_id!r} in config/cameras.json")

    def current_layout(self, camera_id: str) -> CameraLayout | None:
        """The layout in use: the running service's (hand-drawn, or the current
        automatic one, which changes while it runs), else the hand-drawn file."""
        service = self.services.get(camera_id)
        live = service.layout if service is not None else None
        return live or self.layouts.get(camera_id)

    def layout(self, camera_id: str) -> CameraLayout:
        self.camera(camera_id)
        layout = self.current_layout(camera_id)
        if layout is None:
            raise not_found("layout_not_found", f"Camera {camera_id!r} has no table layout yet")
        return layout

    def camera_ids(self, camera_id: str | None) -> list[str]:
        """The requested camera (validated) or every configured camera."""
        if camera_id is not None:
            return [self.camera(camera_id).camera_id]
        return [c.camera_id for c in self.cameras.cameras]

    def find_table(self, table_id: str, camera_id: str | None) -> str:
        """The camera that has ``table_id``; table ids are unique per camera only."""
        owners = [
            cid
            for cid in self.camera_ids(camera_id)
            if (layout := self.current_layout(cid)) is not None
            and any(t.id == table_id for t in layout.tables)
        ]
        if not owners:
            where = f" on camera {camera_id!r}" if camera_id else ""
            raise not_found("table_not_found", f"No table {table_id!r}{where}")
        if len(owners) > 1:
            raise ApiError(
                400,
                "ambiguous_table",
                f"Table {table_id!r} exists on several cameras; add ?camera_id=",
                {"cameras": owners},
            )
        return owners[0]

    def open_repository(self) -> Iterator[Repository]:
        try:
            conn = connect_readonly(self.db_path)
        except FileNotFoundError:
            raise ApiError(
                503,
                "database_unavailable",
                "No history database yet: it is created when the pipeline first runs",
            ) from None
        repo = Repository(conn)
        try:
            yield repo
        finally:
            repo.close()
