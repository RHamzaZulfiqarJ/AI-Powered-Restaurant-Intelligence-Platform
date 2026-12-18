"""Automatic has-food / empty labels for plates in public datasets (Module 4.2, Step A).

Public detection datasets box plates and food separately; none says whether a plate
is empty. The label is derived from the boxes, so no manual labelling is needed:

* **Has food**: a food box lies on the plate. Either most of the food box is inside
  the plate box and its centre is on the plate (a portion on a plate), or the food
  box covers most of the plate (a pizza larger than its plate).
* **Empty**: no food box touches the plate.
* **Ambiguous**: a food box only partly overlaps the plate (food next to or
  overhanging it), or a plate with no food carries a drink or cup (a cup on a
  saucer, tea in a bowl: neither a meal nor clearly empty); such plates are left
  out of training.

How far an "empty" label can be trusted depends on how completely food was boxed
in the image (:class:`EmptyEvidence`); the census reports every tier so the tier
used for training is chosen from evidence, not assumed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True)
class Box:
    """Axis-aligned box; any unit, as long as one image uses one unit."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)

    @property
    def centre(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    def intersection(self, other: Box) -> float:
        w = min(self.x1, other.x1) - max(self.x0, other.x0)
        h = min(self.y1, other.y1) - max(self.y0, other.y0)
        return w * h if w > 0 and h > 0 else 0.0

    def contains_point(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1


class PlateLabel(StrEnum):
    HAS_FOOD = "has_food"
    EMPTY = "empty"
    AMBIGUOUS = "ambiguous"


class EmptyEvidence(StrEnum):
    """How strongly the image supports "no food on this plate".

    * ``verified``: annotators confirmed the image contains no food at all.
    * ``food_boxed``: food is boxed elsewhere in the image (annotators were boxing
      food here), none on this plate.
    * ``none``: nothing is known about food in this image.
    """

    VERIFIED = "verified"
    FOOD_BOXED = "food_boxed"
    NONE = "none"


def _on_plate(plate: Box, item: Box, min_inside: float) -> bool:
    inter = plate.intersection(item)
    inside = inter / item.area if item.area > 0 else 0.0
    return inside >= min_inside and plate.contains_point(*item.centre)


def label_plate(
    plate: Box,
    foods: Sequence[Box],
    drinks: Sequence[Box] = (),
    *,
    min_food_inside: float = 0.5,
    min_plate_covered: float = 0.5,
) -> PlateLabel:
    """Has food, empty or ambiguous, from the food and drink boxes of the same image."""
    if plate.area <= 0:
        return PlateLabel.AMBIGUOUS
    touched = False
    for food in foods:
        inter = plate.intersection(food)
        if inter <= 0:
            continue
        touched = True
        if _on_plate(plate, food, min_food_inside) or inter / plate.area >= min_plate_covered:
            return PlateLabel.HAS_FOOD
    if touched or any(_on_plate(plate, d, min_food_inside) for d in drinks):
        return PlateLabel.AMBIGUOUS
    return PlateLabel.EMPTY


def empty_evidence(*, food_verified_absent: bool, food_boxes_in_image: int) -> EmptyEvidence:
    """Evidence tier for an empty plate."""
    if food_verified_absent:
        return EmptyEvidence.VERIFIED
    if food_boxes_in_image > 0:
        return EmptyEvidence.FOOD_BOXED
    return EmptyEvidence.NONE
