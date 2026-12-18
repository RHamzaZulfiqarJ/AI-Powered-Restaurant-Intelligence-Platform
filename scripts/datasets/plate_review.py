"""Sheets of plate crops for a label check by eye (Module 4.2, Step B).

Two uses:

* ``sheets``: draw numbered sheets (48 crops each) of the crops listed in a CSV with
  a ``file`` column (relative to ``yolo_cls``), and write ``review.csv`` with one
  row per crop: ``sheet, n, file, auto_label, checked`` (``checked`` empty, to fill in).
* ``apply``: read the filled ``review.csv`` (``checked`` = has_food / empty / drop) and
  report agreement with the automatic labels.

Only the sharp crops are shown (not the ``*_lo.jpg`` far-camera copies: a decision on
24 px would be a guess); the far copy of a crop always gets the crop's checked label.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

TILE = 180
COLUMNS = 8
PER_SHEET = 48


def tile(path: Path, number: int) -> np.ndarray:
    image = cv2.imread(str(path))
    out = np.full((TILE + 20, TILE, 3), 255, np.uint8)
    if image is not None:
        s = TILE / max(image.shape[:2])
        image = cv2.resize(
            image, (max(1, int(image.shape[1] * s)), max(1, int(image.shape[0] * s)))
        )
        out[: image.shape[0], : image.shape[1]] = image
    cv2.putText(out, str(number), (3, TILE + 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1)
    return out


def sheets(root: Path, listing: pd.DataFrame, out: Path) -> pd.DataFrame:
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for start in range(0, len(listing), PER_SHEET):
        part = listing.iloc[start : start + PER_SHEET]
        sheet = start // PER_SHEET + 1
        tiles = [tile(root / f, i + 1) for i, f in enumerate(part.file)]
        while len(tiles) % COLUMNS:
            tiles.append(np.full_like(tiles[0], 255))
        grid = np.vstack([np.hstack(tiles[i : i + COLUMNS]) for i in range(0, len(tiles), COLUMNS)])
        cv2.imwrite(str(out / f"sheet_{sheet:02d}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 88])
        for i, r in enumerate(part.itertuples(index=False)):
            rows.append(
                {"sheet": sheet, "n": i + 1, "file": r.file, "auto_label": r.label, "checked": ""}
            )
    review = pd.DataFrame(rows)
    review.to_csv(out / "review.csv", index=False)
    return review


def main() -> int:
    parser = argparse.ArgumentParser(description="Plate crop sheets for a check by eye")
    parser.add_argument("mode", choices=["sheets", "apply"])
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--list", type=Path, help="CSV with file,label (sheets)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--seed", type=int, default=5)
    args = parser.parse_args()
    root = args.datasets / "plates" / "yolo_cls"
    if args.mode == "sheets":
        listing = pd.read_csv(args.list)
        listing = listing[~listing.file.str.endswith("_lo.jpg")]
        if args.limit:
            listing = listing.sample(min(args.limit, len(listing)), random_state=args.seed)
        review = sheets(root, listing.reset_index(drop=True), args.out)
        print(f"{len(review)} crops on {review.sheet.max()} sheets in {args.out}")
        return 0
    review = pd.read_csv(args.out / "review.csv", keep_default_na=False)
    done = review[review.checked != ""]
    kept = done[done.checked != "drop"]
    agree = (kept.checked == kept.auto_label).mean() if len(kept) else float("nan")
    print(f"checked {len(done)} of {len(review)}; dropped {int((done.checked == 'drop').sum())}")
    print(f"automatic label correct: {agree:.1%}")
    print(pd.crosstab(kept.auto_label, kept.checked, margins=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
