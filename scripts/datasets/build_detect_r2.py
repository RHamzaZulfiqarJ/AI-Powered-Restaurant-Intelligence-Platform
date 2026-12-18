"""Plate detector set, round 2: cleaner labels (Module 4.2; CPU).

Round 1 learned from the photos' own boxes, which have three faults (measured in
``reports/benchmarks/plate_detector_eval_r1.md`` and the 2026-12-18 count):

* **The same plate boxed twice** (mostly "Plate" and "Platter" on one object: 2 449 pairs
  with IoU > 0.7). Kept once (``merge_duplicates``).
* **Trays** (bakery displays, cafeteria and baking trays: 2 423 boxes) taught as plates.
  A tray is not a plate: tray boxes are dropped, the photos stay (trays as background).
* **Plates nobody boxed**, so the detector learned real plates as background. A trained
  detector's boxes that no label explains (``plate_detector_candidates.py``) are checked by
  eye: real plates become labels; a photo with an unexplained box that was not confirmed
  (judged "not sure", or not reviewed) is left out of training rather than kept wrong.

Steps (all CPU):

    python scripts/datasets/build_detect_r2.py unexplained   # list boxes no label explains
    python scripts/datasets/build_detect_r2.py sheets        # sheets to check them by eye
    python scripts/datasets/build_detect_r2.py build         # write yolo_detect_r2/

Verdicts: ``review_detect_r2/verdicts.txt``, one line per sheet: the sheet number, then
one letter per tile in order (``P`` a plate or bowl, ``N`` not one, ``U`` not sure),
spaces ignored.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
from PIL import Image
from scripts.datasets.build_plate_sets import link, pixel_box

Box = tuple[float, float, float, float]  # normalised x0, y0, x1, y1

DUPLICATE_IOU = 0.7
EXPLAINED_IOU = 0.3  # a candidate overlapping a label this much is that label
EXPLAINED_INSIDE = 0.6  # ... or lying mostly inside it, or it inside the candidate
# which box to keep of a duplicate pair (the more specific name first)
PRIORITY = {"plate": 0, "bowl": 1, "dish": 2, "platter": 3}
TILE, COLUMNS, PER_SHEET = 180, 8, 48
BOX_COLUMNS = ("x0", "y0", "x1", "y1", "conf")


def iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def inside(a: Box, b: Box) -> float:
    """Share of the smaller box inside the other."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / smaller if smaller > 0 else 0.0


def is_tray(plate_type: str) -> bool:
    return "tray" in plate_type.lower()


def merge_duplicates(boxes: Sequence[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """One box per object: of boxes overlapping by IoU > ``DUPLICATE_IOU``, the one with
    the most specific name (plate, bowl, dish, platter) is kept."""
    order = sorted(boxes, key=lambda tb: PRIORITY.get(tb[0].lower(), 9))
    kept: list[tuple[str, Box]] = []
    for t, b in order:
        if all(iou(b, k) <= DUPLICATE_IOU for _, k in kept):
            kept.append((t, b))
    return kept


def unexplained(labels: Sequence[Box], trays: Sequence[Box], found: Sequence[Box]) -> list[int]:
    """Indexes of ``found`` boxes that no label (and no tray) explains."""
    out = []
    for i, f in enumerate(found):
        explained = any(
            iou(f, b) >= EXPLAINED_IOU or inside(f, b) >= EXPLAINED_INSIDE
            for b in (*labels, *trays)
        )
        if not explained:
            out.append(i)
    return out


def load_labels(root: Path) -> pd.DataFrame:
    """Every round-1 photo with its census boxes, normalised (one row per box)."""
    census = pd.read_csv(root / "census_plates.csv", dtype={"image_id": str})
    census["image"] = census.dataset + "_" + census.image_id
    split_of = {
        f.stem: split
        for split in ("train", "val", "test")
        for f in (root / "yolo_detect" / "images" / split).glob("*.jpg")
    }
    census = census[census.image.isin(split_of)].copy()
    census["split"] = census.image.map(split_of)
    sizes = {
        name: Image.open(root / "yolo_detect" / "images" / split / f"{name}.jpg").size
        for name, split in split_of.items()
    }
    boxes = []
    for r in census.itertuples(index=False):
        w, h = sizes[r.image]
        x0, y0, x1, y1 = pixel_box(r, w, h)
        boxes.append((max(0.0, x0 / w), max(0.0, y0 / h), min(1.0, x1 / w), min(1.0, y1 / h)))
    census["box"] = boxes
    return census


def clean(census: pd.DataFrame) -> dict[str, dict[str, list[Box]]]:
    """Per photo: ``plates`` (merged, no trays) and ``trays``."""
    out: dict[str, dict[str, list[Box]]] = {}
    for name, group in census.groupby("image"):
        plates = [
            (t, b) for t, b in zip(group.plate_type, group.box, strict=True) if not is_tray(t)
        ]
        trays = [b for t, b in zip(group.plate_type, group.box, strict=True) if is_tray(t)]
        out[str(name)] = {"plates": [b for _, b in merge_duplicates(plates)], "trays": trays}
    return out


def cmd_unexplained(root: Path, candidates: Path, min_conf: float) -> None:
    census = load_labels(root)
    cleaned = clean(census)
    split_of = dict(zip(census.image, census.split, strict=False))
    cands = pd.read_csv(candidates)
    cands = cands[cands.conf >= min_conf]
    rows = []
    for name, group in cands.groupby("image"):
        found = [tuple(v) for v in group[["x0", "y0", "x1", "y1"]].to_numpy().tolist()]
        mine = cleaned.get(str(name), {"plates": [], "trays": []})
        for i in unexplained(mine["plates"], mine["trays"], found):  # type: ignore[arg-type]
            r = group.iloc[i]
            row = {k: r[k] for k in BOX_COLUMNS}
            rows.append({"split": split_of.get(str(name), r.split), "image": name} | row)
    out = pd.DataFrame(rows).sort_values(["split", "conf"], ascending=[True, False])
    out.to_csv(root / "detect_r2_unexplained.csv", index=False)
    before = len(census)
    after = sum(len(v["plates"]) for v in cleaned.values())
    trays = sum(len(v["trays"]) for v in cleaned.values())
    print(f"labels: {before} boxes -> {after} plates after merging duplicates and "
          f"dropping {trays} trays")  # fmt: skip
    print(f"unexplained boxes (conf >= {min_conf}): {len(out)} in "
          f"{out.image.nunique() if len(out) else 0} photos")  # fmt: skip
    if len(out):
        print(out.groupby("split").size().to_dict())
        bins = pd.cut(out.conf, [0, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0])
        print(out.groupby(bins, observed=True).size().to_dict())


def cmd_sheets(root: Path, train_min_conf: float) -> None:
    """Sheets of every val/test box and the train boxes from ``train_min_conf`` up; boxes
    left off the sheets count as not sure (their photos are left out)."""
    listing = pd.read_csv(root / "detect_r2_unexplained.csv")
    listing = listing[(listing.split != "train") | (listing.conf >= train_min_conf)]
    listing = listing.reset_index(drop=True)
    out = root / "review_detect_r2"
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for start in range(0, len(listing), PER_SHEET):
        part = listing.iloc[start : start + PER_SHEET]
        sheet = start // PER_SHEET + 1
        tiles = []
        for n, r in enumerate(part.itertuples(index=False), start=1):
            image = cv2.imread(str(root / "yolo_detect" / "images" / r.split / f"{r.image}.jpg"))
            tile = np.full((TILE + 20, TILE, 3), 255, np.uint8)
            if image is not None:
                h, w = image.shape[:2]
                x0, y0, x1, y1 = r.x0 * w, r.y0 * h, r.x1 * w, r.y1 * h
                m = 0.25 * max(x1 - x0, y1 - y0)
                cv2.rectangle(image, (int(x0), int(y0)), (int(x1), int(y1)), (0, 0, 255), 2)
                crop = image[int(max(0, y0 - m)) : int(min(h, y1 + m)),
                             int(max(0, x0 - m)) : int(min(w, x1 + m))]  # fmt: skip
                if crop.size:
                    s = TILE / max(crop.shape[:2])
                    crop = cv2.resize(crop, (max(1, int(crop.shape[1] * s)),
                                             max(1, int(crop.shape[0] * s))))  # fmt: skip
                    tile[: crop.shape[0], : crop.shape[1]] = crop
            cv2.putText(tile, f"{n} {r.conf:.2f}", (3, TILE + 15), cv2.FONT_HERSHEY_SIMPLEX,
                        0.45, (0, 0, 0), 1)  # fmt: skip
            tiles.append(tile)
            box = {k: getattr(r, k) for k in BOX_COLUMNS}
            rows.append({"sheet": sheet, "n": n, "split": r.split, "image": r.image} | box)
        while len(tiles) % COLUMNS:
            tiles.append(np.full_like(tiles[0], 255))
        grid = np.vstack([np.hstack(tiles[i : i + COLUMNS]) for i in range(0, len(tiles), COLUMNS)])
        cv2.imwrite(str(out / f"sheet_{sheet:03d}.jpg"), grid, [cv2.IMWRITE_JPEG_QUALITY, 88])
    pd.DataFrame(rows).to_csv(out / "review.csv", index=False)
    print(f"{len(rows)} boxes on {(len(rows) + PER_SHEET - 1) // PER_SHEET} sheets in {out}")


def read_verdicts(path: Path) -> dict[tuple[int, int], str]:
    out: dict[tuple[int, int], str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if not parts:
            continue
        sheet, letters = int(parts[0]), "".join(parts[1:]).upper()
        for n, letter in enumerate(letters, start=1):
            if letter not in "PNU":
                raise ValueError(f"sheet {sheet}: unknown verdict {letter!r}")
            out[(sheet, n)] = letter
    return out


def cmd_build(root: Path) -> None:
    census = load_labels(root)
    cleaned = clean(census)
    split_of = dict(zip(census.image, census.split, strict=False))
    review = root / "review_detect_r2"
    verdicts = read_verdicts(review / "verdicts.txt")
    listing = pd.read_csv(review / "review.csv") if (review / "review.csv").is_file() else None
    added: dict[str, list[Box]] = {}
    unsure: set[str] = set()
    settled: set[tuple[str, float, float]] = set()  # boxes judged plate or not a plate
    if listing is not None:
        for r in listing.itertuples(index=False):
            v = verdicts.get((int(r.sheet), int(r.n)), "U")  # not reviewed: not sure
            if v == "P":
                added.setdefault(str(r.image), []).append((r.x0, r.y0, r.x1, r.y1))
            if v in "PN":
                settled.add((str(r.image), round(r.x0, 4), round(r.y0, 4)))
    found = root / "detect_r2_unexplained.csv"
    if found.is_file():  # every unexplained box not settled by eye: its photo is left out
        for r in pd.read_csv(found).itertuples(index=False):
            if (str(r.image), round(r.x0, 4), round(r.y0, 4)) not in settled:
                unsure.add(str(r.image))
    out = root / "yolo_detect_r2"
    counts: Counter[str] = Counter()
    for name, split in sorted(split_of.items()):
        if name in unsure:
            counts[f"{split}_left_out"] += 1
            continue
        boxes = cleaned[name]["plates"] + added.get(name, [])
        lines = [
            f"0 {(b[0] + b[2]) / 2:.6f} {(b[1] + b[3]) / 2:.6f} {b[2] - b[0]:.6f} {b[3] - b[1]:.6f}"
            for b in boxes
            if b[2] - b[0] > 1e-3 and b[3] - b[1] > 1e-3
        ]
        link(root / "yolo_detect" / "images" / split / f"{name}.jpg",
             out / "images" / split / f"{name}.jpg")  # fmt: skip
        (out / "labels" / split).mkdir(parents=True, exist_ok=True)
        (out / "labels" / split / f"{name}.txt").write_text(
            "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
        )
        counts[f"{split}_images"] += 1
        counts[f"{split}_plates"] += len(lines)
        counts[f"{split}_added"] += len(added.get(name, []))
    (out / "plates_detect.yaml").write_text(
        f"path: {out.as_posix()}\n"
        "train: images/train\nval: images/val\ntest: images/test\nnames:\n  0: plate\n",
        encoding="utf-8",
    )
    summary = dict(sorted(counts.items())) | {
        "duplicates_merged_and_trays_dropped": len(census)
        - sum(len(v["plates"]) for v in cleaned.values()),
        "verdicts": dict(Counter(verdicts.values())),
    }
    (out / "build_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="Plate detector set, round 2 (CPU)")
    parser.add_argument("step", choices=["unexplained", "sheets", "build"])
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--candidates", default="detector_candidates_r1.csv")
    parser.add_argument("--min-conf", type=float, default=0.5)
    parser.add_argument("--train-min-conf", type=float, default=0.7, help="sheets: train boxes")
    args = parser.parse_args()
    root = args.datasets / "plates"
    if args.step == "unexplained":
        cmd_unexplained(root, root / args.candidates, args.min_conf)
    elif args.step == "sheets":
        cmd_sheets(root, args.train_min_conf)
    else:
        cmd_build(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
