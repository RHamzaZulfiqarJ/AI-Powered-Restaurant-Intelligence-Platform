"""Count usable plate examples in public datasets (Module 4.2, Step A; CPU, no images).

Reads the annotation files of Open Images V7 and LVIS v1 (downloaded to
``--datasets``), finds every plate-type box, labels it has food / empty / ambiguous
from the food boxes of the same image (``restaurant_ai.plates.labels``) and reports
how many examples each dataset, split, plate type and evidence tier gives.

Food is taken from each dataset's own class tree, not from a hand-written list:
Open Images: the "Food" branch of its class hierarchy; LVIS: categories whose
WordNet synset descends from food (drinks excluded). Plates: Plate, Platter, Bowl,
Serving tray (Open Images); plate, dish, platter, bowl, tray (LVIS).

Writes ``<out>.md`` / ``<out>.json`` and one CSV row per plate to
``<datasets>/plates/census_plates.csv`` (input for the sample check and Step B).
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from restaurant_ai.core.paths import reports_dir
from restaurant_ai.plates.labels import Box, PlateLabel, empty_evidence, label_plate

OI_PLATES = ("Plate", "Platter", "Bowl", "Serving tray")
LVIS_PLATES = ("plate", "dish", "platter", "bowl", "tray")
OI_NOT_ON_PLATES = ("Cooking spray",)
# A drink or cup standing on a plate without food makes the plate ambiguous, not empty
OI_DRINK_VESSELS = (
    "Coffee cup",
    "Mug",
    "Wine glass",
    "Teapot",
    "Measuring cup",
)  # in the Food branch, but a can, never a portion
_LABELS = "annotations-human-imagelabels-boxable.csv"
OI_SPLITS = {
    "train": ("oidv6-train-annotations-bbox.csv", f"train-{_LABELS}"),
    "validation": ("validation-annotations-bbox.csv", f"validation-{_LABELS}"),
    "test": ("test-annotations-bbox.csv", f"test-{_LABELS}"),
}
LVIS_SPLITS = {"train": "lvis_v1_train.json", "val": "lvis_v1_val.json"}
MIN_REL_SIDE = 0.05  # Open Images: plate at least 5 % of image width and height
MIN_PX_SIDE = 32.0  # LVIS: plate at least 32 px on its short side


@dataclass(frozen=True)
class PlateRow:
    dataset: str
    split: str
    image_id: str
    plate_type: str
    x0: float
    y0: float
    x1: float
    y1: float
    units: str  # "relative" (Open Images) or "pixels" (LVIS)
    label: str
    evidence: str  # for empty plates; "" otherwise
    small: bool
    occluded: bool
    plates_complete: bool  # every plate of this type is boxed in the image
    group_of: bool = False  # one box over several plates: not a plate example
    depiction: bool = False  # a drawing or picture of a plate


# --------------------------------------------------------------------------- Open Images


def oi_food_labels(
    annotations: Path,
) -> tuple[dict[str, str], set[str], dict[str, str], set[str]]:
    """Display names, the Food branch, plate-type labels and drinks of Open Images."""
    names: dict[str, str] = {}
    with (annotations / "oidv7-class-descriptions-boxable.csv").open(encoding="utf-8") as f:
        for row in csv.reader(f):
            if len(row) >= 2 and row[0].startswith("/m/"):
                names[row[0]] = row[1]
    by_name = {v: k for k, v in names.items()}
    tree = json.loads((annotations / "bbox_labels_600_hierarchy.json").read_text(encoding="utf-8"))

    def find(node: dict[str, Any], label: str) -> dict[str, Any] | None:
        if node.get("LabelName") == label:
            return node
        for child in node.get("Subcategory", []):
            hit = find(child, label)
            if hit is not None:
                return hit
        return None

    def descendants(node: dict[str, Any]) -> Iterator[str]:
        yield str(node["LabelName"])
        for child in node.get("Subcategory", []):
            yield from descendants(child)

    food_root = find(tree, by_name["Food"])
    if food_root is None:
        raise SystemExit("Open Images hierarchy has no Food node")
    food = set(descendants(food_root))
    plates = {by_name[n]: n for n in OI_PLATES}
    food -= set(plates)
    food -= {by_name[n] for n in OI_NOT_ON_PLATES}
    drink_root = find(tree, by_name["Drink"])
    drinks = set(descendants(drink_root)) if drink_root is not None else set()
    drinks |= {by_name[n] for n in OI_DRINK_VESSELS}
    return names, food, plates, drinks


def _read_filtered(path: Path, usecols: list[str], labels: set[str]) -> pd.DataFrame:
    parts = [
        chunk[chunk["LabelName"].isin(labels)]
        for chunk in pd.read_csv(path, usecols=usecols, chunksize=2_000_000)
    ]
    return pd.concat(parts, ignore_index=True)


def oi_rows(annotations: Path) -> tuple[list[PlateRow], dict[str, Any]]:
    names, food, plates, drinks = oi_food_labels(annotations)
    food_root = next(k for k, v in names.items() if v == "Food")
    rows: list[PlateRow] = []
    images_with_plates: Counter[str] = Counter()
    cols = [
        "ImageID",
        "LabelName",
        "XMin",
        "XMax",
        "YMin",
        "YMax",
        "IsOccluded",
        "IsGroupOf",
        "IsDepiction",
    ]
    for split, (bbox_file, labels_file) in OI_SPLITS.items():
        print(f"open images {split}: reading boxes", flush=True)
        boxes = _read_filtered(annotations / bbox_file, cols, food | drinks | set(plates))
        verified = _read_filtered(
            annotations / labels_file,
            ["ImageID", "LabelName", "Confidence"],
            set(plates) | {food_root},
        )
        no_food = set(
            verified.loc[(verified.LabelName == food_root) & (verified.Confidence == 0), "ImageID"]
        )
        plate_positive = (
            verified.loc[(verified.Confidence == 1)].groupby("ImageID")["LabelName"].agg(set)
        )
        is_food = boxes.LabelName.isin(food)
        is_drink = boxes.LabelName.isin(drinks)
        food_by_image: dict[str, list[Box]] = defaultdict(list)
        for r in boxes[is_food].itertuples(index=False):
            food_by_image[r.ImageID].append(Box(r.XMin, r.YMin, r.XMax, r.YMax))
        drink_by_image: dict[str, list[Box]] = defaultdict(list)
        for r in boxes[is_drink].itertuples(index=False):
            drink_by_image[r.ImageID].append(Box(r.XMin, r.YMin, r.XMax, r.YMax))
        plate_boxes = boxes[~is_food & ~is_drink]
        for r in plate_boxes.itertuples(index=False):
            plate = Box(r.XMin, r.YMin, r.XMax, r.YMax)
            foods = food_by_image.get(r.ImageID, [])
            label = label_plate(plate, foods, drink_by_image.get(r.ImageID, []))
            evidence = (
                empty_evidence(
                    food_verified_absent=r.ImageID in no_food, food_boxes_in_image=len(foods)
                ).value
                if label is PlateLabel.EMPTY
                else ""
            )
            positives = plate_positive.get(r.ImageID, set())
            rows.append(
                PlateRow(
                    dataset="open_images",
                    split=split,
                    image_id=str(r.ImageID),
                    plate_type=plates[r.LabelName],
                    x0=float(r.XMin), y0=float(r.YMin), x1=float(r.XMax), y1=float(r.YMax),
                    units="relative",
                    label=label.value,
                    evidence=evidence,
                    small=min(r.XMax - r.XMin, r.YMax - r.YMin) < MIN_REL_SIDE,
                    occluded=r.IsOccluded == 1,
                    plates_complete=r.LabelName in positives,
                    group_of=r.IsGroupOf == 1,
                    depiction=r.IsDepiction == 1,
                )
            )  # fmt: skip
        images_with_plates[split] = int(plate_boxes.ImageID.nunique())
    meta = {
        "food_classes": sorted(names[x] for x in food),
        "drink_classes": sorted(names[x] for x in drinks),
        "plate_classes": list(OI_PLATES),
        "images_with_plates": dict(images_with_plates),
    }
    return rows, meta


# --------------------------------------------------------------------------- LVIS


LVIS_FOOD_CACHE = "lvis_food_categories.json"
# Foods whose first WordNet meaning is the plant: found by searching every meaning of
# each LVIS name, then kept by eye (animals, drinks and objects with a food meaning,
# such as "dog" or "table", were dropped). Reviewed 2026-12-16.
LVIS_FOOD_EXTRA = (
    "broccoli", "carrot", "celery", "chickpea", "clementine", "coconut", "green_bean",
    "legume", "lettuce", "mushroom", "onion", "radish", "turnip", "whipped_cream",
)  # fmt: skip


def lvis_food_categories(
    categories: Iterable[dict[str, Any]], cache: Path | None = None
) -> tuple[dict[int, str], dict[int, str]]:
    """LVIS food categories (WordNet food, drinks excluded) and plate-type categories.

    WordNet (``nltk``) is needed only once: the food ids are cached in ``cache``, so the
    census also runs in an environment without ``nltk``.
    """
    categories = list(categories)
    if cache is not None and cache.exists():
        saved = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
        return saved, {c["id"]: c["name"] for c in categories if c["name"] in LVIS_PLATES}
    from nltk.corpus import wordnet as wn

    food_roots = {wn.synset("food.n.01"), wn.synset("food.n.02")}
    drink = wn.synset("beverage.n.01")
    food: dict[int, str] = {}
    plates: dict[int, str] = {}
    unknown: list[str] = []
    for c in categories:
        if c["name"] in LVIS_PLATES:
            plates[c["id"]] = c["name"]
            continue
        try:
            syn = wn.synset(c["synset"])
        except Exception:  # a few LVIS synsets are not in this WordNet
            unknown.append(str(c["synset"]))
            continue
        ancestors = {s for path in syn.hypernym_paths() for s in path}
        if (ancestors & food_roots and drink not in ancestors) or c["name"] in LVIS_FOOD_EXTRA:
            food[c["id"]] = c["name"]
    if unknown:
        print(f"lvis: {len(unknown)} synsets not in WordNet, not counted as food: {unknown[:10]}")
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(food, indent=1) + "\n", encoding="utf-8")
    return food, plates


def lvis_rows(annotations: Path) -> tuple[list[PlateRow], dict[str, Any]]:
    rows: list[PlateRow] = []
    meta: dict[str, Any] = {"images_with_plates": {}}
    for split, name in LVIS_SPLITS.items():
        print(f"lvis {split}: reading", flush=True)
        data = json.loads((annotations / name).read_text(encoding="utf-8"))
        cache = annotations.parent.parent / "plates" / LVIS_FOOD_CACHE
        food, plates = lvis_food_categories(data["categories"], cache)
        meta["food_classes"] = sorted(food.values())
        meta["plate_classes"] = sorted(plates.values())
        images = {im["id"]: im for im in data["images"]}
        food_by_image: dict[int, list[Box]] = defaultdict(list)
        plate_anns = []
        for a in data["annotations"]:
            x, y, w, h = a["bbox"]
            if a["category_id"] in food:
                food_by_image[a["image_id"]].append(Box(x, y, x + w, y + h))
            elif a["category_id"] in plates:
                plate_anns.append(a)
        for a in plate_anns:
            x, y, w, h = a["bbox"]
            plate = Box(x, y, x + w, y + h)
            image = images[a["image_id"]]
            incomplete = set(image.get("not_exhaustive_category_ids", []))
            foods = food_by_image.get(a["image_id"], [])
            label = label_plate(plate, foods)
            # LVIS never verifies "no food at all" for an image: no "verified" tier
            evidence = (
                empty_evidence(food_verified_absent=False, food_boxes_in_image=len(foods)).value
                if label is PlateLabel.EMPTY
                else ""
            )
            rows.append(
                PlateRow(
                    dataset="lvis",
                    split=split,
                    image_id=str(a["image_id"]),
                    plate_type=plates[a["category_id"]],
                    x0=x, y0=y, x1=x + w, y1=y + h,
                    units="pixels",
                    label=label.value,
                    evidence=evidence,
                    small=min(w, h) < MIN_PX_SIDE,
                    occluded=False,
                    plates_complete=a["category_id"] not in incomplete,
                )
            )  # fmt: skip
        meta["images_with_plates"][split] = len({a["image_id"] for a in plate_anns})
    return rows, meta


# --------------------------------------------------------------------------- report


def summarise(rows: list[PlateRow]) -> dict[str, Any]:
    usable = [r for r in rows if not (r.small or r.group_of or r.depiction)]
    table: Counter[tuple[str, str, str]] = Counter()
    for r in usable:
        key = r.label if r.label != PlateLabel.EMPTY else f"empty/{r.evidence}"
        table[(r.dataset, r.split, key)] += 1
    by_type: Counter[tuple[str, str, str]] = Counter()
    for r in usable:
        key = r.label if r.label != PlateLabel.EMPTY else f"empty/{r.evidence}"
        by_type[(r.dataset, r.plate_type, key)] += 1
    images: dict[str, set[str]] = defaultdict(set)
    for r in usable:
        key = r.label if r.label != PlateLabel.EMPTY else f"empty/{r.evidence}"
        images[f"{r.dataset}|{key}"].add(r.image_id)
    return {
        "plates_total": len(rows),
        "plates_too_small": sum(r.small for r in rows),
        "group_or_drawing": sum(r.group_of or r.depiction for r in rows),
        "by_split": {"|".join(k): v for k, v in sorted(table.items())},
        "by_type": {"|".join(k): v for k, v in sorted(by_type.items())},
        "distinct_images": {k: len(v) for k, v in sorted(images.items())},
        "complete_plate_boxes": sum(r.plates_complete for r in usable),
    }


KEYS = ("has_food", "empty/verified", "empty/food_boxed", "empty/none", "ambiguous")


def markdown(summary: dict[str, Any], meta: dict[str, Any], started: str) -> str:
    lines = [
        "# Plate census: has food / empty in public datasets (Module 4.2, Step A)",
        "",
        f"{started}; annotation files only, no images. A plate is *usable* if its short side is "
        f">= {MIN_REL_SIDE:.0%} of the image (Open Images) or >= {MIN_PX_SIDE:.0f} px (LVIS). "
        "Group boxes and drawings are left out.",
        "",
        "Labels come from the boxes: **has food** = a food box on the plate; "
        "**empty** = no food box touches it, split by evidence "
        "(**verified**: the image is confirmed to contain no food; "
        "**food_boxed**: food is boxed elsewhere in the image; **none**: nothing known); "
        "**ambiguous** = food only partly overlaps, or a cup or drink stands on a plate "
        "without food (not used).",
        "",
        f"Plate boxes found: {summary['plates_total']}; too small: {summary['plates_too_small']}; "
        f"group boxes or drawings: {summary['group_or_drawing']}; "
        "usable plates whose type is completely boxed in the image: "
        f"{summary['complete_plate_boxes']}.",
        "",
        "## Usable plates per split",
        "",
        "| Dataset | Split | " + " | ".join(KEYS) + " |",
        "|---|---|" + "---|" * len(KEYS),
    ]
    splits = sorted({tuple(k.split("|")[:2]) for k in summary["by_split"]})
    for ds, sp in splits:
        cells = [str(summary["by_split"].get(f"{ds}|{sp}|{k}", 0)) for k in KEYS]
        lines.append(f"| {ds} | {sp} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Usable plates per plate type (all splits)",
        "",
        "| Dataset | Type | " + " | ".join(KEYS) + " |",
        "|---|---|" + "---|" * len(KEYS),
    ]
    types = sorted({tuple(k.split("|")[:2]) for k in summary["by_type"]})
    for ds, ty in types:
        cells = [str(summary["by_type"].get(f"{ds}|{ty}|{k}", 0)) for k in KEYS]
        lines.append(f"| {ds} | {ty} | " + " | ".join(cells) + " |")
    lines += ["", "## Distinct images per label", "", "| Dataset / label | Images |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in summary["distinct_images"].items()]
    for ds in ("open_images", "lvis"):
        m = meta[ds]
        lines += ["", f"## {ds}: classes used", "",
                  f"- Plates: {', '.join(m['plate_classes'])}",
                  f"- Food ({len(m['food_classes'])}): {', '.join(m['food_classes'])}",
                  f"- Images with plates: {m['images_with_plates']}"]  # fmt: skip
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Count usable plate examples (CPU)")
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "plate_census")
    args = parser.parse_args()
    started = datetime.now(UTC).isoformat(timespec="seconds")
    oi, oi_meta = oi_rows(args.datasets / "openimages" / "annotations")
    lv, lv_meta = lvis_rows(args.datasets / "lvis" / "annotations")
    rows = oi + lv
    out_csv = args.datasets / "plates" / "census_plates.csv"
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([r.__dict__ for r in rows]).to_csv(out_csv, index=False)
    summary = summarise(rows)
    meta = {"open_images": oi_meta, "lvis": lv_meta}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps({"started": started, "summary": summary, "classes": meta}, indent=2) + "\n",
        encoding="utf-8",
    )
    args.out.with_suffix(".md").write_text(markdown(summary, meta, started), encoding="utf-8")
    print(markdown(summary, meta, started))
    print(f"plates written to {out_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
