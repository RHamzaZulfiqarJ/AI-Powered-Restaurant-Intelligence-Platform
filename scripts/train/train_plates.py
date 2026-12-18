"""Train the plate detector or the has-food / empty classifier (Module 4.2, Step C; GPU).

Run by the user (GPU). Settings are fixed here so every run is reproducible and the
report can quote them; ``--epochs`` and ``--batch`` may be lowered if memory is short.

    detector:   one class ``plate``; YOLO26s from its COCO weights; 640 px
    classifier: ``has_food`` / ``empty``; YOLO26s-cls from its ImageNet weights; 224 px
                (round 2: cleaned set ``--cls-data yolo_cls_r2``, ``--dropout 0.2``;
                round 3: also ``--optimizer AdamW --lr0 0.0005``: rounds 1-2 peaked at
                epoch 1-2, a sign the default rate overwrites the pretrained features)

Runs are written to ``<datasets>/plates/runs/<task>_<name>`` (outside the repository).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ultralytics import YOLO

from restaurant_ai.core.paths import models_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Train the plate models (GPU)")
    parser.add_argument("task", choices=["detect", "classify"])
    parser.add_argument("--name", required=True, help="run name, e.g. r1")
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--epochs", type=int, default=None)
    parser.add_argument("--batch", type=int, default=None)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--cls-data", default="yolo_cls", help="classifier set folder")
    parser.add_argument("--det-data", default="yolo_detect", help="detector set folder")
    parser.add_argument("--dropout", type=float, default=0.0, help="classifier head dropout")
    parser.add_argument("--size", default="s", choices=["n", "s", "m", "l"], help="classifier size")
    parser.add_argument("--optimizer", default="auto")
    parser.add_argument("--lr0", type=float, default=0.01)
    args = parser.parse_args()
    root = args.datasets / "plates"
    project = root / "runs"
    if args.task == "detect":
        model = YOLO(str(models_dir() / "detection" / "yolo26s.pt"))
        model.train(
            data=str(root / args.det_data / "plates_detect.yaml"),
            imgsz=640,
            epochs=args.epochs or 60,
            patience=15,
            batch=args.batch or 16,
            workers=args.workers,
            project=str(project),
            name=f"detect_{args.name}",
            seed=0,
            deterministic=True,
        )
    else:
        weights = root / "weights" / f"yolo26{args.size}-cls.pt"
        weights.parent.mkdir(parents=True, exist_ok=True)
        model = YOLO(str(weights) if weights.exists() else weights.name)
        model.train(
            data=str(root / args.cls_data),
            imgsz=224,
            epochs=args.epochs or 30,
            patience=10,
            batch=args.batch or 64,
            workers=args.workers,
            project=str(project),
            name=f"classify_{args.name}",
            dropout=args.dropout,
            optimizer=args.optimizer,
            lr0=args.lr0,
            seed=0,
            deterministic=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
