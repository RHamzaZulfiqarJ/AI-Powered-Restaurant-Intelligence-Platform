"""Module 1.2 — accuracy/agreement evaluation of YOLO26 variants on footage.

Measures, per model variant:
  * count accuracy against count-level ground truth (with uncertainty band),
  * false people on empty-restaurant frames,
  * agreement (precision/recall/F1 @ IoU 0.5) with a reference model,
  * duplicate person boxes (pairs with IoU > 0.7) — NMS vs NMS-free head,
  * keypoint usability for pose models (shoulders / hips / knees visible).

Usage:
    python scripts/evaluate/evaluate_models.py --labels data/ground_truth/public_mixkit_counts.csv \
        --video-dir data/raw/public_mixkit --extra-clip mixkit_4043-1080 \
        --out reports/benchmarks/model_accuracy
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.core.logging_setup import setup_logging
from restaurant_ai.core.settings import RuntimeSettings
from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.types import CocoClass, Detection
from restaurant_ai.detection.yolo import Frame, YoloDetector
from restaurant_ai.evaluation.benchmark import release_gpu_memory
from restaurant_ai.evaluation.counting import CountLabel, load_count_labels, score_counts
from restaurant_ai.evaluation.matching import MatchResult, duplicate_pairs, match_boxes
from restaurant_ai.evaluation.pose_quality import keypoint_visibility

logger = logging.getLogger("evaluate_models")

REFERENCE = ModelSpec(weights="yolo26x.pt", task=ModelTask.DETECT, imgsz=1280)


def read_frame(video: Path, index: int) -> Frame:
    capture = cv2.VideoCapture(str(video))
    try:
        capture.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, image = capture.read()
    finally:
        capture.release()
    if not ok or image is None:
        raise OSError(f"cannot read frame {index} of {video}")
    return np.ascontiguousarray(image)


def candidate_specs(
    imgsizes: list[int], *, with_half: bool = False, include: list[str] | None = None
) -> list[ModelSpec]:
    """All candidate variants; ``include`` keeps only specs whose name contains any substring."""
    modes = [(False, False), (True, False)] + ([(False, True)] if with_half else [])
    specs: list[ModelSpec] = []
    for task, sizes, suffix in (
        (ModelTask.DETECT, "nsmlx", ""),
        (ModelTask.POSE, "nsm", "-pose"),
    ):
        for size, imgsz, (nms_free, half) in itertools.product(sizes, imgsizes, modes):
            specs.append(
                ModelSpec(
                    weights=f"yolo26{size}{suffix}.pt",
                    task=task,
                    imgsz=imgsz,
                    nms_free=nms_free,
                    half=half,
                )
            )
    if include:
        specs = [s for s in specs if any(token in s.name for token in include)]
    return specs


def people_of(detector: YoloDetector, frame: Frame) -> list[Detection]:
    return list(detector.predict(frame).people)


def evaluate(
    spec: ModelSpec,
    frames: dict[tuple[str, int], Frame],
    labels: dict[tuple[str, int], CountLabel],
    reference: dict[tuple[str, int], list[Detection]],
) -> dict[str, object]:
    detector = YoloDetector(spec)
    detector.warmup()
    results = {key: detector.predict(frame) for key, frame in frames.items()}
    predictions = {key: list(result.people) for key, result in results.items()}
    furniture = results if spec.task is ModelTask.DETECT else {}
    del detector
    release_gpu_memory()

    count_score = score_counts((labels[k], len(predictions[k])) for k in labels)

    agreement = MatchResult.empty()
    per_clip_agreement: dict[str, MatchResult] = defaultdict(MatchResult.empty)
    for key, people in predictions.items():
        m = match_boxes([p.box for p in people], [r.box for r in reference[key]])
        agreement += m
        per_clip_agreement[key[0]] += m

    duplicates = sum(duplicate_pairs([p.box for p in people]) for people in predictions.values())

    row: dict[str, object] = {
        "model": spec.name,
        "task": spec.task.value,
        "count_accuracy": round(count_score.accuracy, 3),
        "count_mae": round(count_score.mean_abs_error, 3),
        "labelled_frames": count_score.frames,
        "false_people_on_empty": count_score.total_false_people_on_empty,
        "empty_frames": count_score.empty_frames,
        "ref_precision": round(agreement.precision, 3),
        "ref_recall": round(agreement.recall, 3),
        "ref_f1": round(agreement.f1, 3),
        "ref_recall_per_clip": {
            c: round(m.recall, 3) for c, m in sorted(per_clip_agreement.items())
        },
        "duplicate_person_pairs": duplicates,
        "people_detected_total": sum(len(p) for p in predictions.values()),
    }
    if spec.task is ModelTask.POSE:
        by_clip: dict[str, list[Detection]] = defaultdict(list)
        for (clip, _), people in predictions.items():
            by_clip[clip].extend(people)
        row["keypoints_all"] = keypoint_visibility(
            [p for people in predictions.values() for p in people]
        ).as_dict()
        row["keypoints_per_clip"] = {
            c: keypoint_visibility(v).as_dict() for c, v in sorted(by_clip.items())
        }
    else:
        row["mean_chairs_per_frame"] = round(
            float(np.mean([len(r.of_class(CocoClass.CHAIR)) for r in furniture.values()])), 2
        )
        row["mean_tables_per_frame"] = round(
            float(np.mean([len(r.of_class(CocoClass.DINING_TABLE)) for r in furniture.values()])), 2
        )
    logger.info(
        "%s: count acc %.2f, MAE %.2f, ref F1 %.3f, dup %d",
        spec.name,
        count_score.accuracy,
        count_score.mean_abs_error,
        agreement.f1,
        duplicates,
    )
    return row


def to_markdown(rows: list[dict[str, object]]) -> str:
    lines = [
        "| Model | Count acc | Count MAE | False ppl (empty) | Ref P | Ref R | Ref F1 | Dup pairs "
        "| Hip+knee visible |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        kp = r.get("keypoints_all")
        hip_knee = kp["hip_and_knee_rate"] if isinstance(kp, dict) else "—"
        cells = [
            r["model"],
            r["count_accuracy"],
            r["count_mae"],
            r["false_people_on_empty"],
            r["ref_precision"],
            r["ref_recall"],
            r["ref_f1"],
            r["duplicate_person_pairs"],
            hip_knee,
        ]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Module 1.2 accuracy/agreement evaluation")
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--video-dir", type=Path, required=True)
    parser.add_argument(
        "--extra-clip", nargs="*", default=[], help="Unlabelled clips (agreement only)"
    )
    parser.add_argument("--extra-frames", type=int, default=8)
    parser.add_argument("--imgsz", nargs="+", type=int, default=[640, 960])
    parser.add_argument("--out", type=Path, default=Path("reports/benchmarks/model_accuracy"))
    parser.add_argument("--half", action="store_true", help="Also evaluate FP16 (NMS) variants")
    parser.add_argument("--include", nargs="*", help="Only model names containing these substrings")
    args = parser.parse_args()

    setup_logging(RuntimeSettings(log_to_file=False))
    labels = {(lbl.clip, lbl.frame_index): lbl for lbl in load_count_labels(args.labels)}

    frames: dict[tuple[str, int], Frame] = {
        key: read_frame(args.video_dir / f"{key[0]}.mp4", key[1]) for key in labels
    }
    from restaurant_ai.evaluation.frames import sample_frames

    for clip in args.extra_clip:
        for sampled in sample_frames(args.video_dir / f"{clip}.mp4", args.extra_frames):
            frames[(clip, sampled.index)] = sampled.image
    logger.info("Evaluating on %d frames (%d labelled)", len(frames), len(labels))

    ref_detector = YoloDetector(REFERENCE)
    reference = {key: people_of(ref_detector, frame) for key, frame in frames.items()}
    del ref_detector
    release_gpu_memory()
    ref_score = score_counts((labels[k], len(reference[k])) for k in labels)
    logger.info("Reference %s count accuracy %.2f", REFERENCE.name, ref_score.accuracy)

    specs = candidate_specs(args.imgsz, with_half=args.half, include=args.include)
    if not specs:
        parser.error("no model variants match --include")
    rows = [evaluate(spec, frames, labels, reference) for spec in specs]

    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "reference_model": REFERENCE.name,
        "reference_count_accuracy": round(ref_score.accuracy, 3),
        "reference_count_mae": round(ref_score.mean_abs_error, 3),
        "frames_total": len(frames),
        "frames_labelled": len(labels),
        "clips": sorted({k[0] for k in frames}),
        "conf_threshold": 0.25,
        "notes": "Reference agreement is NOT accuracy: reference is a model, not ground truth.",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps({"meta": meta, "results": rows}, indent=2) + "\n", encoding="utf-8"
    )
    args.out.with_suffix(".md").write_text(
        f"# Model accuracy / agreement\n\n```json\n{json.dumps(meta, indent=2)}\n```\n\n"
        + to_markdown(rows),
        encoding="utf-8",
    )
    logger.info("Wrote %s(.json|.md)", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
