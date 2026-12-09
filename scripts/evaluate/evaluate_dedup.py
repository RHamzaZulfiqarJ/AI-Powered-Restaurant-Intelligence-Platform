"""Module 2.2 — measure duplicates and evaluate pose-aware duplicate removal.

CPU only. Needs detection logs **with keypoints** (schema v2, written by
``run_detection.py`` from Module 2.2 on). For each clip it reports:

* overlapping pairs and the verdict for each (duplicate / distinct / undecided)
* people removed if the filter were enabled
* effect on box precision/recall (human box labels) and on count accuracy (count labels)
* review sheets per verdict in ``data/processed/dedup_review/`` (faces pixelated,
  skeletons drawn), for visual confirmation that removed boxes really are duplicates

Usage:
    python scripts/evaluate/evaluate_dedup.py
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation.draw import AnnotationStyle, draw_people
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.dedup import (
    DedupConfig,
    PairDecision,
    Verdict,
    decide,
    load_dedup_config,
    remove_duplicates,
)
from restaurant_ai.detection.records import read_detection_log
from restaurant_ai.detection.types import Detection
from restaurant_ai.evaluation.counting import load_count_labels, replay_counts, score_counts
from restaurant_ai.evaluation.ground_truth import load_box_labels
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.evaluation.matching import MatchResult, match_boxes_with_ignore
from restaurant_ai.occupancy.counting import load_counting_config

CLIPS = ("mixkit_4385-1080", "mixkit_12933-720", "mixkit_4043-1080")
SHEET_PAIRS = 12

Pair = tuple[int, Detection, Detection, PairDecision]


def tile(reader: FrameReader, pair: Pair) -> np.ndarray:
    frame_index, a, b, d = pair
    image = reader.read(frame_index).copy()
    PrivacyFilter(BlurMethod.PIXELATE).apply(image, [a, b])
    draw_people(image, [a], AnnotationStyle(box_color=(0, 220, 0), draw_confidence=False))
    draw_people(image, [b], AnnotationStyle(box_color=(0, 0, 255), draw_confidence=False))
    x1 = int(min(a.box.x1, b.box.x1)) - 30
    y1 = int(min(a.box.y1, b.box.y1)) - 30
    x2 = int(max(a.box.x2, b.box.x2)) + 30
    y2 = int(max(a.box.y2, b.box.y2)) + 30
    crop = image[max(0, y1) : y2, max(0, x1) : x2]
    crop = cv2.resize(crop, (260, max(1, int(260 * crop.shape[0] / max(1, crop.shape[1])))))[:320]
    crop = cv2.copyMakeBorder(crop, 0, 340 - crop.shape[0], 0, 0, cv2.BORDER_CONSTANT)
    dist = "-" if d.keypoint_distance is None else f"{d.keypoint_distance:.2f}"
    text = f"f{frame_index} kp{d.shared_keypoints} d{dist} c{d.containment:.2f}"
    cv2.putText(crop, text, (3, 334), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
    return crop


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate pose-aware duplicate removal")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "dedup_eval")
    args = parser.parse_args()

    base = load_dedup_config()
    config = DedupConfig(**{**base.model_dump(), "enabled": True})  # evaluate as if enabled
    counting = load_counting_config()
    gt = data_dir() / "ground_truth"
    count_labels = load_count_labels(gt / "public_mixkit_counts.csv")
    box_labels = load_box_labels(gt / "public_mixkit_boxes.json")
    review_dir = data_dir() / "processed" / "dedup_review"
    review_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(0)  # noqa: S311 - reproducible sampling for review sheets, not security

    rows = []
    for clip in CLIPS:
        log = read_detection_log(args.root / clip / "detections.jsonl")
        if not any(p.keypoints is not None for r in log for p in r.people):
            sys.exit(f"{clip}: log has no keypoints (schema v1). Re-run run_detection.py first.")
        verdicts: Counter[str] = Counter()
        reasons: Counter[str] = Counter()
        pairs: dict[Verdict, list[Pair]] = {v: [] for v in Verdict}
        removed = 0
        for record in log:
            people = [p.to_detection() for p in record.people]
            for i, a in enumerate(people):
                for b in people[i + 1 :]:
                    hi, lo = (a, b) if a.confidence >= b.confidence else (b, a)
                    d = decide(hi, lo, config)
                    if d is not None:
                        verdicts[d.verdict.value] += 1
                        reasons[d.reason] += 1
                        pairs[d.verdict].append((record.frame_index, hi, lo, d))
            removed += len(remove_duplicates(people, config).removed)

        # effect on box precision/recall (human labels) and on counts
        frames = box_labels.for_clip(clip)
        by_frame = {r.frame_index: r for r in log}
        before, after = MatchResult.empty(), MatchResult.empty()
        for i, gt_frame in frames.items():
            people = [p.to_detection() for p in by_frame[i].people]
            people = [p for p in people if p.confidence >= counting.min_confidence]
            kept = list(remove_duplicates(people, config).kept)
            refs, ign = gt_frame.people_boxes(), gt_frame.ignore_boxes()
            before = before + match_boxes_with_ignore([p.box for p in people], refs, ign)
            after = after + match_boxes_with_ignore([p.box for p in kept], refs, ign)
        labels = [lab for lab in count_labels if lab.clip == clip]
        index = {r.frame_index: k for k, r in enumerate(log)}
        count_effect = {}
        for name, dd in (("without", None), ("with", config)):
            replay = replay_counts(
                log, min_confidence=counting.min_confidence, duplicate_iou=counting.duplicate_iou,
                window_s=counting.window_seconds, dedup=dd,
            )  # fmt: skip
            score = score_counts(
                (lab, replay.raw[index[lab.frame_index]])
                for lab in labels
                if lab.frame_index in index
            )
            count_effect[name] = {
                "within_band": score.within_band,
                "scored": score.frames,
                "mae": round(score.mean_abs_error, 3),
                "mean_count": round(float(np.mean(replay.raw)), 3),
            }

        reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
        try:
            for verdict, items in pairs.items():
                if not items:
                    continue
                sample = sorted(rng.sample(items, min(SHEET_PAIRS, len(items))), key=lambda p: p[0])
                tiles = [tile(reader, p) for p in sample]
                while len(tiles) % 6:
                    tiles.append(np.zeros_like(tiles[0]))
                sheet = np.vstack([np.hstack(tiles[k : k + 6]) for k in range(0, len(tiles), 6)])
                cv2.imwrite(str(review_dir / f"{clip}_{verdict.value}.jpg"), sheet)
        finally:
            reader.close()

        rows.append(
            {
                "clip": clip,
                "frames": len(log),
                "people": sum(len(r.people) for r in log),
                "overlapping_pairs": sum(verdicts.values()),
                "verdicts": dict(verdicts),
                "reasons": dict(reasons),
                "would_remove": removed,
                "boxes_labelled_frames": len(frames),
                "boxes_before": {"tp": before.true_positives, "fp": before.false_positives,
                                 "fn": before.false_negatives},
                "boxes_after": {"tp": after.true_positives, "fp": after.false_positives,
                                "fn": after.false_negatives},
                "counts": count_effect,
            }
        )  # fmt: skip

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "config": config.model_dump(),
        "results": rows,
        "review_sheets": str(review_dir),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Duplicate removal evaluation (Module 2.2)",
        "",
        f"Config (evaluated as enabled): containment >= {config.containment}, IoU >= {config.iou}, "
        f"keypoints conf >= {config.keypoint_confidence}, >= {config.min_shared_keypoints} shared, "
        f"max distance {config.max_keypoint_distance}.",
        "",
        "| Clip | People | Overlapping pairs | Duplicate | Distinct | Undecided | Would remove "
        "| Box TP/FP/FN before -> after | Count within band (raw) before -> after |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        v, b0, b1, c = r["verdicts"], r["boxes_before"], r["boxes_after"], r["counts"]
        box = f"{b0['tp']}/{b0['fp']}/{b0['fn']} -> {b1['tp']}/{b1['fp']}/{b1['fn']}"
        if not r["boxes_labelled_frames"]:
            box = "no labels"
        cnt = (
            f"{c['without']['within_band']}/{c['without']['scored']} -> "
            f"{c['with']['within_band']}/{c['with']['scored']}"
            if c["without"]["scored"]
            else "no labels"
        )
        lines.append(
            f"| {r['clip']} | {r['people']} | {r['overlapping_pairs']} | {v.get('duplicate', 0)} "
            f"| {v.get('distinct', 0)} | {v.get('undecided', 0)} | {r['would_remove']} | {box} "
            f"| {cnt} |"
        )
    lines += ["", f"Review sheets (git-ignored, faces pixelated): `{review_dir}`"]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
