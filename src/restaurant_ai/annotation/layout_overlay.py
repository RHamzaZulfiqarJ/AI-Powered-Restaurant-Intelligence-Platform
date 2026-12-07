"""Draw a camera layout (tables, seats, tabletops, zones) on a frame."""

from __future__ import annotations

from collections.abc import Mapping

import cv2
import numpy as np

from restaurant_ai.annotation.draw import AnnotationStyle, Color
from restaurant_ai.camera.types import Image
from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.model import CameraLayout, SeatType, ZoneKind

ZONE_COLORS: dict[ZoneKind, Color] = {
    ZoneKind.STAFF_ONLY: (60, 60, 220),
    ZoneKind.WALKWAY: (0, 200, 230),
    ZoneKind.IGNORE: (140, 140, 140),
}
SEAT_COLORS: dict[SeatType, Color] = {
    SeatType.CHAIR: (230, 160, 40),
    SeatType.BOOTH: (200, 90, 200),
    SeatType.STOOL: (60, 200, 230),
    SeatType.SOFA: (180, 120, 255),
    SeatType.HIGH_CHAIR: (120, 230, 120),
}
TABLE_COLOR: Color = (255, 255, 255)
TABLETOP_COLOR: Color = (200, 200, 200)


def _fill(image: Image, poly: Polygon, color: Color, alpha: float) -> None:
    h, w = image.shape[:2]
    pts = poly.to_pixels(w, h)
    x, y, bw, bh = cv2.boundingRect(pts)
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + bw + 1), min(h, y + bh + 1)
    if x1 <= x0 or y1 <= y0:
        return
    roi = image[y0:y1, x0:x1]
    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.fillPoly(mask, [pts - (x0, y0)], 255)
    tinted = (roi * (1 - alpha) + np.array(color) * alpha).astype(np.uint8)
    roi[mask > 0] = tinted[mask > 0]


def _outline(image: Image, poly: Polygon, color: Color, thickness: int) -> None:
    h, w = image.shape[:2]
    cv2.polylines(image, [poly.to_pixels(w, h)], True, color, thickness, cv2.LINE_AA)


def _label(image: Image, text: str, poly: Polygon, color: Color, scale: float) -> None:
    h, w = image.shape[:2]
    cx, cy = poly.centroid
    font_scale = 0.6 * scale
    thick = max(1, round(1.5 * scale))
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thick)
    org = (int(cx * w - tw / 2), int(cy * h + th / 2))
    cv2.putText(
        image, text, org, cv2.FONT_HERSHEY_SIMPLEX, font_scale, (0, 0, 0), thick + 2, cv2.LINE_AA
    )
    cv2.putText(image, text, org, cv2.FONT_HERSHEY_SIMPLEX, font_scale, color, thick, cv2.LINE_AA)


def draw_layout(
    image: Image,
    layout: CameraLayout,
    *,
    seat_colors: Mapping[str, Color] | None = None,
    show_labels: bool = True,
    table_colors: Mapping[str, Color] | None = None,
    table_text: Mapping[str, str] | None = None,
) -> None:
    """Draw ``layout`` **in place**. ``seat_colors`` overrides colours per seat id
    (occupied seats); ``table_colors`` / ``table_text`` override a table's outline
    colour and label (table states)."""
    scale = AnnotationStyle.scale_for(image)
    thick = max(1, round(2 * scale))
    for zone in layout.zones:
        color = ZONE_COLORS[zone.kind]
        _fill(image, zone.polygon, color, 0.25)
        _outline(image, zone.polygon, color, thick)
        if show_labels:
            _label(image, zone.label or zone.kind.value, zone.polygon, color, scale)
    for table in layout.tables:
        table_color = (table_colors or {}).get(table.id, TABLE_COLOR)
        _outline(image, table.polygon, table_color, thick)
        if table.tabletop is not None:
            _outline(image, table.tabletop, TABLETOP_COLOR, max(1, thick // 2))
        for seat in table.seats:
            color = (seat_colors or {}).get(seat.id, SEAT_COLORS[seat.type])
            _fill(image, seat.polygon, color, 0.3)
            _outline(image, seat.polygon, color, max(1, thick // 2))
            if show_labels:
                _label(image, seat.id, seat.polygon, color, scale * 0.8)
        if show_labels:
            default = f"{table.label or table.id} ({table.effective_capacity})"
            text = (table_text or {}).get(table.id, default)
            _label(image, text, table.polygon, table_color, scale)
