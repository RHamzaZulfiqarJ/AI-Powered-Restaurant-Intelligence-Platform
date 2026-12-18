"""Contact sheets of automatically labelled plates, for a check by eye (Module 4.2, Step A).

Draws a random sample of usable plates from ``census_plates.csv`` per dataset and
label (has food; empty per evidence tier), downloads only those images, and writes
one sheet per group: each tile is the plate crop (with a small margin, the plate
box drawn) numbered so wrong labels can be counted. Images are cached in
``<datasets>/plates/sample_images``; sheets go to ``--out`` (not the repository:
the images are third-party photos).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

OI_URL = "https://open-images-dataset.s3.amazonaws.com/{split}/{image_id}.jpg"
COCO_URLS = (
    "http://images.cocodataset.org/train2017/{image_id:012d}.jpg",
    "http://images.cocodataset.org/val2017/{image_id:012d}.jpg",
)
GROUPS = ("has_food", "empty/verified", "empty/food_boxed", "empty/none")
TILE = 200
COLUMNS = 8


def fetch(row: pd.Series, cache: Path) -> np.ndarray | None:
    path = cache / f"{row.dataset}_{row.image_id}.jpg"
    if not path.exists():
        if row.dataset == "open_images":
            urls = [OI_URL.format(split=row.split, image_id=row.image_id)]
        else:
            urls = [u.format(image_id=int(row.image_id)) for u in COCO_URLS]
        for url in urls:
            try:
                with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 - fixed https/http hosts
                    path.write_bytes(r.read())
                break
            except OSError:
                continue
        else:
            return None
    image = cv2.imread(str(path))
    return image if image is not None else None


def tile(image: np.ndarray, row: pd.Series, number: int) -> np.ndarray:
    h, w = image.shape[:2]
    if row.units == "relative":
        x0, x1, y0, y1 = row.x0 * w, row.x1 * w, row.y0 * h, row.y1 * h
    else:
        x0, x1, y0, y1 = row.x0, row.x1, row.y0, row.y1
    mx, my = 0.15 * (x1 - x0), 0.15 * (y1 - y0)
    cx0, cy0 = int(max(0, x0 - mx)), int(max(0, y0 - my))
    cx1, cy1 = int(min(w, x1 + mx)), int(min(h, y1 + my))
    crop = image[cy0:cy1, cx0:cx1].copy()
    cv2.rectangle(
        crop, (int(x0) - cx0, int(y0) - cy0), (int(x1) - cx0, int(y1) - cy0), (0, 255, 255), 2
    )
    ch, cw = crop.shape[:2]
    s = TILE / max(ch, cw)
    crop = cv2.resize(crop, (max(1, int(cw * s)), max(1, int(ch * s))))
    out = np.full((TILE + 22, TILE, 3), 255, np.uint8)
    out[: crop.shape[0], : crop.shape[1]] = crop
    cv2.putText(
        out,
        f"{number} {row.plate_type}",
        (3, TILE + 16),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.45,
        (0, 0, 0),
        1,
    )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Plate contact sheets for a check by eye")
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--per-group", type=int, default=48)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    plates = pd.read_csv(args.datasets / "plates" / "census_plates.csv", dtype={"image_id": str})
    plates = plates[~plates.small]
    plates["group"] = np.where(
        plates.label == "empty", "empty/" + plates.evidence.fillna(""), plates.label
    )
    cache = args.datasets / "plates" / "sample_images"
    cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    index: dict[str, list[dict[str, object]]] = {}
    for dataset in ("open_images", "lvis"):
        for group in GROUPS:
            pool = plates[(plates.dataset == dataset) & (plates.group == group)]
            if pool.empty:
                continue
            sample = pool.sample(min(args.per_group, len(pool)), random_state=args.seed)
            tiles, listed = [], []
            for row in sample.itertuples(index=False):
                image = fetch(pd.Series(row._asdict()), cache)
                if image is None:
                    continue
                tiles.append(tile(image, pd.Series(row._asdict()), len(tiles) + 1))
                listed.append({"n": len(tiles), "image_id": row.image_id, "type": row.plate_type})
            if not tiles:
                continue
            while len(tiles) % COLUMNS:
                tiles.append(np.full_like(tiles[0], 255))
            rows = [np.hstack(tiles[i : i + COLUMNS]) for i in range(0, len(tiles), COLUMNS)]
            name = f"{dataset}_{group.replace('/', '_')}"
            cv2.imwrite(
                str(args.out / f"{name}.jpg"), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85]
            )
            index[name] = listed
            print(f"{name}: {len(listed)} plates of {len(pool)}", flush=True)
    (args.out / "index.json").write_text(json.dumps(index, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
