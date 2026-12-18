"""Plate detector set, round 2 (Module 4.2): duplicates, trays, unexplained boxes, verdicts."""

from __future__ import annotations

from pathlib import Path

import pytest
from scripts.datasets.build_detect_r2 import (
    is_tray,
    merge_duplicates,
    read_verdicts,
    unexplained,
)


def test_duplicates_merged_keeping_the_specific_name() -> None:
    plate = (0.10, 0.10, 0.50, 0.50)
    platter = (0.11, 0.10, 0.50, 0.51)  # the same object, IoU > 0.7
    other = (0.60, 0.60, 0.90, 0.90)
    kept = merge_duplicates([("Platter", platter), ("Plate", plate), ("Platter", other)])
    assert sorted(kept) == sorted([("Plate", plate), ("Platter", other)])


def test_overlapping_but_different_plates_both_kept() -> None:
    a, b = (0.0, 0.0, 0.4, 0.4), (0.2, 0.2, 0.6, 0.6)  # IoU 0.14
    assert len(merge_duplicates([("plate", a), ("plate", b)])) == 2


@pytest.mark.parametrize(
    ("name", "tray"), [("tray", True), ("Serving tray", True), ("Plate", False), ("bowl", False)]
)
def test_trays(name: str, tray: bool) -> None:
    assert is_tray(name) is tray


def test_unexplained_boxes() -> None:
    labels = [(0.1, 0.1, 0.4, 0.4)]
    trays = [(0.5, 0.5, 0.9, 0.9)]
    found = [
        (0.11, 0.1, 0.41, 0.4),  # the labelled plate
        (0.15, 0.15, 0.25, 0.25),  # inside it (a detail of the same plate)
        (0.55, 0.55, 0.85, 0.85),  # the tray
        (0.0, 0.6, 0.2, 0.8),  # nobody boxed this one
    ]
    assert unexplained(labels, trays, found) == [3]


def test_verdicts(tmp_path: Path) -> None:
    path = tmp_path / "verdicts.txt"
    path.write_text("1 PPN UPP\n\n2 nP\n", encoding="utf-8")
    v = read_verdicts(path)
    assert v[(1, 1)] == "P" and v[(1, 3)] == "N" and v[(1, 4)] == "U" and v[(2, 1)] == "N"
    assert len(v) == 8
    path.write_text("1 PX\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown verdict"):
        read_verdicts(path)
    assert read_verdicts(tmp_path / "missing.txt") == {}
