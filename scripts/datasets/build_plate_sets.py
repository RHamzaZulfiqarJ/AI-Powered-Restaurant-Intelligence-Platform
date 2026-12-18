"""Download the needed photos and build the plate training sets (Module 4.2, Step B; CPU).

Input: ``<datasets>/plates/census_plates.csv`` (``plate_census.py``). Output, all under
``<datasets>/plates`` (outside the repository; third-party photos):

* ``images/<dataset>/<id>.jpg``: only the photos used below.
* ``yolo_detect/``: plate detector set, one class ``plate`` (Ultralytics layout +
  ``plates_detect.yaml``). An image is used only if every plate in it is boxed: no
  group boxes or drawings of plates, and each plate type present was verified
  (Open Images) or exhaustively annotated (LVIS). Small plates are kept.
* ``yolo_cls/``: has-food / empty classifier set (Ultralytics classify layout): a crop
  of each usable plate, plus one copy degraded like a far CCTV view (``*_lo.jpg``:
  plate shrunk to 24-64 px, JPEG artefacts). *Has food* from both datasets; *empty*
  from Open Images only (LVIS empty labels were about 69 % correct by eye,
  ``reports/benchmarks/plate_label_check.md``). Ambiguous plates are left out.
* ``sources.csv``: dataset, id, licence, author and address of every photo used.

Splits never share a photo: Open Images train and LVIS train → train; Open Images
validation → val; Open Images test and LVIS val are divided between val and test by a
hash of the image id. Open Images photos stored rotated (``Rotation`` != 0) are skipped,
because their boxes refer to the rotated picture.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import shutil
import sys
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pandas as pd

OI_URL = "https://open-images-dataset.s3.amazonaws.com/{split}/{image_id}.jpg"
OI_LISTS = {
    "train": "train-images-boxable-with-rotation.csv",
    "validation": "validation-images-with-rotation.csv",
    "test": "test-images-with-rotation.csv",
}
LVIS_FILES = {"train": "lvis_v1_train.json", "val": "lvis_v1_val.json"}
CROP_MARGIN = 0.10
CROP_MAX_SIDE = 256
LO_SIDE = (24, 64)  # far-CCTV copy: plate's long side in pixels
LO_JPEG = (30, 70)


def target_split(dataset: str, split: str, image_id: str) -> str:
    """train / val / test for one photo (stable: by dataset split and a hash of the id)."""
    if split == "train":
        return "train"
    if dataset == "open_images" and split == "validation":
        return "val"
    digest = int(hashlib.sha256(f"{dataset}:{image_id}".encode()).hexdigest(), 16)
    return "val" if digest % 2 == 0 else "test"


def oi_sources(annotations: Path, needed: dict[str, set[str]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for split, name in OI_LISTS.items():
        ids = needed.get(split, set())
        if not ids:
            continue
        cols = ["ImageID", "OriginalURL", "License", "Author", "Rotation"]
        for chunk in pd.read_csv(annotations / name, usecols=cols, chunksize=500_000):
            for r in chunk[chunk.ImageID.isin(ids)].itertuples(index=False):
                rotation = 0 if pd.isna(r.Rotation) else int(r.Rotation)
                out[r.ImageID] = {
                    "url": OI_URL.format(split=split, image_id=r.ImageID),
                    "licence": r.License,
                    "author": r.Author,
                    "original": r.OriginalURL,
                    "rotation": rotation,
                }
    return out


def lvis_sources(annotations: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name in LVIS_FILES.values():
        data = json.loads((annotations / name).read_text(encoding="utf-8"))
        licences = {lic["id"]: lic["url"] for lic in data.get("licenses", [])}
        for im in data["images"]:
            out[str(im["id"])] = {
                "url": im["coco_url"],
                "licence": licences.get(im.get("license"), ""),
                "author": "",
                "original": im.get("flickr_url", ""),
                "rotation": 0,
                "width": im["width"],
                "height": im["height"],
            }
    return out


def download(url: str, path: Path) -> bool:
    if path.exists() and path.stat().st_size > 0:
        return True
    tmp = path.with_suffix(".part")
    for _ in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:  # noqa: S310 - fixed dataset hosts
                tmp.write_bytes(r.read())
            tmp.replace(path)
            return True
        except OSError:
            continue
    return False


def link(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def pixel_box(row: Any, w: int, h: int) -> tuple[float, float, float, float]:
    if row.units == "relative":
        return row.x0 * w, row.y0 * h, row.x1 * w, row.y1 * h
    return row.x0, row.y0, row.x1, row.y1


def crop_plate(image: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    h, w = image.shape[:2]
    x0, y0, x1, y1 = box
    mx, my = CROP_MARGIN * (x1 - x0), CROP_MARGIN * (y1 - y0)
    cx0, cy0 = int(max(0, x0 - mx)), int(max(0, y0 - my))
    cx1, cy1 = int(min(w, x1 + mx)), int(min(h, y1 + my))
    crop = image[cy0:cy1, cx0:cx1]
    s = CROP_MAX_SIDE / max(crop.shape[:2])
    if s < 1:
        crop = cv2.resize(
            crop, (int(crop.shape[1] * s), int(crop.shape[0] * s)), interpolation=cv2.INTER_AREA
        )
    return crop


def far_view(crop: np.ndarray, rng: random.Random) -> np.ndarray:
    """The crop as a far ceiling camera would see it: few pixels, compression artefacts."""
    side = rng.randint(*LO_SIDE)
    s = side / max(crop.shape[:2])
    small = cv2.resize(
        crop,
        (max(8, int(crop.shape[1] * s)), max(8, int(crop.shape[0] * s))),
        interpolation=cv2.INTER_AREA,
    )
    ok, enc = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(*LO_JPEG)])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR) if ok else small


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download photos and build plate training sets (CPU)"
    )
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args()
    root = args.datasets / "plates"
    plates = pd.read_csv(root / "census_plates.csv", dtype={"image_id": str})
    for col in ("small", "occluded", "plates_complete", "group_of", "depiction"):
        plates[col] = plates[col].astype(bool)

    # Detector images: every plate in the photo boxed individually and its type complete
    per_image = plates.groupby(["dataset", "image_id"])
    clean = per_image.apply(
        lambda g: bool(g.plates_complete.all() and not (g.group_of | g.depiction).any())
    )
    detect_ids = {k for k, ok in clean.items() if ok}
    # Classifier plates
    usable = plates[~(plates.small | plates.group_of | plates.depiction)]
    cls = usable[
        (usable.label == "has_food")
        | ((usable.label == "empty") & (usable.dataset == "open_images"))
    ]
    needed = detect_ids | set(zip(cls.dataset, cls.image_id, strict=True))
    print(
        f"detector photos: {len(detect_ids)}; classifier plates: {len(cls)}; "
        f"photos needed: {len(needed)}"
    )

    oi_needed: dict[str, set[str]] = {}
    split_of = dict(
        zip(zip(plates.dataset, plates.image_id, strict=True), plates.split, strict=True)
    )
    for ds, iid in needed:
        if ds == "open_images":
            oi_needed.setdefault(split_of[(ds, iid)], set()).add(iid)
    sources = {
        ("open_images", k): v
        for k, v in oi_sources(args.datasets / "openimages" / "annotations", oi_needed).items()
    }
    lv = lvis_sources(args.datasets / "lvis" / "annotations")
    sources |= {("lvis", iid): lv[iid] for ds, iid in needed if ds == "lvis"}
    rotated = {k for k, v in sources.items() if v["rotation"] != 0}
    missing = needed - set(sources)
    needed = needed - rotated - missing
    print(
        f"skipped: {len(rotated)} rotated, {len(missing)} without a source entry; "
        f"downloading {len(needed)}"
    )

    def fetch(key: tuple[str, str]) -> tuple[tuple[str, str], bool]:
        ds, iid = key
        return key, download(sources[key]["url"], root / "images" / ds / f"{iid}.jpg")

    for ds in ("open_images", "lvis"):
        (root / "images" / ds).mkdir(parents=True, exist_ok=True)
    ok: set[tuple[str, str]] = set()
    with ThreadPoolExecutor(args.workers) as pool:
        for i, (key, good) in enumerate(pool.map(fetch, sorted(needed)), 1):
            if good:
                ok.add(key)
            if i % 500 == 0:
                print(f"  {i}/{len(needed)} photos", flush=True)
    print(f"photos available: {len(ok)} of {len(needed)}")

    # ---- detector set
    det = root / "yolo_detect"
    det_counts: Counter[str] = Counter()
    for (ds, iid), group in per_image:
        if (ds, iid) not in detect_ids or (ds, iid) not in ok:
            continue
        src = root / "images" / ds / f"{iid}.jpg"
        image = cv2.imread(str(src))
        if image is None:
            continue
        h, w = image.shape[:2]
        split = target_split(ds, group.split.iloc[0], iid)
        lines = []
        for r in group.itertuples(index=False):
            x0, y0, x1, y1 = pixel_box(r, w, h)
            x0, x1 = max(0.0, x0), min(float(w), x1)
            y0, y1 = max(0.0, y0), min(float(h), y1)
            if x1 - x0 < 2 or y1 - y0 < 2:
                continue
            lines.append(
                f"0 {(x0 + x1) / 2 / w:.6f} {(y0 + y1) / 2 / h:.6f} "
                f"{(x1 - x0) / w:.6f} {(y1 - y0) / h:.6f}"
            )
        name = f"{ds}_{iid}"
        link(src, det / "images" / split / f"{name}.jpg")
        (det / "labels" / split).mkdir(parents=True, exist_ok=True)
        (det / "labels" / split / f"{name}.txt").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
        det_counts[f"{split}_images"] += 1
        det_counts[f"{split}_plates"] += len(lines)
    (det / "plates_detect.yaml").write_text(
        f"path: {det.as_posix()}\n"
        "train: images/train\nval: images/val\ntest: images/test\nnames:\n  0: plate\n",
        encoding="utf-8",
    )

    # ---- classifier set
    rng = random.Random(args.seed)  # noqa: S311 - augmentation, not security
    out = root / "yolo_cls"
    cls_counts: Counter[str] = Counter()
    index_rows = []
    for n, r in enumerate(cls.itertuples(index=False)):
        if (r.dataset, r.image_id) not in ok:
            continue
        image = cv2.imread(str(root / "images" / r.dataset / f"{r.image_id}.jpg"))
        if image is None:
            continue
        h, w = image.shape[:2]
        crop = crop_plate(image, pixel_box(r, w, h))
        if min(crop.shape[:2]) < 8:
            continue
        split = target_split(r.dataset, r.split, r.image_id)
        name = f"{r.dataset}_{r.image_id}_{n}"
        folder = out / split / r.label
        folder.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(folder / f"{name}.jpg"), crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
        cv2.imwrite(
            str(folder / f"{name}_lo.jpg"), far_view(crop, rng), [cv2.IMWRITE_JPEG_QUALITY, 95]
        )
        cls_counts[f"{split}/{r.label}"] += 1
        index_rows.append(
            {
                "file": f"{split}/{r.label}/{name}.jpg",
                "dataset": r.dataset,
                "image_id": r.image_id,
                "plate_type": r.plate_type,
                "label": r.label,
                "evidence": r.evidence,
            }
        )
    pd.DataFrame(index_rows).to_csv(out / "index.csv", index=False)

    with (root / "sources.csv").open("w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["dataset", "image_id", "licence", "author", "original", "download"])
        for ds, iid in sorted(ok):
            s = sources[(ds, iid)]
            wr.writerow([ds, iid, s["licence"], s["author"], s["original"], s["url"]])

    summary = {
        "detector": dict(sorted(det_counts.items())),
        "classifier_plates": dict(sorted(cls_counts.items())),
        "photos": len(ok),
        "skipped_rotated": len(rotated),
        "missing_source": len(missing),
    }
    (root / "build_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
