"""Module 1.5 — evaluate the people-count rule and smoothing window on detection logs.

CPU only: replays ``detections.jsonl`` files written by ``scripts/run_detection.py``
(no model is run). For each clip, confidence threshold and smoothing window it reports:

* labelled frames within the ground-truth band and count MAE
  (``data/ground_truth/public_mixkit_counts.csv``; smoothing is causal, as live)
* flicker: count changes per minute
* duplicate merges performed by the count rule

Usage:
    python scripts/evaluate_counting.py
    python scripts/evaluate_counting.py --logs data/processed/detections/*/detections.jsonl
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.evaluation.counting import (
    CountLabel,
    changes_per_minute,
    load_count_labels,
    score_counts,
)
from restaurant_ai.occupancy.counting import CountSmoother, count_people, load_counting_config

WINDOWS = (0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0)
CONFIDENCES = (0.25, 0.3, 0.35, 0.4)


def evaluate(
    clip: str,
    log: list[DetectionRecord],
    labels: dict[int, CountLabel],
    *,
    min_confidence: float,
    duplicate_iou: float,
    window: float,
) -> dict[str, object]:
    smoother = CountSmoother(window)
    raw_all, smoothed_all, merges = [], [], 0
    for record in log:
        boxes = [p.box for p in record.people]
        confs = [p.confidence for p in record.people]
        raw = count_people(boxes, confs, min_confidence=min_confidence, duplicate_iou=duplicate_iou)
        merges += sum(c >= min_confidence for c in confs) - raw
        raw_all.append(raw)
        smoothed_all.append(smoother.update(record.timestamp, raw).smoothed)
    pairs = [(labels[r.frame_index], s) for r, s in zip(log, smoothed_all, strict=True)
             if r.frame_index in labels]  # fmt: skip
    score = score_counts(pairs) if pairs else None
    return {
        "clip": clip,
        "min_confidence": min_confidence,
        "window_s": window,
        "frames": len(log),
        "labelled": len(pairs),
        "within_band": score.within_band if score else None,
        "mae": round(score.mean_abs_error, 3) if score else None,
        "changes_per_min": round(changes_per_minute([r.timestamp for r in log], smoothed_all), 1),
        "mean_count": round(sum(smoothed_all) / len(smoothed_all), 2),
        "duplicate_merges": merges,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate people counting on detection logs")
    parser.add_argument(
        "--logs", nargs="+", type=Path,
        default=sorted((data_dir() / "processed" / "detections").glob("*/detections.jsonl")),
    )  # fmt: skip
    parser.add_argument(
        "--labels", type=Path, default=data_dir() / "ground_truth" / "public_mixkit_counts.csv"
    )
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "counting_eval")
    args = parser.parse_args()
    if not args.logs:
        parser.error("no detection logs found; run scripts/run_detection.py first")

    config = load_counting_config()
    all_labels = load_count_labels(args.labels)
    rows: list[dict[str, object]] = []
    for path in args.logs:
        clip = path.parent.name
        log = read_detection_log(path)
        labels = {lab.frame_index: lab for lab in all_labels if lab.clip == clip}
        for conf in CONFIDENCES:
            for window in WINDOWS:
                rows.append(
                    evaluate(clip, log, labels, min_confidence=conf,
                             duplicate_iou=config.duplicate_iou, window=window)
                )  # fmt: skip

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "labels": str(args.labels),
        "duplicate_iou": config.duplicate_iou,
        "configured": {"min_confidence": config.min_confidence, "window_s": config.window_seconds},
        "results": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    def cell(v: object) -> str:
        return "-" if v is None else str(v)

    header = [
        "| Clip | Min conf | Window s | Labelled within band | MAE | Changes / min "
        "| Mean count | Duplicate merges |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def table(selected: list[dict[str, object]]) -> list[str]:
        out = list(header)
        for r in selected:
            band = f"{r['within_band']}/{r['labelled']}" if r["labelled"] else "-"
            out.append(
                f"| {r['clip']} | {r['min_confidence']} | {r['window_s']} | {band} "
                f"| {cell(r['mae'])} | {r['changes_per_min']} | {r['mean_count']} "
                f"| {r['duplicate_merges']} |"
            )
        return out

    lines = [
        "# People counting evaluation",
        "",
        f"- Logs: {', '.join(p.parent.name for p in args.logs)}",
        f"- Labels: `{args.labels.name}` (correct = inside certain..certain+uncertain band)",
        "- Smoothing is causal (only past frames), exactly as in the live pipeline.",
        f"- Duplicate rule: IoU > {config.duplicate_iou} with a higher-confidence box.",
        f"- Configured: min_confidence {config.min_confidence}, window {config.window_seconds} s",
        "- Full grid (all thresholds x windows) in the JSON file.",
        "",
        f"## Smoothing window (min confidence {config.min_confidence})",
        "",
        *table([r for r in rows if r["min_confidence"] == config.min_confidence]),
        "",
        f"## Confidence threshold (window 0 = raw, and {config.window_seconds} s)",
        "",
        *table([r for r in rows if r["window_s"] in (0.0, config.window_seconds)]),
    ]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
