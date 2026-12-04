"""Table, seat and zone mapping per camera (Module 2.1)."""

from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.io import find_layout, layout_path, load_layout, save_layout
from restaurant_ai.table_mapping.model import (
    CameraLayout,
    ReferenceFrame,
    Seat,
    SeatType,
    Table,
    Zone,
    ZoneKind,
)

__all__ = [
    "CameraLayout",
    "Polygon",
    "ReferenceFrame",
    "Seat",
    "SeatType",
    "Table",
    "Zone",
    "ZoneKind",
    "find_layout",
    "layout_path",
    "load_layout",
    "save_layout",
]
