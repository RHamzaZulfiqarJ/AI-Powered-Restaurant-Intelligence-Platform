"""Crops where a trained classifier contradicts the automatic label (Module 4.2, label review).

Scores the sharp train and val crops of ``yolo_cls`` with a trained classifier and lists
those whose prediction disagrees with the automatic label, most confident first. The
list feeds ``plate_review.py sheets``; crops checked by eye are then fixed or dropped
with ``apply_review``-style corrections in ``build`` (see the module report).

Writes ``<datasets>/plates/<out>.csv`` with ``file, label, p_label, predicted``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from ultralytics import YOLO


def main() -> int:
    parser = argparse.ArgumentParser(description="List classifier/label disagreements (CPU)")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--out", default="disagreements")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    root = args.datasets / "plates"
    index = pd.read_csv(root / "yolo_cls" / "index.csv")
    index = index[index.file.str.startswith(("train/", "val/"))].reset_index(drop=True)
    model = YOLO(str(args.weights))
    names = model.names
    p_label: list[float] = []
    files = [str(root / "yolo_cls" / f) for f in index.file]
    for i in range(0, len(files), 128):
        results = model.predict(files[i : i + 128], imgsz=224, device=args.device, verbose=False)
        for r, label in zip(results, index.label.iloc[i : i + 128], strict=True):
            idx = next(k for k, v in names.items() if v == label)
            p_label.append(float(r.probs.data[idx]))
        if (i // 128) % 20 == 0:
            print(f"  {i + len(results)}/{len(files)}", flush=True)
    index["p_label"] = p_label
    index["predicted"] = [
        lab if p >= 0.5 else ("empty" if lab == "has_food" else "has_food")
        for lab, p in zip(index.label, index.p_label, strict=True)
    ]
    out = index[index.p_label < 0.5].sort_values("p_label")
    out[["file", "label", "p_label", "predicted", "dataset", "evidence"]].to_csv(
        root / f"{args.out}.csv", index=False
    )
    print(f"disagreements: {len(out)} of {len(index)}")
    print(pd.crosstab(out.label, out.dataset))
    return 0


if __name__ == "__main__":
    sys.exit(main())
