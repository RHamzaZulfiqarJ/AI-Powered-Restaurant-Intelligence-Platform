"""Modules 1.4 to 2.4 — detection, counting, capacity, tracking and posture on a video.

Produces an annotated video (smoothed count in the header, capacity badge top-right,
per person "#id sit|stand|?" and "S <seconds>" while stationary), a per-frame
detection log (JSON Lines) and a summary.

Faces are anonymised in the output video by default.

Usage:
    python scripts/run_detection.py --video data/raw/public_mixkit/mixkit_4385-1080.mp4
    python scripts/run_detection.py --camera cam01 --seconds 60     # live/configured camera
Options:
    --stride N        process every N-th frame (default 1 = every frame)
    --no-video        only write the detection log and summary
    --no-face-blur    debugging only; output must not leave the machine
    --capacity N      capacity of the area in view (default: config/settings.json)
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from restaurant_ai.analytics.capacity import CapacityReadout, capacity_readout, resolve_capacity
from restaurant_ai.annotation import VideoSink, annotate
from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.annotation.layout_overlay import draw_layout
from restaurant_ai.annotation.video import CODEC_PREFERENCE
from restaurant_ai.camera import CameraReader, build_source, load_cameras_config
from restaurant_ai.camera.config import FileSourceConfig
from restaurant_ai.camera.offline import iter_video_frames, video_fps
from restaurant_ai.camera.types import Frame
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir
from restaurant_ai.core.venue import load_venue_settings
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionLogWriter, DetectionRecord
from restaurant_ai.detection.types import Detection
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.evaluation.counting import count_changes
from restaurant_ai.occupancy.counting import count_people, load_counting_config
from restaurant_ai.posture import Posture, PostureSmoother, classify, load_posture_config
from restaurant_ai.table_mapping import find_layout, load_layout
from restaurant_ai.tracking import PeopleTracking, Track, load_tracking_config

logger = logging.getLogger("run_detection")


def live_frames(camera_id: str, seconds: float) -> Iterator[Frame]:
    camera = load_cameras_config().get(camera_id)
    with CameraReader(camera, build_source(camera)) as reader:
        deadline = time.perf_counter() + seconds
        for frame in reader.frames():
            if time.perf_counter() > deadline:
                return
            yield frame


POSTURE_TEXT = {Posture.SITTING: "sit", Posture.STANDING: "stand", Posture.UNKNOWN: "?"}


def track_labels(
    people: tuple[Detection, ...], tracks: tuple[Track, ...], postures: dict[int, Posture]
) -> list[str]:
    """ "#id <posture>" per tracked person (+ " S <s>" while stationary); "-" if not tracked."""
    by_detection = {id(t.detection): t for t in tracks}
    labels = []
    for person in people:
        t = by_detection.get(id(person))
        if t is None:
            labels.append("-")
        else:
            posture = POSTURE_TEXT[postures.get(t.track_id, Posture.UNKNOWN)]
            still = f" S {t.stationary_seconds:.0f}s" if t.is_stationary else ""
            labels.append(f"#{t.track_id} {posture}{still}")
    return labels


def main() -> int:
    parser = argparse.ArgumentParser(description="People detection, counting and capacity readout")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--video", type=Path, help="Video file (processed frame by frame)")
    src.add_argument("--camera", help="Camera id from config/cameras.json")
    parser.add_argument("--seconds", type=float, default=60, help="Duration for live cameras")
    parser.add_argument("--stride", type=int, default=1)
    parser.add_argument("--max-frames", type=int)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--no-video", action="store_true")
    parser.add_argument("--no-face-blur", action="store_true")
    parser.add_argument("--privacy-config", type=Path, help="Override config/privacy.json")
    parser.add_argument(
        "--capacity",
        type=int,
        help="Capacity of the area in view (overrides config/settings.json; for demos/tests)",
    )
    parser.add_argument(
        "--codec",
        choices=[c for c, _ in CODEC_PREFERENCE],
        help="Force one output codec instead of the preference list",
    )
    parser.add_argument(
        "--camera-id",
        help="Camera id a --video recording belongs to (selects its layout and capacity)",
    )
    parser.add_argument("--layout", type=Path, help="Layout file (default: the camera's layout)")
    parser.add_argument("--show-layout", action="store_true", help="Draw the layout on the video")
    args = parser.parse_args()
    if args.capacity is not None and args.capacity <= 0:
        parser.error("--capacity must be > 0")
    if args.camera and args.camera_id:
        parser.error("--camera-id is only for --video (a configured camera has its own id)")

    init_process(log_file_name="run_detection.log")
    config = load_models_config()
    privacy_config = load_privacy_config(args.privacy_config)
    privacy = None if args.no_face_blur else privacy_config.build_filter()
    if privacy is None:
        logger.warning("Face anonymisation DISABLED: output contains identifiable faces")
    candidate_conf = None if privacy is None or args.no_video else privacy_config.candidate_conf
    detector = YoloDetector(config.people, candidate_conf=candidate_conf)
    detector.warmup()

    video_path: Path | None = args.video
    camera_id = args.camera_id or "offline"
    if args.camera:
        camera = load_cameras_config().get(args.camera)
        camera_id = camera.camera_id
        if isinstance(camera.source, FileSourceConfig):
            video_path = camera.source.resolved_path()  # recorded source → complete, ordered output
    name = video_path.stem if video_path else camera_id
    out_dir: Path = args.out_dir or data_dir() / "processed" / "detections" / name
    out_dir.mkdir(parents=True, exist_ok=True)

    if video_path is not None:
        fps_out = video_fps(video_path) / args.stride
        frames: Iterator[Frame] = iter_video_frames(
            video_path, camera_id=camera_id, stride=args.stride, max_frames=args.max_frames
        )
    else:
        fps_out = load_cameras_config().get(args.camera).processing_fps
        frames = live_frames(args.camera, args.seconds)

    counting = load_counting_config()
    tracking_config = load_tracking_config()
    tracking = PeopleTracking(tracking_config, fps_out)
    posture_config = load_posture_config()
    posture_thresholds = posture_config.for_camera(camera_id)
    posture_smoother = PostureSmoother(
        posture_config.memory_seconds,
        posture_config.motion_memory_seconds,
        min_votes=posture_config.min_votes,
    )
    posture_obs: Counter[str] = Counter()
    keep_votes_s = tracking_config.lost_seconds + posture_config.memory_seconds
    track_spans: dict[int, list[datetime]] = {}
    stationary_obs = tracked_obs = 0
    tracking_ms: list[float] = []
    dedup_config = load_dedup_config()
    duplicates_removed = 0
    smoother = counting.smoother()
    layout = load_layout(args.layout) if args.layout else find_layout(camera_id)
    if layout is not None:
        logger.info(
            "Layout %s: %d tables, %d seats, hash %s",
            layout.camera_id,
            len(layout.tables),
            sum(len(t.seats) for t in layout.tables),
            layout.content_hash()[:12],
        )
    capacity_settings = load_venue_settings().capacity
    capacity, capacity_source = resolve_capacity(
        camera_id, capacity_settings, layout, override=args.capacity
    )
    if capacity is None:
        logger.warning("No capacity configured for %s; capacity readout is UNKNOWN", camera_id)
    else:
        logger.info("Capacity %d (source: %s)", capacity, capacity_source.value)
    status_frames: Counter[str] = Counter()
    peak: CapacityReadout | None = None

    codecs = tuple(c for c in CODEC_PREFERENCE if c[0] == args.codec) or CODEC_PREFERENCE
    sink: VideoSink | None = None
    counts: list[int] = []
    smoothed: list[int] = []
    latency: list[float] = []
    annotate_ms: list[float] = []
    started = time.perf_counter()
    with DetectionLogWriter(out_dir / "detections.jsonl") as log:
        try:
            for frame in frames:
                t0 = time.perf_counter()
                result = detector.predict(frame.image)
                t1 = time.perf_counter()
                latency.append((t1 - t0) * 1000)
                # The log keeps raw detector output; duplicates are removed downstream only.
                deduped = remove_duplicates(result.people, dedup_config)
                duplicates_removed += len(deduped.removed)
                people = deduped.kept
                t_track = time.perf_counter()
                tracks = tracking.update(frame.timestamp, people, image=frame.image)
                tracking_ms.append((time.perf_counter() - t_track) * 1000)
                postures: dict[int, Posture] = {}
                for track in tracks:
                    span = track_spans.setdefault(track.track_id, [track.timestamp] * 2)
                    span[1] = track.timestamp
                    stationary_obs += int(track.is_stationary)
                    single = classify(track.detection, posture_thresholds, speed=track.speed)
                    smoothed_posture = posture_smoother.update(
                        track.track_id, frame.timestamp, single, track.place_since
                    ).posture
                    postures[track.track_id] = smoothed_posture
                    posture_obs[smoothed_posture.value] += 1
                tracked_obs += len(tracks)
                posture_smoother.forget(
                    {
                        tid
                        for tid, (_, last) in track_spans.items()
                        if (frame.timestamp - last).total_seconds() <= keep_votes_s
                    }
                )
                raw = count_people(
                    [p.box.as_tuple() for p in people],
                    [p.confidence for p in people],
                    min_confidence=counting.min_confidence,
                    duplicate_iou=counting.duplicate_iou,
                )
                estimate = smoother.update(frame.timestamp, raw)
                counts.append(raw)
                smoothed.append(estimate.smoothed)
                readout = capacity_readout(
                    estimate.smoothed,
                    capacity,
                    near_full_percent=capacity_settings.near_full_percent,
                )
                status_frames[readout.status.value] += 1
                if peak is None or readout.count > peak.count:
                    peak = readout
                log.write(
                    DetectionRecord.from_result(camera_id, frame.sequence, frame.timestamp, result)
                )
                if args.no_video:
                    continue
                header = (
                    f"People: {estimate.smoothed} (raw {raw}) | {detector.name} | "
                    f"{latency[-1]:.0f} ms | frame {frame.sequence} | {frame.timestamp:%H:%M:%S}"
                )
                image = annotate(
                    frame.image,
                    people,
                    header,
                    privacy=privacy,
                    anonymise=result.people_to_anonymise,
                    capacity=readout,
                    labels=track_labels(people, tracks, postures),
                )
                if args.show_layout and layout is not None:
                    draw_layout(image, layout)  # after anonymisation: never un-blurs faces
                annotate_ms.append((time.perf_counter() - t1) * 1000)
                if sink is None:
                    sink = VideoSink(
                        out_dir / "annotated", fps_out, (frame.width, frame.height), codecs=codecs
                    )
                sink.write(image)
        finally:
            # Deterministic shutdown in a fixed order: input → output → models. Native
            # resources (FFmpeg/Media Foundation, CUDA) must not be left to interpreter
            # teardown (see Module 1.4 report, exit-crash investigation).
            close_frames = getattr(frames, "close", None)
            if close_frames is not None:
                close_frames()
            if sink is not None:
                sink.close()
            detector.close()
    wall_s = time.perf_counter() - started

    if not counts:
        logger.error("No frames processed")
        return 1
    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": str(video_path) if video_path else f"camera:{camera_id}",
        "model": detector.name,
        "frames_processed": len(counts),
        "stride": args.stride,
        "face_anonymisation": (
            "DISABLED"
            if privacy is None
            else f"{privacy_config.method.value} + pose heads"
            + (f" (candidates >= {candidate_conf})" if candidate_conf is not None else "")
            + (" + YuNet faces" if privacy_config.face_detector.enabled else "")
        ),
        "people_per_frame": {  # raw = count rule applied to one frame
            "mean": round(statistics.fmean(counts), 2),
            "median": statistics.median(counts),
            "min": min(counts),
            "max": max(counts),
            "frame_to_frame_changes": count_changes(counts),
        },
        "duplicates_removed": (duplicates_removed if dedup_config.enabled else "dedup disabled"),
        "people_smoothed": {
            "window_s": counting.window_seconds,
            "mean": round(statistics.fmean(smoothed), 2),
            "min": min(smoothed),
            "max": max(smoothed),
            "frame_to_frame_changes": count_changes(smoothed),
        },
        "tracking": {
            "processing_fps": round(fps_out, 2),
            "tracks": len(track_spans),
            "tracks_2s": sum(
                (end - start).total_seconds() >= 2 for start, end in track_spans.values()
            ),
            "stationary_share": round(stationary_obs / tracked_obs, 3) if tracked_obs else None,
            "ms_mean": round(statistics.fmean(tracking_ms), 2) if tracking_ms else None,
        },
        "posture": {  # share of tracked observations, smoothed over the track
            k: round(posture_obs[k] / tracked_obs, 3) if tracked_obs else None
            for k in ("sitting", "standing", "unknown")
        },
        "capacity": {  # readout on the smoothed count
            "capacity": capacity,
            "source": capacity_source.value,
            "layout_hash": layout.content_hash() if layout else None,
            "peak": peak.as_dict() if peak else None,
            "frames_by_status": dict(status_frames),
        },
        "detection_ms": {
            "mean": round(statistics.fmean(latency), 1),
            "p95": round(float(np.percentile(latency, 95)), 1),
            "max": round(max(latency), 1),
        },
        "annotation_ms_mean": round(statistics.fmean(annotate_ms), 1) if annotate_ms else None,
        "throughput_fps": round(len(counts) / wall_s, 1),
        "outputs": {
            "detections": str(out_dir / "detections.jsonl"),
            "video": str(sink.path) if sink else None,
            "video_codec": sink.actual_codec if sink else None,
            "video_backend": sink.backend if sink else None,
        },
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    logger.info("Summary: %s", json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
