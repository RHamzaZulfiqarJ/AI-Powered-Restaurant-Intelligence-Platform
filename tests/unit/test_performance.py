from __future__ import annotations

import psutil
import pytest

from restaurant_ai.core.performance import apply_cpu_affinity, parse_cpu_list


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("0-3", [0, 1, 2, 3]), ("0,2,4", [0, 2, 4]), ("3-4,0, 4", [0, 3, 4]), ("7", [7])],
)
def test_parse(spec: str, expected: list[int]) -> None:
    assert parse_cpu_list(spec) == expected


@pytest.mark.parametrize("spec", ["", "5-2", "-1", "a-b", ","])
def test_parse_invalid(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_cpu_list(spec)


def test_empty_spec_is_noop() -> None:
    assert apply_cpu_affinity(None) is None
    assert apply_cpu_affinity("") is None


def test_nonexistent_cpu_rejected() -> None:
    too_many = (psutil.cpu_count(logical=True) or 1) + 5
    with pytest.raises(ValueError, match="do not exist"):
        apply_cpu_affinity(str(too_many))


def test_applies_and_restores() -> None:
    process = psutil.Process()
    if not hasattr(process, "cpu_affinity"):
        pytest.skip("affinity unsupported on this platform")
    original = process.cpu_affinity()
    try:
        assert apply_cpu_affinity("0") == [0]
        assert process.cpu_affinity() == [0]
    finally:
        process.cpu_affinity(original)
