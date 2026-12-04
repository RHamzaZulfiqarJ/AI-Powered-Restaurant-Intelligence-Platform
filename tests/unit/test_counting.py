"""People counting: per-frame count rule, temporal smoothing, flicker metrics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from restaurant_ai.evaluation.counting import changes_per_minute, count_changes
from restaurant_ai.occupancy.counting import (
    CountingConfig,
    CountSmoother,
    count_people,
    load_counting_config,
)

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
A = (0.0, 0.0, 100.0, 200.0)
A_SHIFTED = (2.0, 2.0, 102.0, 202.0)  # IoU ≈ 0.94 with A → duplicate
A_HALF = (50.0, 0.0, 150.0, 200.0)  # IoU = 1/3 with A → neighbour, not duplicate
B = (300.0, 0.0, 400.0, 200.0)


def feed(smoother: CountSmoother, counts: list[int], fps: float = 10.0) -> list[int]:
    return [
        smoother.update(T0 + timedelta(seconds=i / fps), c).smoothed for i, c in enumerate(counts)
    ]


class TestCountPeople:
    def test_threshold_is_inclusive(self) -> None:
        assert count_people([A, B], [0.25, 0.24], min_confidence=0.25) == 1

    def test_duplicate_counted_once(self) -> None:
        assert count_people([A, A_SHIFTED, B], [0.9, 0.5, 0.8], min_confidence=0.25) == 2

    def test_overlapping_neighbours_both_counted(self) -> None:
        assert count_people([A, A_HALF], [0.9, 0.8], min_confidence=0.25) == 2

    def test_duplicate_below_threshold_does_not_suppress(self) -> None:
        # The low-confidence twin is filtered first; it must not remove anything.
        assert count_people([A, A_SHIFTED], [0.1, 0.9], min_confidence=0.25) == 1

    def test_empty_and_length_mismatch(self) -> None:
        assert count_people([], [], min_confidence=0.25) == 0
        with pytest.raises(ValueError, match="confidences"):
            count_people([A], [], min_confidence=0.25)


class TestCountSmoother:
    def test_zero_window_passes_raw_through(self) -> None:
        counts = [2, 3, 1, 4, 4, 0]
        assert feed(CountSmoother(0.0), counts) == counts

    def test_single_frame_misses_and_false_positives_ignored(self) -> None:
        counts = [3] * 20 + [2] + [3] * 5 + [4] + [3] * 5 + [2, 4] + [3] * 5
        assert set(feed(CountSmoother(2.0), counts)[10:]) == {3}

    def test_real_change_followed_after_half_the_window(self) -> None:
        fps, window = 10.0, 2.0
        out = feed(CountSmoother(window), [2] * 30 + [5] * 30, fps)
        switched = next(i for i, v in enumerate(out) if v == 5 and i >= 30)
        delay_s = (switched - 30) / fps
        assert 0.8 <= delay_s <= 1.1  # ≈ window / 2
        assert set(out[switched:]) == {5}

    def test_ties_hold_previous_value(self) -> None:
        smoother = CountSmoother(10.0)
        assert feed(smoother, [2])[-1] == 2
        assert smoother.update(T0 + timedelta(seconds=1), 3).smoothed == 2  # median 2.5 → hold 2
        fresh = CountSmoother(10.0)
        fresh.update(T0, 2)
        fresh.reset()
        assert feed(fresh, [2, 3]) == [2, 2]

    def test_tie_rounds_up_when_previous_is_not_a_middle_value(self) -> None:
        smoother = CountSmoother(10.0)
        assert smoother.update(T0, 7).smoothed == 7
        # samples [7, 2]: median 4.5; previous output 7 is neither 4 nor 5 → round up
        assert smoother.update(T0 + timedelta(seconds=1), 2).smoothed == 5

    def test_window_expires_old_samples(self) -> None:
        smoother = CountSmoother(1.0)
        feed(smoother, [9] * 5)  # samples at 0.0 .. 0.4 s
        estimate = smoother.update(T0 + timedelta(seconds=1.35), 1)
        assert estimate.samples == 2  # 0.4 s (0.95 s old) kept; 0.3 s (1.05 s old) dropped

    def test_long_gap_restarts_window(self) -> None:
        smoother = CountSmoother(10.0, max_gap_seconds=5.0)
        feed(smoother, [8] * 10)
        estimate = smoother.update(T0 + timedelta(seconds=60), 1)
        assert (estimate.smoothed, estimate.samples) == (1, 1)

    def test_time_going_back_restarts_window(self) -> None:
        smoother = CountSmoother(10.0)
        feed(smoother, [8] * 10)
        estimate = smoother.update(T0 - timedelta(seconds=1), 1)
        assert (estimate.smoothed, estimate.samples) == (1, 1)

    def test_invalid_arguments(self) -> None:
        with pytest.raises(ValueError, match="window"):
            CountSmoother(-1)
        with pytest.raises(ValueError, match="max_gap"):
            CountSmoother(1, max_gap_seconds=0)
        with pytest.raises(ValueError, match="raw count"):
            CountSmoother(1).update(T0, -1)


class TestConfig:
    def test_repository_config(self) -> None:
        config = load_counting_config()
        assert config.min_confidence == 0.25
        assert config.window_seconds > 0
        assert config.smoother().window_seconds == config.window_seconds

    def test_unknown_keys_rejected(self) -> None:
        with pytest.raises(ValidationError):
            CountingConfig.model_validate({"version": 1, "window": 2})


class TestFlickerMetrics:
    def test_count_changes(self) -> None:
        assert count_changes([]) == 0
        assert count_changes([2, 2, 3, 3, 2]) == 2

    def test_changes_per_minute(self) -> None:
        times = [T0 + timedelta(seconds=s) for s in (0, 10, 20, 30)]
        assert changes_per_minute(times, [1, 2, 1, 1]) == pytest.approx(4.0)
        assert changes_per_minute(times[:1], [1]) == 0.0
        with pytest.raises(ValueError, match="increase"):
            changes_per_minute([T0, T0], [1, 2])
