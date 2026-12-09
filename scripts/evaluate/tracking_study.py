"""Module 2.3 — tracking and processing-rate study (I-09). CPU only.

Replays the detection logs (schema v2) through the tracker at several processing
rates and reports identity stability, fragmentation and stationarity:

* **tracks**: confirmed track ids; ids lasting >= 2 s; mean track duration
* **interior births / min**: tracks that start away from the frame edges after the
  first frame. People enter at an edge or from behind something; a track born in
  the middle of the room is mostly a *restarted* identity (fragmentation / ID switch).
  It is a proxy: there are no identity labels for the stock clips.
* **coverage**: share of counted detections that belong to a confirmed track
* **stationarity** (clip 12933, layout ``stock_12933``): share of observations
  flagged stationary for the two seated diners versus everyone else. Camera drift is
  compensated (phase correlation on the video frames).

Review sheets with track ids (faces pixelated) go to ``data/processed/tracking_review/``.

Usage:
    python scripts/evaluate/tracking_study.py
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.detection.types import Detection
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.occupancy.counting import load_counting_config
from restaurant_ai.table_mapping import CameraLayout, load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.tracking import (
    CameraMotion,
    PeopleTracking,
    TrackerType,
    TrackingConfig,
    load_tracking_config,
)

CLIPS = {  # clip -> (camera description, layout file id or None, use for stationarity)
    "mixkit_4385-1080": ("fixed camera, time-lapse", None, False),
    "mixkit_12933-720": ("eye level, slow drift (<= 33 px/s), real time", "stock_12933", True),
    "mixkit_4043-1080": ("handheld (20-60 px/s), crowded bar, real time", None, False),
}
RATES = (1.0, 2.0, 3.0, 5.0, None)  # None = every frame
LOST = (1.0, 2.0, 4.0)
EDGE = 0.04  # fraction of width/height counted as "at the frame edge"
SHEET_TIMES = 5


@dataclass
class Run:
    clip: str
    tracker: str
    fps: float
    lost_seconds: float
    tracks: int
    tracks_2s: int
    mean_duration_s: float
    interior_births_per_min: float
    coverage: float
    stationary_seated: float | None
    stationary_other: float | None
    seat_ids: dict[str, int] | None


DEDUP = load_dedup_config()


def counted_people(record: DetectionRecord, min_conf: float) -> list[Detection]:
    people = [p.to_detection() for p in record.people if p.confidence >= min_conf]
    return list(remove_duplicates(people, DEDUP).kept)


def offsets_for(clip: str, frames: list[int]) -> dict[int, tuple[float, float]]:
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
    camera = CameraMotion()
    try:
        return {i: camera.update(reader.read(i)) for i in frames}
    finally:
        reader.close()


def seat_of(det: Detection, layout: CameraLayout, w: int, h: int) -> str | None:
    b = det.box
    x, y = (b.x1 + b.x2) / 2 / w, (b.y1 + 0.6 * b.height) / h  # box anchor (2.1 fallback)
    for table in layout.tables:
        for seat in table.seats:
            if seat.polygon.contains(x, y):
                return seat.id
    return None


def run(
    clip: str,
    log: list[DetectionRecord],
    stride: int,
    fps: float,
    config: TrackingConfig,
    offsets: dict[int, tuple[float, float]] | None,
    layout: CameraLayout | None,
    min_conf: float,
    size: tuple[int, int],
) -> tuple[Run, dict[int, list[tuple[int, Detection, bool]]]]:
    w, h = size
    tracking = PeopleTracking(config, fps)
    history: dict[int, list[tuple[int, Detection, bool]]] = defaultdict(list)
    first = log[0].frame_index
    counted = tracked = 0
    still = {"seated": [0, 0], "other": [0, 0]}
    seat_ids: dict[str, set[int]] = defaultdict(set)
    for record in log[::stride]:
        people = counted_people(record, min_conf)
        offset = offsets.get(record.frame_index) if offsets else None
        tracks = tracking.update(record.timestamp, people, camera_offset=offset)
        counted += len(people)
        tracked += len(tracks)
        for t in tracks:
            history[t.track_id].append((record.frame_index, t.detection, t.is_stationary))
            if layout is not None:
                seat = seat_of(t.detection, layout, w, h)
                key = "seated" if seat else "other"
                if seat:
                    seat_ids[seat].add(t.track_id)
                if t.age_seconds >= config.stationary_window_seconds:  # judged only when possible
                    still[key][0] += int(t.is_stationary)
                    still[key][1] += 1
    duration_min = (log[-1].timestamp - log[0].timestamp).total_seconds() / 60
    durations = [(v[-1][0] - v[0][0]) / (fps * stride) for v in history.values()]
    interior = 0
    for v in history.values():
        frame, det, _ = v[0]
        b = det.box
        at_edge = (
            b.x1 < EDGE * w or b.y1 < EDGE * h or b.x2 > (1 - EDGE) * w or b.y2 > (1 - EDGE) * h
        )
        interior += int(frame != first and not at_edge)

    def share(key: str) -> float | None:
        n = still[key][1]
        return round(still[key][0] / n, 3) if layout is not None and n else None

    return (
        Run(
            clip=clip,
            tracker=config.tracker.value,
            fps=round(fps, 2),
            lost_seconds=config.lost_seconds,
            tracks=len(history),
            tracks_2s=sum(d >= 2 for d in durations),
            mean_duration_s=round(statistics.fmean(durations), 2) if durations else 0.0,
            interior_births_per_min=round(interior / duration_min, 1),
            coverage=round(tracked / counted, 3) if counted else 0.0,
            stationary_seated=share("seated"),
            stationary_other=share("other"),
            seat_ids={k: len(v) for k, v in sorted(seat_ids.items())} if layout else None,
        ),
        history,
    )


def review_sheet(
    clip: str, history: dict[int, list[tuple[int, Detection, bool]]], frames: list[int], out: Path
) -> None:
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
    colors = {
        tid: tuple(int(c) for c in np.random.default_rng(tid).integers(60, 255, 3))
        for tid in history
    }
    tiles = []
    try:
        for f in frames:
            image = reader.read(f).copy()
            here = [(tid, det, st) for tid, v in history.items() for fr, det, st in v if fr == f]
            PrivacyFilter(BlurMethod.PIXELATE).apply(image, [d for _, d, _ in here])
            s = image.shape[0] / 1080
            for tid, det, st in here:
                b = det.box
                c = colors[tid]
                cv2.rectangle(
                    image, (int(b.x1), int(b.y1)), (int(b.x2), int(b.y2)), c, max(2, int(4 * s))
                )
                label = f"{tid}{' S' if st else ''}"
                cv2.putText(
                    image,
                    label,
                    (int(b.x1) + 4, int(b.y1) + int(40 * s)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    1.4 * s,
                    c,
                    max(2, int(4 * s)),
                )
            tile = cv2.resize(image, (640, int(640 * image.shape[0] / image.shape[1])))
            cv2.putText(
                tile, f"frame {f}", (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2
            )
            tiles.append(tile)
    finally:
        reader.close()
    cv2.imwrite(str(out), np.hstack(tiles))


def main() -> int:
    parser = argparse.ArgumentParser(description="Tracking and processing-rate study (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "fps_study")
    args = parser.parse_args()
    base = load_tracking_config()
    min_conf = load_counting_config().min_confidence
    review = data_dir() / "processed" / "tracking_review"
    review.mkdir(parents=True, exist_ok=True)

    runs: list[Run] = []
    for clip, (_, layout_id, stationarity) in CLIPS.items():
        log = read_detection_log(args.root / clip / "detections.jsonl")
        if not any(p.keypoints is not None for r in log for p in r.people):
            sys.exit(f"{clip}: log has no keypoints (schema v1). Re-run run_detection.py first.")
        native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
        reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
        size = (int(reader.read(0).shape[1]), int(reader.read(0).shape[0]))
        reader.close()
        layout = load_layout(layout_path(layout_id)) if layout_id else None
        for rate in RATES:
            stride = 1 if rate is None else max(1, round(native / rate))
            fps = native / stride
            frames = [r.frame_index for r in log[::stride]]
            offsets = offsets_for(clip, frames) if stationarity else None
            for tracker in TrackerType:
                for lost in LOST:
                    cfg = base.model_copy(update={"tracker": tracker, "lost_seconds": lost})
                    result, history = run(
                        clip, log, stride, fps, cfg, offsets, layout, min_conf, size
                    )
                    runs.append(result)
                    if (
                        tracker is base.tracker
                        and lost == base.lost_seconds
                        and rate in (1.0, 3.0, 5.0)
                    ):
                        picks = [
                            frames[int(k)] for k in np.linspace(0, len(frames) - 1, SHEET_TIMES)
                        ]
                        review_sheet(clip, history, picks, review / f"{clip}_{rate:g}fps.jpg")
        print(f"{clip}: done", flush=True)

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "base_config": base.model_dump(),
        "clips": {k: v[0] for k, v in CLIPS.items()},
        "runs": [r.__dict__ for r in runs],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    detect_ms = {}
    for clip in CLIPS:
        summary = json.loads((args.root / clip / "summary.json").read_text(encoding="utf-8"))
        detect_ms[clip] = float(summary["detection_ms"]["mean"])
    lines = [
        "# Tracking and processing-rate study (Module 2.3)",
        "",
        "Detection logs replayed through the tracker (counted people after duplicate removal).",
        "No identity labels exist for the stock clips: *interior births / min* is a",
        "fragmentation proxy (tracks starting away from the frame edges after the first frame).",
        "*Coverage*: share of counted people that belong to a confirmed track.",
        "",
        "Clips: " + "; ".join(f"`{k}` {v[0]}" for k, v in CLIPS.items()) + ".",
        "",
        f"## Summary: configured tracker ({base.tracker.value}, lost {base.lost_seconds:g} s)",
        "",
        "| Clip | FPS | Tracks (>= 2 s) | Interior births / min | Coverage "
        "| Stationary: seated / other | GPU ms per camera-second |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        if r.tracker != base.tracker.value or r.lost_seconds != base.lost_seconds:
            continue
        st = " / ".join(
            "-" if v is None else f"{v:.2f}" for v in (r.stationary_seated, r.stationary_other)
        )
        lines.append(
            f"| {r.clip} | {r.fps:g} | {r.tracks} ({r.tracks_2s}) | {r.interior_births_per_min} "
            f"| {r.coverage:.2f} | {st} | {r.fps * detect_ms[r.clip]:.0f} |"
        )
    lines += [
        "",
        "GPU ms per camera-second = FPS x mean detection time of the clip's detection run",
        "(yolo26s-pose@960, laptop RTX A2000); 1000 = one GPU fully busy with one camera.",
        "",
        "## Full grid",
        "",
        "| Clip | Tracker | FPS | Lost (s) | Tracks | >= 2 s | Mean duration (s) "
        "| Interior births / min | Coverage | Stationary: seated / other | Ids per seat |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        st = " / ".join(
            "-" if v is None else f"{v:.2f}" for v in (r.stationary_seated, r.stationary_other)
        )
        seats = "-" if not r.seat_ids else ", ".join(f"{k}: {v}" for k, v in r.seat_ids.items())
        lines.append(
            f"| {r.clip} | {r.tracker} | {r.fps:g} | {r.lost_seconds:g} | {r.tracks} "
            f"| {r.tracks_2s} | {r.mean_duration_s} | {r.interior_births_per_min} "
            f"| {r.coverage:.2f} | {st} | {seats} |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
