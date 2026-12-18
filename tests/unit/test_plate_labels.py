"""Automatic has-food / empty plate labels (Module 4.2, Step A)."""

from __future__ import annotations

from restaurant_ai.plates import Box, EmptyEvidence, PlateLabel, empty_evidence, label_plate

PLATE = Box(0.0, 0.0, 10.0, 10.0)


def test_no_food_boxes_is_empty() -> None:
    assert label_plate(PLATE, []) is PlateLabel.EMPTY


def test_food_elsewhere_in_image_is_empty() -> None:
    assert label_plate(PLATE, [Box(20, 20, 30, 30)]) is PlateLabel.EMPTY


def test_portion_on_plate_has_food() -> None:
    assert label_plate(PLATE, [Box(2, 2, 6, 6)]) is PlateLabel.HAS_FOOD


def test_food_larger_than_plate_has_food() -> None:
    # A pizza box covering the whole plate: little of the pizza is "inside" the plate
    assert label_plate(PLATE, [Box(-10, -10, 20, 20)]) is PlateLabel.HAS_FOOD


def test_food_overhanging_the_edge_is_ambiguous() -> None:
    # Food next to the plate, touching its edge: neither on it nor clearly off it
    assert label_plate(PLATE, [Box(8, 8, 18, 18)]) is PlateLabel.AMBIGUOUS


def test_mostly_inside_but_centre_off_plate_is_ambiguous() -> None:
    # 45 % of the food is on the plate (>= 0.4) and it covers half the plate (< 0.6),
    # but its centre is off the plate
    food = Box(5, 0, 16, 10)
    assert (
        label_plate(PLATE, [food], min_food_inside=0.4, min_plate_covered=0.6)
        is PlateLabel.AMBIGUOUS
    )


def test_one_food_on_plate_wins_over_an_overhanging_one() -> None:
    assert label_plate(PLATE, [Box(8, 8, 18, 18), Box(3, 3, 5, 5)]) is PlateLabel.HAS_FOOD


def test_degenerate_plate_is_ambiguous() -> None:
    assert label_plate(Box(1, 1, 1, 5), []) is PlateLabel.AMBIGUOUS


def test_cup_on_empty_plate_is_ambiguous() -> None:
    # A coffee cup on a saucer, or tea in a bowl: not a meal, not clearly empty
    assert label_plate(PLATE, [], [Box(3, 3, 7, 7)]) is PlateLabel.AMBIGUOUS


def test_cup_beside_the_plate_keeps_it_empty() -> None:
    assert label_plate(PLATE, [], [Box(12, 0, 16, 4)]) is PlateLabel.EMPTY


def test_food_with_a_cup_still_has_food() -> None:
    assert label_plate(PLATE, [Box(1, 1, 4, 4)], [Box(5, 5, 8, 8)]) is PlateLabel.HAS_FOOD


def test_evidence_tiers() -> None:
    assert (
        empty_evidence(food_verified_absent=True, food_boxes_in_image=3) is EmptyEvidence.VERIFIED
    )
    assert (
        empty_evidence(food_verified_absent=False, food_boxes_in_image=2)
        is EmptyEvidence.FOOD_BOXED
    )
    assert empty_evidence(food_verified_absent=False, food_boxes_in_image=0) is EmptyEvidence.NONE
