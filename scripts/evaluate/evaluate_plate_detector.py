"""Plate detector on the held-out test photos (Module 4.2; CPU).

Runs the detector on ``yolo_detect/images/test`` and matches its boxes to the labelled
plates (IoU >= 0.5, highest confidence first). Reports precision and recall at several
confidence thresholds, recall by plate size and precision by box size (size = the box's
longest side once the photo is scaled to 640 px, the size the model sees). Writes
``<out>.md`` / ``.json`` / ``.matches.csv`` and, for a check by eye, sheets of the most
confident false boxes and the largest missed plates (``<out>_false.jpg``,
``<out>_missed.jpg``).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pandas as pd
from ultralytics import YOLO

from restaurant_ai.core.paths import reports_dir

THRESHOLDS = (0.25, 0.4, 0.5, 0.6)
SIZE_BINS = (0, 32, 64, 128, 256, 641)
SIZE_NAMES = ("< 32 px", "32-63 px", "64-127 px", "128-255 px", ">= 256 px")
IOU_MATCH = 0.5
TILE = 160


def iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """IoU of every box in ``a`` (N,4) with every box in ``b`` (M,4), xyxy."""
    x0 = np.maximum(a[:, None, 0], b[None, :, 0])
    y0 = np.maximum(a[:, None, 1], b[None, :, 1])
    x1 = np.minimum(a[:, None, 2], b[None, :, 2])
    y1 = np.minimum(a[:, None, 3], b[None, :, 3])
    inter = np.clip(x1 - x0, 0, None) * np.clip(y1 - y0, 0, None)
    area_a = (a[:, 2] - a[:, 0]) * (a[:, 3] - a[:, 1])
    area_b = (b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    out: np.ndarray = np.where(union > 0, inter / np.maximum(union, 1e-9), 0.0)
    return out


def match(truth: np.ndarray, pred: np.ndarray, conf: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Greedy match by confidence; returns (truth -> pred index or -1, pred -> truth or -1)."""
    t_hit = np.full(len(truth), -1)
    p_hit = np.full(len(pred), -1)
    if len(truth) and len(pred):
        m = iou(pred, truth)
        for p in np.argsort(-conf):
            free = np.where(t_hit < 0, m[p], -1.0)
            t = int(np.argmax(free))
            if free[t] >= IOU_MATCH:
                t_hit[t], p_hit[p] = p, t
    return t_hit, p_hit


def read_labels(path: Path, w: int, h: int) -> np.ndarray:
    rows = [line.split() for line in path.read_text().splitlines() if line.strip()]
    if not rows:
        return np.zeros((0, 4))
    a = np.array([[float(v) for v in r[1:5]] for r in rows])
    cx, cy, bw, bh = a[:, 0] * w, a[:, 1] * h, a[:, 2] * w, a[:, 3] * h
    return np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)


def size_640(box: np.ndarray, w: int, h: int) -> float:
    return float(max(box[2] - box[0], box[3] - box[1]) * 640 / max(w, h))


def sheet(rows: pd.DataFrame, images: Path, out: Path, colour: tuple[int, int, int]) -> None:
    """Each tile: the box with some context, the box outlined."""
    tiles = []
    for r in rows.itertuples():
        img = cv2.imread(str(images / r.image))
        if img is None:
            continue
        x0, y0, x1, y1 = r.x0, r.y0, r.x1, r.y1
        m = 0.3 * max(x1 - x0, y1 - y0)
        cx0, cy0 = int(max(0, x0 - m)), int(max(0, y0 - m))
        cx1, cy1 = int(min(img.shape[1], x1 + m)), int(min(img.shape[0], y1 + m))
        cv2.rectangle(img, (int(x0), int(y0)), (int(x1), int(y1)), colour, 3)
        crop = img[cy0:cy1, cx0:cx1]
        if crop.size == 0:
            continue
        s = TILE / max(crop.shape[:2])
        crop = cv2.resize(crop, (max(1, int(crop.shape[1] * s)), max(1, int(crop.shape[0] * s))))
        tile = np.full((TILE + 18, TILE, 3), 255, np.uint8)
        tile[: crop.shape[0], : crop.shape[1]] = crop
        cv2.putText(
            tile, f"{len(tiles) + 1} {r.conf:.2f}", (2, TILE + 14),
            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 1,
        )  # fmt: skip
        tiles.append(tile)
    if not tiles:
        return
    while len(tiles) % 8:
        tiles.append(np.full_like(tiles[0], 255))
    grid = np.vstack([np.hstack(tiles[i : i + 8]) for i in range(0, len(tiles), 8)])
    cv2.imwrite(str(out), grid)


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the plate detector (CPU)")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--split", default="test")
    parser.add_argument("--det-data", default="yolo_detect", help="detector set folder")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--sheet-size", type=int, default=48)
    parser.add_argument(
        "--thresholds",
        default=",".join(str(t) for t in THRESHOLDS),
        help="comma-separated confidence thresholds to score",
    )
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "plate_detector_eval"
    )
    args = parser.parse_args()
    root = args.datasets / "plates" / args.det_data
    images = root / "images" / args.split
    files = sorted(p.name for p in images.glob("*.jpg"))
    thresholds = sorted({float(t) for t in args.thresholds.split(",")} | {0.4})
    model = YOLO(str(args.weights))

    rows: list[dict[str, Any]] = []
    for i in range(0, len(files), 16):
        batch = files[i : i + 16]
        results = model.predict(
            [str(images / f) for f in batch], imgsz=640, conf=0.01, device=args.device,
            verbose=False,
        )  # fmt: skip
        for f, r in zip(batch, results, strict=True):
            h, w = r.orig_shape
            truth = read_labels(root / "labels" / args.split / f.replace(".jpg", ".txt"), w, h)
            pred = r.boxes.xyxy.cpu().numpy() if len(r.boxes) else np.zeros((0, 4))
            conf = r.boxes.conf.cpu().numpy() if len(r.boxes) else np.zeros(0)
            for keep in thresholds:
                sel = conf >= keep
                t_hit, p_hit = match(truth, pred[sel], conf[sel])
                for t, box in enumerate(truth):
                    hit = int(t_hit[t])
                    rows.append(
                        {"image": f, "threshold": keep, "kind": "truth",
                         "matched": hit >= 0,
                         "conf": float(conf[sel][hit]) if hit >= 0 else 0.0,
                         "size": size_640(box, w, h),
                         "x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
                    )  # fmt: skip
                for p, box in enumerate(pred[sel]):
                    rows.append(
                        {"image": f, "threshold": keep, "kind": "pred",
                         "matched": bool(p_hit[p] >= 0), "conf": float(conf[sel][p]),
                         "size": size_640(box, w, h),
                         "x0": box[0], "y0": box[1], "x1": box[2], "y1": box[3]}
                    )  # fmt: skip
    df = pd.DataFrame(rows)
    df["size_bin"] = pd.cut(df["size"], SIZE_BINS, labels=SIZE_NAMES, right=False)

    overall = []
    for keep, g in df.groupby("threshold"):
        t, p = g[g.kind == "truth"], g[g.kind == "pred"]
        overall.append(
            {"threshold": keep, "plates": len(t), "boxes": len(p),
             "precision": float(p.matched.mean()) if len(p) else float("nan"),
             "recall": float(t.matched.mean())}
        )  # fmt: skip
    by_size = []
    for (keep, bin_), g in df.groupby(["threshold", "size_bin"], observed=True):
        t, p = g[g.kind == "truth"], g[g.kind == "pred"]
        by_size.append(
            {"threshold": keep, "size": str(bin_), "plates": len(t), "boxes": len(p),
             "recall": float(t.matched.mean()) if len(t) else float("nan"),
             "precision": float(p.matched.mean()) if len(p) else float("nan")}
        )  # fmt: skip

    started = datetime.now(UTC).isoformat(timespec="seconds")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"started": started, "weights": str(args.weights), "split": args.split,
               "images": len(files), "overall": overall, "by_size": by_size}  # fmt: skip
    args.out.with_suffix(".json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    df.to_csv(args.out.with_suffix(".matches.csv"), index=False)

    at = df[df.threshold == 0.4]
    false = at[(at.kind == "pred") & ~at.matched].nlargest(args.sheet_size, "conf")
    missed = at[(at.kind == "truth") & ~at.matched].nlargest(args.sheet_size, "size")
    sheet(false, images, args.out.with_name(args.out.name + "_false.jpg"), (0, 0, 255))
    sheet(missed, images, args.out.with_name(args.out.name + "_missed.jpg"), (0, 200, 0))

    lines = [
        "# Plate detector on the held-out test photos",
        "",
        f"{started}; weights `{args.weights}`; split `{args.split}`, {len(files)} photos; "
        f"a box counts when IoU >= {IOU_MATCH} with a labelled plate.",
        "",
        "| Confidence | Plates | Boxes | Precision | Recall |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {o['threshold']} | {o['plates']} | {o['boxes']} | {o['precision']:.1%} | "
        f"{o['recall']:.1%} |"
        for o in overall
    ]
    lines += [
        "",
        "By size (longest side at 640 px), confidence 0.4:",
        "",
        "| Size | Plates | Recall | Boxes | Precision |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {s['size']} | {s['plates']} | {s['recall']:.1%} | {s['boxes']} | {s['precision']:.1%} |"
        for s in by_size
        if s["threshold"] == 0.4
    ]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
