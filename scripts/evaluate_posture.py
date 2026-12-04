"""Module 2.4 — evaluate sitting / standing against labelled person crops. CPU only.

Each labelled person is classified four ways:

    frame         legs only, one frame                  (on the labelled detection)
    frame+motion  plus walking speed from its track     (on the labelled detection)
    frame@3fps    one frame + motion, at the nearest processed frame (no smoothing)
    track legs    legs only, smoothed over the track    (pipeline replay)
    track         legs + motion, smoothed over the track: the pipeline's output

The track methods replay the clip's detection log at the **production processing
rate** (``processing_fps`` of ``config/cameras.json``, 3 FPS), exactly as the
pipeline runs: counted people (confidence >= 0.25, duplicates removed), tracking,
posture smoothing. Labelled frames are not on that grid, so each label is read at the
nearest processed frame (at most half a frame interval away) from the person with the
best box overlap (IoU >= 0.5). A person the pipeline does not see there counts as
Unknown, which is what the pipeline would show.

Motion must be physical to be tested. It is used only on clips whose camera is
stable once its drift is compensated from the video frames (12933). Not on the
time-lapse clip (people move minutes per video second) and not on the handheld
clip, where translation-only compensation leaves seated people "moving" (measured:
median 0.17 box heights/s, 15 % above walking speed). ``--motion-everywhere``
overrides this, to show the effect.

Scored against ``data/ground_truth/*posture*.json``. Breakdowns: legs visible or not,
clip, view, leaning. Contradictions (sitting <-> standing) of the pipeline output are
written as review sheets (faces pixelated) to ``data/processed/posture_review/``.

Usage:
    python scripts/evaluate_posture.py [--labels data/ground_truth/public_mixkit_posture.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation.draw import AnnotationStyle, draw_people
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.camera import load_cameras_config
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.detection.types import BoundingBox, Detection
from restaurant_ai.evaluation.ground_truth import PostureLabel, load_posture_labels
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.evaluation.posture_scoring import PostureConfusion
from restaurant_ai.occupancy.counting import load_counting_config
from restaurant_ai.posture import (
    PostureConfig,
    PostureEstimate,
    PostureSmoother,
    classify,
    load_posture_config,
)
from restaurant_ai.tracking import CameraMotion, PeopleTracking, Track, load_tracking_config

METHODS = ("frame", "frame+motion", "frame@3fps", "track legs", "track")
STABLE = {"mixkit_12933-720"}  # stock clip characteristics (Module 2.3 report, section 1)
MIN_IOU = 0.5


@dataclass
class Outcome:
    label: PostureLabel
    detection: Detection
    predicted: dict[str, str]
    estimate: PostureEstimate  # frame+motion estimate on the labelled detection


@dataclass
class Processed:
    """One person in one processed frame of the replay."""

    detection: Detection
    track: Track | None
    smoothed: dict[str, str]  # "track legs" / "track"


def counted(record: DetectionRecord, min_conf: float) -> list[Detection]:
    people = [p.to_detection() for p in record.people if p.confidence >= min_conf]
    return list(remove_duplicates(people, load_dedup_config()).kept)


def replay(
    clip: str,
    log: list[DetectionRecord],
    stride: int,
    config: PostureConfig,
    min_conf: float,
    use_motion: bool,
) -> dict[int, list[Processed]]:
    native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
    tracking_config = load_tracking_config()
    tracking = PeopleTracking(tracking_config, native / stride)
    thresholds = config.default
    smoothers = {
        name: PostureSmoother(
            config.memory_seconds, config.motion_memory_seconds, min_votes=config.min_votes
        )
        for name in ("track legs", "track")
    }
    keep_s = tracking_config.lost_seconds + config.memory_seconds
    last_seen: dict[int, datetime] = {}
    camera = CameraMotion() if use_motion else None
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4")) if camera else None
    out: dict[int, list[Processed]] = {}
    try:
        for record in log[::stride]:
            offset = camera.update(reader.read(record.frame_index)) if camera and reader else None
            people = counted(record, min_conf)
            tracked = tracking.update(record.timestamp, people, camera_offset=offset)
            tracks = {id(t.detection): t for t in tracked}
            rows = []
            for det in people:
                track = tracks.get(id(det))
                speed = track.speed if track and use_motion else None
                smoothed = {"frame@3fps": classify(det, thresholds, speed=speed).posture.value}
                for name, est in (
                    ("track legs", classify(det, thresholds)),
                    ("track", classify(det, thresholds, speed=speed)),
                ):
                    if track is None:  # not (yet) tracked: the pipeline shows no posture
                        smoothed[name] = "unknown"
                    else:
                        result = smoothers[name].update(
                            track.track_id, record.timestamp, est, track.place_since
                        )
                        smoothed[name] = result.posture.value
                rows.append(Processed(det, track, smoothed))
            out[record.frame_index] = rows
            for t in tracked:
                last_seen[t.track_id] = record.timestamp
            active = {
                k for k, v in last_seen.items() if (record.timestamp - v).total_seconds() <= keep_s
            }
            for smoother in smoothers.values():
                smoother.forget(active)
    finally:
        if reader is not None:
            reader.close()
    return out


def nearest(
    processed: dict[int, list[Processed]], frame: int, box: BoundingBox
) -> Processed | None:
    """The replayed person at the processed frame nearest ``frame`` that overlaps ``box`` most."""
    best_frame = min(processed, key=lambda f: abs(f - frame))
    candidates = [(p.detection.box.iou(box), p) for p in processed[best_frame]]
    if not candidates:
        return None
    iou, person = max(candidates, key=lambda c: c[0])
    return person if iou >= MIN_IOU else None


def review_sheet(clip: str, outcomes: list[Outcome], path: Path) -> None:
    path.unlink(missing_ok=True)
    if not outcomes:
        return
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
    tiles = []
    try:
        for o in outcomes[:24]:
            image = reader.read(o.label.frame_index).copy()
            PrivacyFilter(BlurMethod.PIXELATE).apply(image, [o.detection])
            draw_people(image, [o.detection], AnnotationStyle(draw_confidence=False))
            b = o.detection.box
            pad = 0.15 * b.height
            region = image[
                max(0, int(b.y1 - pad)) : int(b.y2 + pad), max(0, int(b.x1 - pad)) : int(b.x2 + pad)
            ]
            crop = cv2.resize(region, (200, 280))
            f = o.estimate.features
            bend = "-" if f.bend is None else f"{f.bend:.0f}"
            text = f"{o.label.posture[:5]}>{o.predicted['track'][:5]} b{bend}"
            cv2.putText(crop, text, (3, 272), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
            tiles.append(crop)
    finally:
        reader.close()
    while len(tiles) % 6:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[k : k + 6]) for k in range(0, len(tiles), 6)]
    cv2.imwrite(str(path), np.vstack(rows))


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate sitting / standing (CPU)")
    gt = data_dir() / "ground_truth" / "public_mixkit_posture.json"
    parser.add_argument("--labels", type=Path, default=gt)
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "posture_eval")
    parser.add_argument(
        "--motion-everywhere", action="store_true", help="Use motion on every clip (diagnostic)"
    )
    parser.add_argument("--fps", type=float, help="Processing rate (default: cameras.json)")
    args = parser.parse_args()
    if not args.labels.is_file():
        sys.exit(f"No posture labels at {args.labels}. Label with scripts/label_posture.py first.")
    labels = load_posture_labels(args.labels)
    config = load_posture_config()
    processing_fps = args.fps or load_cameras_config().cameras[0].processing_fps
    min_conf = load_counting_config().min_confidence
    review = data_dir() / "processed" / "posture_review"
    review.mkdir(parents=True, exist_ok=True)

    outcomes: list[Outcome] = []
    missing = not_seen = 0
    for clip in sorted({c.clip for c in labels.crops}):
        log = read_detection_log(args.root / clip / "detections.jsonl")
        native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
        stride = max(1, round(native / processing_fps))
        use_motion = args.motion_everywhere or clip in STABLE
        processed = replay(clip, log, stride, config, min_conf, use_motion)
        by_frame = {r.frame_index: r for r in log}
        clip_outcomes = []
        for label in labels.for_clip(clip):
            record = by_frame.get(label.frame_index)
            exact = next(
                (d for d in counted(record, min_conf) if d.box.as_tuple() == label.box), None
            ) if record else None  # fmt: skip
            if exact is None:
                missing += 1  # log regenerated since labelling: box no longer present
                continue
            person = nearest(processed, label.frame_index, BoundingBox(*label.box))
            speed = person.track.speed if person and person.track and use_motion else None
            with_motion = classify(exact, config.default, speed=speed)
            predicted = {
                "frame": classify(exact, config.default).posture.value,
                "frame+motion": with_motion.posture.value,
            }
            if person is None:
                not_seen += 1
            for name in ("frame@3fps", "track legs", "track"):
                predicted[name] = person.smoothed[name] if person else "unknown"
            clip_outcomes.append(Outcome(label, exact, predicted, with_motion))
        outcomes += clip_outcomes
        wrong = [
            o
            for o in clip_outcomes
            if {o.label.posture, o.predicted["track"]} == {"sitting", "standing"}
        ]
        review_sheet(clip, wrong, review / f"{clip}_contradictions.jpg")

    def confusion(items: list[Outcome], method: str) -> PostureConfusion:
        c = PostureConfusion()
        for o in items:
            c.add(o.label.posture, o.predicted[method])
        return c

    groups: dict[str, list[Outcome]] = defaultdict(list)
    for o in outcomes:
        groups["all"].append(o)
        legs = "legs visible" if o.estimate.features.legs_visible else "legs hidden"
        groups[legs].append(o)
        groups[f"clip {o.label.clip}"].append(o)
        if o.label.view:
            groups[f"view {o.label.view}"].append(o)
        if o.label.leaning:
            groups["leaning"].append(o)
    results = {
        name: {m: confusion(items, m).as_dict() for m in METHODS} for name, items in groups.items()
    }
    reasons: dict[str, int] = defaultdict(int)
    for o in outcomes:
        if o.predicted["frame+motion"] == "unknown":
            reasons[o.estimate.reason] += 1

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "labels": str(args.labels),
        "processing_fps": processing_fps,
        "motion_on": sorted({c.clip for c in labels.crops} if args.motion_everywhere else STABLE),
        "labels_not_found_in_logs": missing,
        "labels_not_seen_by_pipeline": not_seen,
        "config": config.model_dump(),
        "results": results,
        "unknown_reasons_frame_motion": dict(reasons),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    def cell(v: object) -> str:
        return "-" if v is None else str(v)

    lines = [
        "# Posture evaluation (Module 2.4)",
        "",
        f"Labels: `{args.labels.name}`: {len(outcomes)} people ({missing} not found in the "
        f"current logs). Track methods replayed at {processing_fps:g} FPS; {not_seen} labelled "
        "people not seen by the pipeline at the nearest processed frame (counted as Unknown). "
        f"Motion used on: {', '.join(report['motion_on'])}. "  # type: ignore[arg-type]
        "Truth `unknown` = the labeller could not tell.",
        "",
        "| Group | Method | Labelled | Sitting acc. | Standing acc. | Unknown rate "
        "| Decided precision | Contradictions |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, by_method in results.items():
        for m, r in by_method.items():
            lines.append(
                f"| {name} | {m} | {r['labelled']} | {cell(r['sitting_accuracy'])} "
                f"| {cell(r['standing_accuracy'])} | {cell(r['unknown_rate'])} "
                f"| {cell(r['decided_precision'])} | {r['contradictions']} |"
            )
    lines += ["", "Confusion matrix (all, track): rows = truth, columns = predicted", ""]
    lines += ["| truth \\ predicted | sitting | standing | unknown |", "|---|---|---|---|"]
    matrix = results["all"]["track"]["matrix"]
    for t, row in matrix.items():  # type: ignore[attr-defined]
        lines.append(f"| {t} | {row['sitting']} | {row['standing']} | {row['unknown']} |")
    lines += ["", "Why frame+motion said Unknown: " + ", ".join(
        f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])
    )]  # fmt: skip
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
