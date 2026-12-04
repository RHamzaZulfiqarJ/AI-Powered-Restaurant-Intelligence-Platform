"""Polygons in **normalised image coordinates** (x, y in [0, 1]).

Layouts are drawn once on a reference frame but used on whatever stream the camera
delivers (main stream 1080p, substream 720p, a re-encoded recording). Normalised
coordinates make a layout independent of resolution; pixel conversion happens at
the point of use.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

import numpy as np
import numpy.typing as npt
from shapely.geometry import Point
from shapely.geometry import Polygon as ShapelyPolygon

NormPoint = tuple[float, float]

#: Smallest polygon accepted (fraction of the image). 0.00002 is about 6 x 6 px at 1080p.
MIN_AREA = 2e-5


class Polygon:
    """Immutable simple polygon with validation and fast point tests."""

    def __init__(self, points: Sequence[Sequence[float]]) -> None:
        if any(len(p) != 2 for p in points):
            raise ValueError("polygon points must be (x, y) pairs")
        pts = tuple((float(p[0]), float(p[1])) for p in points)
        if len(pts) < 3:
            raise ValueError(f"polygon needs at least 3 points, got {len(pts)}")
        if any(not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0) for x, y in pts):
            raise ValueError("polygon points must be normalised to [0, 1]")
        shape = ShapelyPolygon(pts)
        if not shape.is_valid:
            raise ValueError("polygon is self-intersecting or degenerate")
        if shape.area < MIN_AREA:
            raise ValueError(f"polygon area {shape.area:.2e} is below the minimum {MIN_AREA:.0e}")
        self.points: tuple[NormPoint, ...] = pts

    @cached_property
    def shape(self) -> ShapelyPolygon:
        return ShapelyPolygon(self.points)

    @property
    def area(self) -> float:
        return float(self.shape.area)

    @property
    def centroid(self) -> NormPoint:
        c = self.shape.centroid
        return (float(c.x), float(c.y))

    def contains(self, x: float, y: float) -> bool:
        """Point-in-polygon test (boundary counts as inside)."""
        return bool(self.shape.covers(Point(x, y)))

    def distance(self, x: float, y: float) -> float:
        """Distance from a point to the polygon (0 inside), in normalised units."""
        return float(self.shape.distance(Point(x, y)))

    def distance_to(self, other: Polygon) -> float:
        """Smallest distance between the two polygons (0 if they touch or overlap)."""
        return float(self.shape.distance(other.shape))

    def overlap_fraction(self, other: Polygon) -> float:
        """Intersection area as a fraction of the **smaller** polygon."""
        inter = float(self.shape.intersection(other.shape).area)
        return inter / min(self.area, other.area)

    def to_pixels(self, width: int, height: int) -> npt.NDArray[np.int32]:
        """(N, 2) int32 pixel coordinates for OpenCV drawing."""
        arr = np.asarray(self.points, dtype=np.float64) * (width, height)
        return np.round(arr).astype(np.int32)

    def as_list(self) -> list[list[float]]:
        return [[round(x, 5), round(y, 5)] for x, y in self.points]

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Polygon) and self.points == other.points

    def __hash__(self) -> int:
        return hash(self.points)

    def __repr__(self) -> str:
        return f"Polygon({len(self.points)} points, area={self.area:.4f})"
