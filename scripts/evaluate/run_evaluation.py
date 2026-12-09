"""Module 1.7 — evaluation runner: score system outputs against ground truth.

CPU only. Reads detection logs written by ``scripts/run/run_detection.py`` (the model is
not run) and whichever ground-truth files are given:

    --counts  CSV   people counts      -> count accuracy / MAE, raw and smoothed (1.5)
    --boxes   JSON  person boxes       -> detection precision / recall / F1 (1.4)
    --tables  CSV   table states       -> occupancy metrics; needs --table-predictions (Phase 2)

Every result records the SHA-256 of the ground-truth files and logs it was computed
from, so a number in a report can always be traced to the exact data behind it.

Usage:
    python scripts/evaluate/run_evaluation.py --name public_mixkit
        --counts data/ground_truth/public_mixkit_counts.csv
    python scripts/evaluate/run_evaluation.py --name lab1 --boxes data/ground_truth/lab1_boxes.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.detection.types import BoundingBox
from restaurant_ai.evaluation.counting import load_count_labels, replay_counts, score_counts
from restaurant_ai.evaluation.ground_truth import load_box_labels, load_table_state_labels
from restaurant_ai.evaluation.matching import MatchResult, match_boxes_with_ignore
from restaurant_ai.evaluation.table_scoring import score_table_states
from restaurant_ai.occupancy.counting import load_counting_config

logger = logging.getLogger("run_evaluation")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Logs:
    """Lazy access to ``<root>/<clip>/detections.jsonl``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._cache: dict[str, dict[int, DetectionRecord] | None] = {}
        self.used: dict[str, str] = {}

    def path(self, clip: str) -> Path:
        return self.root / clip / "detections.jsonl"

    def get(self, clip: str) -> dict[int, DetectionRecord] | None:
        if clip not in self._cache:
            path = self.path(clip)
            if path.is_file():
                self._cache[clip] = {r.frame_index: r for r in read_detection_log(path)}
                self.used[clip] = sha256(path)
            else:
                self._cache[clip] = None
        return self._cache[clip]


def evaluate_counts(path: Path, logs: Logs) -> dict[str, object]:
    config = load_counting_config()
    labels = load_count_labels(path)
    clips: dict[str, object] = {}
    for clip in sorted({lab.clip for lab in labels}):
        log = logs.get(clip)
        clip_labels = [lab for lab in labels if lab.clip == clip]
        if log is None:
            clips[clip] = {"skipped": "no detection log", "labels": len(clip_labels)}
            continue
        records = [log[i] for i in sorted(log)]
        replay = replay_counts(
            records,
            min_confidence=config.min_confidence,
            duplicate_iou=config.duplicate_iou,
            window_s=config.window_seconds,
            max_gap_s=config.max_gap_seconds,
        )
        index = {r.frame_index: i for i, r in enumerate(records)}
        present = [lab for lab in clip_labels if lab.frame_index in index]
        result: dict[str, object] = {"labels": len(clip_labels), "scored": len(present)}
        if len(present) < len(clip_labels):
            result["missing_frames"] = sorted(
                lab.frame_index for lab in clip_labels if lab.frame_index not in index
            )
        for name, series in (("raw", replay.raw), ("smoothed", replay.smoothed)):
            score = score_counts((lab, series[index[lab.frame_index]]) for lab in present)
            result[name] = {
                "within_band": score.within_band,
                "accuracy": round(score.accuracy, 4),
                "mae": round(score.mean_abs_error, 3),
            }
        clips[clip] = result
    return {
        "file": str(path),
        "sha256": sha256(path),
        "config": config.model_dump(),
        "clips": clips,
    }


def evaluate_boxes(path: Path, logs: Logs, iou: float) -> dict[str, object]:
    min_conf = load_counting_config().min_confidence
    labels = load_box_labels(path)
    clips: dict[str, object] = {}
    total = MatchResult.empty()
    for clip in sorted({f.clip for f in labels.frames}):
        frames = labels.for_clip(clip)
        log = logs.get(clip)
        if log is None:
            clips[clip] = {"skipped": "no detection log", "frames": len(frames)}
            continue
        missing = sorted(i for i in frames if i not in log)
        result = MatchResult.empty()
        for i, gt in frames.items():
            if i not in log:
                continue
            preds = [BoundingBox(*p.box) for p in log[i].people if p.confidence >= min_conf]
            result = result + match_boxes_with_ignore(
                preds, gt.people_boxes(), gt.ignore_boxes(), iou_threshold=iou
            )
        total = total + result
        clips[clip] = {
            "frames": len(frames) - len(missing),
            "prefilled_frames": sum(f.prefilled for f in frames.values()),
            "missing_frames": missing,
            **match_summary(result),
        }
    return {
        "file": str(path),
        "sha256": sha256(path),
        "iou_threshold": iou,
        "min_confidence": min_conf,
        "clips": clips,
        "total": match_summary(total),
    }


def match_summary(m: MatchResult) -> dict[str, object]:
    return {
        "tp": m.true_positives,
        "fp": m.false_positives,
        "fn": m.false_negatives,
        "precision": round(m.precision, 4),
        "recall": round(m.recall, 4),
        "f1": round(m.f1, 4),
        "mean_iou": round(sum(m.matched_ious) / len(m.matched_ious), 3) if m.matched_ious else None,
    }


def to_markdown(report: dict[str, object]) -> str:
    lines = [f"# Evaluation - {report['name']}", "", f"Generated {report['generated_at']}.", ""]
    counts = report.get("counts")
    if isinstance(counts, dict):
        lines += [
            "## People counts",
            "",
            f"Labels `{counts['file']}` (sha256 `{str(counts['sha256'])[:12]}`). "
            "Correct = inside the certain..certain+uncertain band.",
            "",
            "| Clip | Scored | Raw within band | Raw MAE | Smoothed within band | Smoothed MAE |",
            "|---|---|---|---|---|---|",
        ]
        for clip, r in counts["clips"].items():
            if "skipped" in r:
                lines.append(f"| {clip} | {r['skipped']} | | | | |")
                continue
            raw, sm = r["raw"], r["smoothed"]
            lines.append(
                f"| {clip} | {r['scored']} | {raw['within_band']}/{r['scored']} | {raw['mae']} "
                f"| {sm['within_band']}/{r['scored']} | {sm['mae']} |"
            )
        lines.append("")
    boxes = report.get("boxes")
    if isinstance(boxes, dict):
        lines += [
            "## Person detection (box level)",
            "",
            f"Labels `{boxes['file']}` (sha256 `{str(boxes['sha256'])[:12]}`); IoU >= "
            f"{boxes['iou_threshold']}; detections with confidence >= {boxes['min_confidence']}.",
            "",
            "| Clip | Frames | Prefilled | TP | FP | FN | Precision | Recall | F1 | Mean IoU |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for clip, r in boxes["clips"].items():
            if "skipped" in r:
                lines.append(f"| {clip} | {r['skipped']} | | | | | | | | |")
                continue
            lines.append(
                f"| {clip} | {r['frames']} | {r['prefilled_frames']} | {r['tp']} | {r['fp']} "
                f"| {r['fn']} | {r['precision']} | {r['recall']} | {r['f1']} | {r['mean_iou']} |"
            )
        t = boxes["total"]
        lines += [
            f"| **Total** | | | {t['tp']} | {t['fp']} | {t['fn']} | **{t['precision']}** "
            f"| **{t['recall']}** | **{t['f1']}** | {t['mean_iou']} |",
            "",
        ]
    tables = report.get("tables")
    if isinstance(tables, dict):
        s = tables["score"]
        lines += [
            "## Table states",
            "",
            "| Metric | Value |",
            "|---|---|",
            *(f"| {k} | {v} |" for k, v in s.items() if k != "confusion"),
            "",
        ]
    lines += ["## Provenance", "", "| Detection log | sha256 |", "|---|---|"]
    lines += [f"| {clip} | `{digest[:12]}` |" for clip, digest in report["logs"].items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Score system outputs against ground truth")
    parser.add_argument("--name", required=True, help="Name of this evaluation (report file name)")
    parser.add_argument("--counts", type=Path)
    parser.add_argument("--boxes", type=Path)
    parser.add_argument("--iou", type=float, default=0.5)
    parser.add_argument("--tables", type=Path)
    parser.add_argument("--table-predictions", type=Path)
    parser.add_argument(
        "--detections-root", type=Path, default=data_dir() / "processed" / "detections"
    )
    parser.add_argument("--out-dir", type=Path, default=reports_dir() / "benchmarks" / "evaluation")
    args = parser.parse_args()
    if not (args.counts or args.boxes or args.tables):
        parser.error("give at least one of --counts, --boxes, --tables")
    if bool(args.tables) != bool(args.table_predictions):
        parser.error("--tables and --table-predictions go together")

    logs = Logs(args.detections_root)
    report: dict[str, object] = {
        "name": args.name,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if args.counts:
        report["counts"] = evaluate_counts(args.counts, logs)
    if args.boxes:
        report["boxes"] = evaluate_boxes(args.boxes, logs, args.iou)
    if args.tables:
        score = score_table_states(
            load_table_state_labels(args.tables), load_table_state_labels(args.table_predictions)
        )
        report["tables"] = {
            "labels": str(args.tables),
            "labels_sha256": sha256(args.tables),
            "predictions": str(args.table_predictions),
            "predictions_sha256": sha256(args.table_predictions),
            "score": score.as_dict(),
        }
    report["logs"] = dict(sorted(logs.used.items()))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / args.name
    out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    markdown = to_markdown(report)
    out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    # Console may not be UTF-8 (Windows cp1252 when piped): never fail on output.
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
