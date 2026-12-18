"""Plates a detector finds in the detector-set photos (Module 4.2, detector round 2; GPU).

The public photos do not box every plate, so the detector learns that some real plates
are background. This runs a trained detector over every photo of ``yolo_detect`` and
writes every box with confidence >= ``--conf`` to
``<datasets>/plates/detector_candidates_<name>.csv`` (split, image, normalised box,
confidence). ``build_detect_r2.py`` compares them with the labels: boxes no label explains
are checked by eye before they become labels.

    python scripts/datasets/plate_detector_candidates.py
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

from ultralytics import YOLO

from restaurant_ai.core.paths import models_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Detector boxes on the detector-set photos (GPU)")
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument(
        "--weights", type=Path, default=models_dir() / "plates" / "plate_detector_r1.pt"
    )
    parser.add_argument("--name", default="r1")
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--device", default=None, help="e.g. cpu (default: GPU if available)")
    args = parser.parse_args()
    root = args.datasets / "plates"
    model = YOLO(str(args.weights))
    out = root / f"detector_candidates_{args.name}.csv"
    total = 0
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["split", "image", "x0", "y0", "x1", "y1", "conf"])
        for split in ("train", "val", "test"):
            files = sorted((root / "yolo_detect" / "images" / split).glob("*.jpg"))
            for i in range(0, len(files), args.batch):
                batch = [str(f) for f in files[i : i + args.batch]]
                results = model.predict(
                    batch, imgsz=640, conf=args.conf, device=args.device, verbose=False
                )
                for f, r in zip(files[i : i + args.batch], results, strict=True):
                    if r.boxes is None:
                        continue
                    for (x0, y0, x1, y1), c in zip(
                        r.boxes.xyxyn.tolist(), r.boxes.conf.tolist(), strict=True
                    ):
                        writer.writerow([split, f.stem, f"{x0:.5f}", f"{y0:.5f}",
                                         f"{x1:.5f}", f"{y1:.5f}", f"{c:.3f}"])  # fmt: skip
                        total += 1
                if i % (args.batch * 50) == 0:
                    print(f"{split}: {i}/{len(files)} photos", flush=True)
    print(f"{total} boxes -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
