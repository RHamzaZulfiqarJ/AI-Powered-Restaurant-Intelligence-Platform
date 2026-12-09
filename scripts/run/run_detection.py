"""Modules 1.4 to 3.1 — detection, counting, capacity, tracking, posture, staff, seats,
table states, locked counts, tabletops, timers, session history and the history database.

Produces an annotated video (smoothed count in the header, capacity badge top-right,
per person "#id sit|stand|?", "S <seconds>" while stationary and "[staff]" /
"[walkway]" / "[ignore]" when excluded by the staff filter, "@<seat>" when seated;
occupied seats tinted and each table's state shown with --show-layout), a per-frame
detection log (JSON Lines) and a summary.

Faces are anonymised in the output video by default.

Usage:
    python scripts/run/run_detection.py --video data/raw/public_mixkit/mixkit_4385-1080.mp4
    python scripts/run/run_detection.py --camera cam01 --seconds 60     # live/configured camera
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

from restaurant_ai.analytics.capacity import CapacityReadout
from restaurant_ai.annotation import VideoSink
from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.annotation.video import CODEC_PREFERENCE
from restaurant_ai.camera import CameraReader, build_source, load_cameras_config
from restaurant_ai.camera.config import FileSourceConfig
from restaurant_ai.camera.offline import iter_video_frames, video_fps
from restaurant_ai.camera.types import Frame
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.records import DetectionLogWriter, DetectionRecord
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.evaluation.counting import count_changes
from restaurant_ai.pipeline.engine import CameraEngine, FinishReport
from restaurant_ai.pipeline.render import render_frame
from restaurant_ai.state import CountChange, Transition
from restaurant_ai.table_mapping import find_layout, load_layout
from restaurant_ai.timers import (
    JsonlEventLog,
)

logger = logging.getLogger("run_detection")


def live_frames(camera_id: str, seconds: float) -> Iterator[Frame]:
    camera = load_cameras_config().get(camera_id)
    with CameraReader(camera, build_source(camera)) as reader:
        deadline = time.perf_counter() + seconds
        for frame in reader.frames():
            if time.perf_counter() > deadline:
                return
            yield frame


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
    parser.add_argument(
        "--state-timer-scale",
        type=float,
        default=1.0,
        help="Scale the table-state and locked-count timers (e.g. 0.1 for short stock clips)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Restore table states and open sessions from the latest snapshot in the database",
    )
    parser.add_argument(
        "--db",
        type=Path,
        help="History database (default: <out-dir>/history.sqlite). Kept across runs",
    )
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

    layout = load_layout(args.layout) if args.layout else find_layout(camera_id)
    objects_spec = config.objects
    object_detector = (
        YoloDetector(objects_spec) if layout is not None and objects_spec is not None else None
    )
    if object_detector is not None:
        object_detector.warmup()
    if layout is not None:
        logger.info(
            "Layout %s: %d tables, %d seats, hash %s",
            layout.camera_id,
            len(layout.tables),
            sum(len(t.seats) for t in layout.tables),
            layout.content_hash()[:12],
        )
    events_path = out_dir / "events.jsonl"
    db_path: Path = args.db or out_dir / "history.sqlite"
    if not args.resume:
        events_path.unlink(missing_ok=True)  # the JSONL log covers one run (or a resumed pair)
    event_log = JsonlEventLog(events_path) if layout is not None else None
    engine = CameraEngine(  # Modules 2.2-3.1, shared with the runtime service (3.2)
        camera_id,
        fps_out,
        layout,
        detector,
        object_detector,
        timer_scale=args.state_timer_scale,
        capacity_override=args.capacity,
        db_path=db_path if layout is not None else None,
        resume=args.resume,
        event_log=event_log,
    )
    cfg = engine.cfg
    counting, association_config = cfg.counting, cfg.association
    capacity, capacity_source = engine.capacity, engine.capacity_source
    if capacity is None:
        logger.warning("No capacity configured for %s; capacity readout is UNKNOWN", camera_id)
    else:
        logger.info("Capacity %d (source: %s)", capacity, capacity_source.value)
    report: FinishReport | None = None
    transitions: list[Transition] = []
    locked_changes: list[CountChange] = []
    tabletop_checks = 0
    tabletop_items: Counter[str] = Counter()  # checks with items, per table
    tabletop_ms: list[float] = []
    state_frames: dict[str, Counter[str]] = {}
    table_seated: dict[str, list[int]] = {}
    seated_obs = unassigned_obs = ambiguous_obs = 0
    posture_obs: Counter[str] = Counter()
    exclusion_obs: Counter[str] = Counter()
    staff_tracks: set[int] = set()
    track_spans: dict[int, list[datetime]] = {}
    stationary_obs = tracked_obs = eligible_obs = 0
    tracking_ms: list[float] = []
    duplicates_removed = 0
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
                out = engine.process(frame)
                latency.append(out.detect_ms)
                duplicates_removed += out.duplicates_removed
                transitions += out.transitions
                locked_changes += out.count_changes
                tracking_ms.append(out.logic_ms + (out.tabletop_ms or 0.0))
                if out.tabletop_checked:
                    tabletop_checks += 1
                    tabletop_ms.append(out.tabletop_ms or 0.0)
                    for t, items in engine.table_items.items():
                        tabletop_items[t] += int(bool(items))
                for view in out.tables:
                    state_frames.setdefault(view.table_id, Counter())[view.state.value] += 1
                association = out.association
                if association is not None:
                    for table_id, tc in association.tables.items():
                        table_seated.setdefault(table_id, []).append(tc.seated)
                    seated_obs += len(association.assignments) + len(association.unassigned)
                    unassigned_obs += len(association.unassigned)
                    ambiguous_obs += sum(a.ambiguous for a in association.assignments)
                for st in out.persons:
                    if st.track is None or st.candidate is None:
                        continue
                    span = track_spans.setdefault(st.track.track_id, [st.track.timestamp] * 2)
                    span[1] = st.track.timestamp
                    tracked_obs += 1
                    stationary_obs += int(st.track.is_stationary)
                    posture_obs[st.posture_value.value] += 1
                    eligible_obs += int(st.candidate.eligible)
                    exclusion_obs.update(e.value for e in st.candidate.exclusions)
                    if st.candidate.staff_reason:
                        staff_tracks.add(st.track.track_id)
                counts.append(out.raw_count)
                smoothed.append(out.smoothed_count)
                readout = out.readout
                status_frames[readout.status.value] += 1
                if peak is None or readout.count > peak.count:
                    peak = readout
                log.write(
                    DetectionRecord.from_result(
                        camera_id, frame.sequence, frame.timestamp, out.detection
                    )
                )
                if args.no_video:
                    continue
                t_draw = time.perf_counter()
                header = (
                    f"People: {out.smoothed_count} (raw {out.raw_count}) | {detector.name} | "
                    f"{latency[-1]:.0f} ms | frame {frame.sequence} | {frame.timestamp:%H:%M:%S}"
                )
                image = render_frame(
                    out, header, privacy=privacy, layout=layout if args.show_layout else None
                )
                annotate_ms.append((time.perf_counter() - t_draw) * 1000)
                if sink is None:
                    sink = VideoSink(
                        out_dir / "annotated", fps_out, (frame.width, frame.height), codecs=codecs
                    )
                sink.write(image)
        finally:
            # Deterministic shutdown in a fixed order: input → output → models → history.
            # Native resources (FFmpeg/Media Foundation, CUDA) must not be left to
            # interpreter teardown (see Module 1.4 report, exit-crash investigation).
            close_frames = getattr(frames, "close", None)
            if close_frames is not None:
                close_frames()
            if sink is not None:
                sink.close()
            if object_detector is not None:
                object_detector.close()
            detector.close()
            report = engine.finish()  # final snapshot, end of run, metrics, consistency
            if event_log is not None:
                event_log.close()
    wall_s = time.perf_counter() - started
    started_at, last_frame_at = engine.started_at, engine.last_at
    state_timers, count_config = engine.state_timers, engine.count_config
    tabletop_interval, dedup_config = engine.tabletop_interval, cfg.dedup
    sessions, table_timelines = engine.sessions, engine.timelines
    resumed_from, monitor, tabletop = engine.resumed_from, engine.monitor, engine.tabletop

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
        "seats": {  # Module 2.6; None without a layout
            "seated_dwell_s": association_config.seated_dwell_seconds,
            "anchor": association_config.anchor.value,
            "seated_observations": seated_obs,
            "not_at_a_seat": unassigned_obs,
            "ambiguous": ambiguous_obs,
            "tables": {
                t: {
                    "mean_seated": round(statistics.fmean(v), 2),
                    "max_seated": max(v),
                    "occupied_share": round(sum(1 for n in v if n) / len(v), 3),
                }
                for t, v in sorted(table_seated.items())
            },
        }
        if layout is not None
        else None,
        "table_states": {  # Module 2.7; None without a layout
            "timer_scale": args.state_timer_scale,
            "timers": state_timers.model_dump(),
            "frames_by_state": {t: dict(c) for t, c in sorted(state_frames.items())},
            "transitions": [
                {
                    "table": tr.table_id,
                    "at_s": round((tr.timestamp - started_at).total_seconds(), 2),
                    "from": tr.from_state.value,
                    "to": tr.to_state.value,
                    "reason": tr.reason,
                    "session": tr.session_id,
                }
                for tr in transitions
            ],
            "count_timers": count_config.model_dump(),
            "count_changes": [  # Module 2.8
                {
                    "table": c.table_id,
                    "at_s": round((c.timestamp - started_at).total_seconds(), 2),
                    "from": c.old,
                    "to": c.new,
                    "reason": c.reason,
                    "session": c.session_id,
                }
                for c in locked_changes
            ],
            "history": {  # Module 2.10
                "resumed_from_snapshot": resumed_from,
                "min_session_s": sessions.min_session_seconds,
                "completed_sessions": [x.as_dict() for x in sessions.completed],
                "open_sessions": [
                    x.as_dict() for x in sessions.open_sessions(last_frame_at).values()
                ],
                "durations_s": {
                    tid: {k: round(v, 1) for k, v in tl.durations(last_frame_at).items()}
                    for tid, tl in sorted(table_timelines.items())
                }
                if last_frame_at
                else {},
                "events": str(events_path),
            },
            "database": {  # Module 3.1
                "path": str(db_path),
                **(report.as_dict() if report else {}),
            },
            "tabletop": {  # Module 2.9
                "model": object_detector.name if object_detector else None,
                "interval_s": round(tabletop_interval, 3),
                "checks": tabletop_checks,
                "share_with_items": {
                    t: round(tabletop_items[t] / tabletop_checks, 3) if tabletop_checks else None
                    for t in (sorted(monitor.machines) if monitor else [])
                },
                "baselines": {t: tabletop.baseline(t) for t in sorted(monitor.machines)}
                if tabletop and monitor
                else {},
                "ms_mean": round(statistics.fmean(tabletop_ms), 1) if tabletop_ms else None,
            },
        }
        if layout is not None and started_at is not None
        else None,
        "staff_filter": {  # shares of tracked observations
            "eligible_share": round(eligible_obs / tracked_obs, 3) if tracked_obs else None,
            "staff_tracks": len(staff_tracks),
            "exclusions": {k: round(v / tracked_obs, 3) for k, v in sorted(exclusion_obs.items())},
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
