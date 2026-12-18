"""Build a cleaned classifier set from a label review (Module 4.2, label review round).

Input: ``yolo_cls`` (round-1 set), the disagreement list of a trained classifier
(``plate_disagreements.py``) and the review of those crops by eye
(``plate_review.py``: ``checked`` = has_food / empty / drop, blank = not reviewed).

Output ``<datasets>/plates/<out>`` (the round-1 set is left unchanged):

* reviewed crops get the checked label, or are left out (``drop``);
* disagreements that were not reviewed are left out: the review showed the model is
  then more often right than the automatic label, but many of those crops are unclear,
  so neither label is trusted;
* every other crop keeps its automatic label; the test split is copied unchanged (the
  clean test set is scored from it);
* with ``--extra-far``, each train crop gets a second far-camera copy (``*_lo2.jpg``)
  at another size, because far views were the weak side of round 1.

The far copy of a crop always follows the crop. Files are hard links where possible.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
from collections import Counter
from pathlib import Path

import cv2
import pandas as pd
from scripts.datasets.build_plate_sets import far_view


def place(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply a label review to the classifier set")
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--source", default="yolo_cls")
    parser.add_argument("--disagreements", default="disagreements_r1.csv")
    parser.add_argument("--review", default="review_r1/review.csv")
    parser.add_argument("--out", default="yolo_cls_r2")
    parser.add_argument("--extra-far", action="store_true")
    parser.add_argument("--seed", type=int, default=23)
    args = parser.parse_args()
    root = args.datasets / "plates"
    src_root, out_root = root / args.source, root / args.out
    index = pd.read_csv(src_root / "index.csv")
    disagreed = set(pd.read_csv(root / args.disagreements).file)
    review = pd.read_csv(root / args.review, keep_default_na=False)
    checked = {r.file: r.checked for r in review.itertuples(index=False) if r.checked}
    rng = random.Random(args.seed)  # noqa: S311 - augmentation, not security
    counts: Counter[str] = Counter()
    rows = []
    for r in index.itertuples(index=False):
        split = r.file.split("/")[0]
        label = r.label
        if r.file in checked:
            if checked[r.file] == "drop":
                counts["dropped_by_review"] += 1
                continue
            if checked[r.file] != label:
                counts["relabelled"] += 1
            label = checked[r.file]
        elif r.file in disagreed:
            counts["unreviewed_disagreement_left_out"] += 1
            continue
        name = Path(r.file).name
        src = src_root / r.file
        dst = out_root / split / label / name
        place(src, dst)
        place(src.with_name(src.stem + "_lo.jpg"), dst.with_name(dst.stem + "_lo.jpg"))
        if args.extra_far and split == "train":
            extra = dst.with_name(dst.stem + "_lo2.jpg")
            if not extra.exists():
                image = cv2.imread(str(src))
                if image is not None:
                    cv2.imwrite(str(extra), far_view(image, rng), [cv2.IMWRITE_JPEG_QUALITY, 95])
        counts[f"{split}/{label}"] += 1
        rows.append({**r._asdict(), "file": f"{split}/{label}/{name}", "label": label})
    pd.DataFrame(rows).to_csv(out_root / "index.csv", index=False)
    summary = dict(sorted(counts.items()))
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
