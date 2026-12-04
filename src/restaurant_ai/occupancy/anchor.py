"""Where a person "is" on the floor plan: the anchor point (plan section 7, I-02).

Primary anchor: the **midpoint of the visible hips** (one hip if only one is
visible). A seated person's hips are on the seat; a standing person's hips are
above their feet. Fallback when no hip is visible (hidden by a table, cut off by
the frame): a point ``box_fraction`` down the box, the anchor the stock layouts were
verified with in Module 2.1. Which anchor was used is recorded, so seat matching
(Module 2.6) can treat the fallback with more tolerance.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from restaurant_ai.detection.types import CocoKeypoint, Detection

HIPS = (CocoKeypoint.LEFT_HIP, CocoKeypoint.RIGHT_HIP)
BOX_FRACTION = 0.6


class AnchorSource(StrEnum):
    HIPS = "hips"
    BOX = "box"


@dataclass(frozen=True, slots=True)
class Anchor:
    x: float  # pixels
    y: float
    source: AnchorSource

    def normalised(self, width: int, height: int) -> tuple[float, float]:
        if width <= 0 or height <= 0:
            raise ValueError(f"invalid image size {width}x{height}")
        return self.x / width, self.y / height


def anchor_point(
    det: Detection, keypoint_confidence: float = 0.5, box_fraction: float = BOX_FRACTION
) -> Anchor:
    kp = det.keypoints
    if kp is not None:
        visible = [k for k in HIPS if kp.confidence[k] >= keypoint_confidence]
        if visible:
            x, y = np.mean(kp.xy[visible], axis=0)
            return Anchor(float(x), float(y), AnchorSource.HIPS)
    return box_anchor(det, box_fraction)


def box_anchor(det: Detection, box_fraction: float = BOX_FRACTION) -> Anchor:
    """The fallback anchor: ``box_fraction`` down the box, horizontally centred."""
    b = det.box
    return Anchor((b.x1 + b.x2) / 2, b.y1 + box_fraction * b.height, AnchorSource.BOX)
