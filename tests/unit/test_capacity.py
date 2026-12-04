"""Capacity readout, venue settings and the capacity overlay."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from restaurant_ai.analytics.capacity import CapacityStatus, capacity_readout
from restaurant_ai.annotation import annotate
from restaurant_ai.annotation.draw import (
    STATUS_COLORS,
    AnnotationStyle,
    capacity_lines,
    draw_capacity,
)
from restaurant_ai.core.venue import CapacitySettings, VenueSettings, load_venue_settings


class TestCapacityReadout:
    def test_empty_venue(self) -> None:
        r = capacity_readout(0, 40)
        assert (r.available, r.over_by, r.percent, r.status) == (
            40,
            0,
            0.0,
            CapacityStatus.AVAILABLE,
        )

    def test_below_near_full(self) -> None:
        r = capacity_readout(35, 40)  # 87.5 %
        assert r.status is CapacityStatus.AVAILABLE
        assert r.available == 5

    def test_near_full_boundary_inclusive(self) -> None:
        assert capacity_readout(36, 40).status is CapacityStatus.NEAR_FULL  # exactly 90 %
        assert capacity_readout(39, 40).status is CapacityStatus.NEAR_FULL

    def test_at_capacity(self) -> None:
        r = capacity_readout(40, 40)
        assert (r.available, r.over_by, r.percent, r.status) == (0, 0, 100.0, CapacityStatus.FULL)

    def test_over_capacity_flagged_not_clipped(self) -> None:
        r = capacity_readout(45, 40)
        assert r.status is CapacityStatus.OVER_CAPACITY
        assert r.percent == pytest.approx(112.5)  # not clipped to 100
        assert (r.available, r.over_by) == (0, 5)

    def test_capacity_one(self) -> None:
        assert capacity_readout(0, 1).status is CapacityStatus.AVAILABLE
        assert capacity_readout(1, 1).status is CapacityStatus.FULL
        assert capacity_readout(2, 1).status is CapacityStatus.OVER_CAPACITY

    def test_missing_capacity_is_unknown_not_an_error(self) -> None:
        r = capacity_readout(7, None)
        assert r.status is CapacityStatus.UNKNOWN
        assert (r.capacity, r.available, r.percent, r.over_by) == (None, None, None, 0)

    def test_custom_near_full(self) -> None:
        assert capacity_readout(8, 10, near_full_percent=80).status is CapacityStatus.NEAR_FULL
        assert capacity_readout(7, 10, near_full_percent=80).status is CapacityStatus.AVAILABLE

    @pytest.mark.parametrize(
        ("count", "capacity", "near_full", "message"),
        [(-1, 10, 90, "count"), (1, 0, 90, "capacity"), (1, -5, 90, "capacity"),
         (1, 10, 0, "near_full"), (1, 10, 101, "near_full")],
    )  # fmt: skip
    def test_invalid_inputs(
        self, count: int, capacity: int, near_full: float, message: str
    ) -> None:
        with pytest.raises(ValueError, match=message):
            capacity_readout(count, capacity, near_full_percent=near_full)

    def test_as_dict(self) -> None:
        assert capacity_readout(2, 3).as_dict() == {
            "count": 2,
            "capacity": 3,
            "available": 1,
            "over_by": 0,
            "percent": 66.7,
            "status": "available",
        }


class TestVenueSettings:
    def test_repository_settings_assume_no_capacity(self) -> None:
        # The product runs in any restaurant: no capacity is assumed in the repository.
        settings = load_venue_settings()
        assert settings.capacity.max_people is None
        assert settings.capacity.for_camera("cam01") is None

    def test_per_camera_overrides_default(self) -> None:
        cap = CapacitySettings(max_people=40, per_camera={"cam02": 12})
        assert cap.for_camera("cam02") == 12
        assert cap.for_camera("cam01") == 40

    def test_missing_capacity_gives_none(self) -> None:
        assert CapacitySettings().for_camera("cam01") is None

    @pytest.mark.parametrize(
        "capacity",
        [{"max_people": 0}, {"per_camera": {"cam01": 0}}, {"near_full_percent": 0}, {"max": 4}],
    )
    def test_invalid_capacity_rejected(self, capacity: dict[str, object]) -> None:
        with pytest.raises(ValidationError):
            VenueSettings.model_validate({"version": 1, "capacity": capacity})

    def test_missing_file_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_venue_settings(tmp_path / "settings.json")


class TestCapacityOverlay:
    def test_text(self) -> None:
        assert capacity_lines(capacity_readout(6, 40)) == (
            "Occupancy: 6 / 40 (15%)",
            "Available: 34",
        )
        assert capacity_lines(capacity_readout(45, 40))[1] == "OVER CAPACITY by 5"
        assert capacity_lines(capacity_readout(3, None)) == (
            "Occupancy: 3",
            "Capacity not configured",
        )

    @pytest.mark.parametrize(
        "status_count", [(10, CapacityStatus.AVAILABLE), (45, CapacityStatus.OVER_CAPACITY)]
    )
    def test_badge_top_right_in_status_colour(
        self, status_count: tuple[int, CapacityStatus]
    ) -> None:
        count, status = status_count
        image = np.zeros((720, 1280, 3), np.uint8)
        draw_capacity(image, capacity_readout(count, 40), AnnotationStyle())
        assert tuple(int(v) for v in image[2, 1277]) == STATUS_COLORS[status]  # top-right corner
        assert not image[700:, :].any()  # nothing drawn outside the badge
        assert not image[:, :500].any()

    def test_badge_fits_tiny_frame(self) -> None:
        image = np.zeros((60, 120, 3), np.uint8)
        draw_capacity(image, capacity_readout(45, 40), AnnotationStyle())
        assert image.shape == (60, 120, 3)

    def test_annotate_draws_badge_only_when_given(self) -> None:
        image = np.zeros((480, 640, 3), np.uint8)
        assert not annotate(image, []).any()
        assert annotate(image, [], capacity=capacity_readout(1, 4)).any()
