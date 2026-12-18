"""Has-food / empty classifier on the clean test set (Module 4.2; CPU).

The clean test set (``<datasets>/plates/clean_test.csv``) holds test-split crops whose
label was checked by eye; each is scored twice, sharp and as its far-camera copy
(``*_lo.jpg``, 24-64 px). Reports accuracy and, for *empty*, precision and recall
(a false "empty" would later start a false idle timer) at the classifier's default
decision and at a stricter threshold on P(empty).

Writes ``<out>.md`` / ``<out>.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from ultralytics import YOLO

from restaurant_ai.core.paths import reports_dir

THRESHOLDS = (0.5, 0.7, 0.8, 0.9)


def score(truth: pd.Series, p_empty: pd.Series, threshold: float) -> dict[str, float]:
    pred_empty = p_empty >= threshold
    is_empty = truth == "empty"
    tp = int((pred_empty & is_empty).sum())
    fp = int((pred_empty & ~is_empty).sum())
    fn = int((~pred_empty & is_empty).sum())
    correct = int(((pred_empty & is_empty) | (~pred_empty & ~is_empty)).sum())
    return {
        "threshold": threshold,
        "n": len(truth),
        "accuracy": correct / len(truth),
        "empty_precision": tp / (tp + fp) if tp + fp else float("nan"),
        "empty_recall": tp / (tp + fn) if tp + fn else float("nan"),
        "false_empty": fp,
        "missed_empty": fn,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the plate classifier (CPU)")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--datasets", type=Path, default=Path("C:/Pinnacloid/datasets"))
    parser.add_argument("--device", default="cpu")
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "plate_classifier_eval"
    )
    args = parser.parse_args()
    root = args.datasets / "plates"
    clean = pd.read_csv(root / "clean_test.csv")
    model = YOLO(str(args.weights))
    names = model.names
    empty_idx = next(k for k, v in names.items() if v == "empty")
    rows: list[dict[str, Any]] = []
    for view, suffix in (("sharp", ".jpg"), ("far", "_lo.jpg")):
        files = [str(root / "yolo_cls" / f.replace(".jpg", suffix)) for f in clean.file]
        for i in range(0, len(files), 64):
            for f, r in zip(
                files[i : i + 64],
                model.predict(files[i : i + 64], imgsz=224, device=args.device, verbose=False),
                strict=True,
            ):
                rows.append({"file": f, "view": view, "p_empty": float(r.probs.data[empty_idx])})
    pred = pd.DataFrame(rows)
    pred["label"] = list(clean.label) * 2
    results = {
        view: [score(g.label, g.p_empty, t) for t in THRESHOLDS] for view, g in pred.groupby("view")
    }
    started = datetime.now(UTC).isoformat(timespec="seconds")
    payload = {
        "started": started,
        "weights": str(args.weights),
        "test": clean.label.value_counts().to_dict(),
        "results": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    pred.to_csv(args.out.with_suffix(".predictions.csv"), index=False)
    lines = [
        "# Plate classifier on the clean test set",
        "",
        f"{started}; weights `{args.weights}`; clean test set {payload['test']} "
        "(labels checked by eye); each crop sharp and as its far-camera copy (24-64 px).",
        "",
        "| View | P(empty) threshold | Accuracy | Empty precision | Empty recall "
        "| False empty | Missed empty |",
        "|---|---|---|---|---|---|---|",
    ]
    for view, items in results.items():
        for s in items:
            lines.append(
                f"| {view} | {s['threshold']} | {s['accuracy']:.1%} | {s['empty_precision']:.1%} | "
                f"{s['empty_recall']:.1%} | {s['false_empty']} | {s['missed_empty']} |"
            )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
