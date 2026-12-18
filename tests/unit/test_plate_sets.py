"""Plate training-set rules (Module 4.2, Step B)."""

from __future__ import annotations

import random

import numpy as np
from scripts.datasets.build_plate_sets import LO_SIDE, far_view, target_split


def test_train_photos_stay_in_train() -> None:
    assert target_split("open_images", "train", "abc") == "train"
    assert target_split("lvis", "train", "123") == "train"


def test_open_images_validation_is_val() -> None:
    assert target_split("open_images", "validation", "abc") == "val"


def test_held_out_photos_split_stably_between_val_and_test() -> None:
    ids = [f"img{i}" for i in range(400)]
    first = [target_split("lvis", "val", i) for i in ids]
    assert first == [target_split("lvis", "val", i) for i in ids]  # same photo, same split
    share = first.count("test") / len(first)
    assert 0.4 < share < 0.6
    assert set(first) == {"val", "test"}


def test_far_view_shrinks_the_plate_to_cctv_size() -> None:
    crop = np.full((200, 256, 3), 200, np.uint8)
    rng = random.Random(1)
    for _ in range(20):
        small = far_view(crop, rng)
        assert LO_SIDE[0] - 1 <= max(small.shape[:2]) <= LO_SIDE[1]
        assert small.shape[2] == 3
