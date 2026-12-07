"""Modules 1.4 to 3.1 — detection, counting, capacity, tracking, posture, staff, seats,
table states, locked counts, tabletops, timers, session history and the history database.

Produces an annotated video (smoothed count in the header, capacity badge top-right,
per person "#id sit|stand|?", "S <seconds>" while stationary and "[staff]" /
"[walkway]" / "[ignore]" when excluded by the staff filter, "@<seat>" when seated;
occupied seats tinted and each table's state shown with --show-layout), a per-frame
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
import uuid
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from restaurant_ai.database import DatabaseWriter, check_consistency, refresh_hourly_metrics
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionLogWriter, DetectionRecord
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.evaluation.counting import count_changes
from restaurant_ai.occupancy.association import load_association_config
from restaurant_ai.occupancy.counting import count_people, load_counting_config
from restaurant_ai.occupancy.pipeline import PersonPipeline, PersonState
from restaurant_ai.occupancy.staff_filter import Exclusion, load_staff_filter_config
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.occupancy.tabletop import TabletopAnalyzer, load_tabletop_config
from restaurant_ai.posture import Posture, load_posture_config
from restaurant_ai.state import CountChange, TableMonitor, Transition, load_table_states_config
from restaurant_ai.table_mapping import find_layout, load_layout
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.timers import (
    JsonlEventLog,
    SessionTracker,
    TableTimeline,
    build_snapshot,
    count_event,
    session_event,
    transition_event,
)
from restaurant_ai.tracking import load_tracking_config

logger = logging.getLogger("run_detection")


def open_history(
    path: Path,
    camera_id: str,
    timezone: str,
    layout: CameraLayout,
    at: datetime,
    resume: bool,
) -> tuple[DatabaseWriter, int, dict[str, Any] | None]:
    """Open the history database, register the camera and layout version, and load
    the latest usable snapshot if resuming (3.1)."""
    db = DatabaseWriter(path)
    db.call(lambda r: r.register_camera(camera_id, timezone=timezone))
    version = db.call(lambda r: r.register_layout(layout, at, camera_id=camera_id))
    layout_hash = layout.content_hash()
    snap = db.call(lambda r: r.latest_snapshot(camera_id, layout_hash)) if resume else None
    return db, version, snap


def begin_run(
    db: DatabaseWriter,
    run_id: str,
    camera_id: str,
    at: datetime,
    version: int,
    resumed_from: str | None,
    sessions: SessionTracker,
) -> int:
    """Record the run; sessions left open by an earlier run and not resumed now are
    marked abandoned (returns how many). Later events are tagged with run and layout."""
    keep = [(t, s.start) for t, s in sessions.open_sessions().items()]
    abandoned = db.call(lambda r: r.abandon_open_sessions(camera_id, at, keep=keep))
    resumed_at = datetime.fromisoformat(resumed_from) if resumed_from else None
    db.call(
        lambda r: r.start_run(
            run_id, camera_id, at, resumed_from=resumed_at, config_version_id=version
        )
    )
    db.run_id, db.config_version_id = run_id, version
    return abandoned


def save_state(
    db: DatabaseWriter,
    camera_id: str,
    layout_hash: str,
    monitor: TableMonitor,
    sessions: SessionTracker,
    tabletop: TabletopAnalyzer | None,
    at: datetime,
) -> None:
    """Snapshot, sessions in progress and heartbeat, written in the background (3.1)."""
    snapshot = build_snapshot(
        camera_id=camera_id, layout_hash=layout_hash, taken_at=at,
        tables=monitor.snapshot(), sessions=sessions.snapshot(),
        tabletop_baselines=tabletop.baselines() if tabletop else None,
    )  # fmt: skip
    open_now = list(sessions.open_sessions(at).values())
    run_id = db.run_id
    assert run_id is not None
    db.defer(lambda r: r.save_snapshot(snapshot))
    db.defer(lambda r: r.upsert_open_sessions(camera_id, open_now, at))
    db.defer(lambda r: r.touch_run(run_id, at))


def live_frames(camera_id: str, seconds: float) -> Iterator[Frame]:
    camera = load_cameras_config().get(camera_id)
    with CameraReader(camera, build_source(camera)) as reader:
        deadline = time.perf_counter() + seconds
        for frame in reader.frames():
            if time.perf_counter() > deadline:
                return
            yield frame


OCCUPIED_SEAT = (0, 0, 230)  # BGR red
STATE_COLORS = {  # BGR, table outline per state (Module 2.7)
    TableState.EMPTY: (60, 200, 60),
    TableState.OCCUPIED: (0, 0, 230),
    TableState.AWAY: (0, 160, 255),
    TableState.NEEDS_CLEANING: (200, 60, 200),
    TableState.UNKNOWN: (160, 160, 160),
    TableState.NEEDS_VERIFICATION: (0, 230, 255),
}
POSTURE_TEXT = {Posture.SITTING: "sit", Posture.STANDING: "stand", Posture.UNKNOWN: "?"}
ZONE_TEXT = {
    Exclusion.STAFF: "staff",
    Exclusion.STAFF_ZONE: "staff",
    Exclusion.WALKWAY: "walkway",
    Exclusion.IGNORE_ZONE: "ignore",
}


def table_label(
    table_id: str, state: TableState, locked: int | None, seen: int, items: bool | None = None
) -> str:
    """ "T1 occupied 2", plus "(seen n)" when the raw count differs from the locked one and
    "items" when items are left on the tabletop (Module 2.9)."""
    count = "?" if locked is None else str(locked)
    extra = f" (seen {seen})" if locked is not None and seen != locked else ""
    return f"{table_id} {state.value} {count}{extra}" + (" items" if items else "")


def person_labels(states: list[PersonState]) -> list[str]:
    """ "#id <posture>" (+ " S <s>" while stationary, "@<seat>" when seated at a seat,
    "@-" when seated elsewhere, "[staff]" etc. when excluded by a zone or as staff);
    "-" for people not tracked yet."""
    labels = []
    for st in states:
        if st.track is None:
            labels.append("-")
            continue
        text = f"#{st.track.track_id} {POSTURE_TEXT[st.posture_value]}"
        if st.track.is_stationary:
            text += f" S {st.track.stationary_seconds:.0f}s"
        zone = next(
            (
                ZONE_TEXT[e]
                for e in (st.candidate.exclusions if st.candidate else ())
                if e in ZONE_TEXT
            ),
            None,
        )
        if st.seat is not None:
            text += f" @{st.seat.seat_id}" + ("?" if st.seat.ambiguous else "")
        elif st.seated:
            text += " @-"  # seated, but not at a mapped seat
        labels.append(text + (f" [{zone}]" if zone else ""))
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

    counting = load_counting_config()
    tracking_config = load_tracking_config()
    posture_config = load_posture_config()
    staff_config = load_staff_filter_config()
    association_config = load_association_config()
    states_config = load_table_states_config()
    state_timers = states_config.for_camera(camera_id).scaled(args.state_timer_scale)
    count_config = states_config.locked_count.scaled(args.state_timer_scale)
    locked_changes: list[CountChange] = []
    tabletop_config = load_tabletop_config()
    tabletop_interval = tabletop_config.interval_seconds * args.state_timer_scale
    tabletop_scaled = tabletop_config.model_copy(
        update={
            "interval_seconds": tabletop_interval,
            "window_seconds": tabletop_config.window_seconds * args.state_timer_scale,
            "baseline_seconds": tabletop_config.baseline_seconds * args.state_timer_scale,
        }
    )
    tabletop: TabletopAnalyzer | None = None
    # Module 2.10: timers, sessions, event log, snapshots
    sessions = SessionTracker(min_session_seconds=120.0 * args.state_timer_scale)
    table_timelines: dict[str, TableTimeline] = {}
    snapshot_interval = 30.0 * args.state_timer_scale
    last_snapshot: datetime | None = None
    resumed_from: str | None = None
    restored_baselines: dict[str, dict[str, int]] = {}
    events_path = out_dir / "events.jsonl"
    db_path: Path = args.db or out_dir / "history.sqlite"
    if not args.resume:
        events_path.unlink(missing_ok=True)  # the JSONL log covers one run (or a resumed pair)
    event_log: JsonlEventLog | None = None
    db: DatabaseWriter | None = None  # Module 3.1: persistent history
    run_id = uuid.uuid4().hex
    abandoned_sessions = 0
    db_stats: dict[str, object] = {}
    consistency: dict[str, object] | None = None
    last_tabletop_check: datetime | None = None
    tabletop_checks = 0
    tabletop_items: Counter[str] = Counter()  # checks with items, per table
    tabletop_ms: list[float] = []
    table_items: dict[str, bool | None] = {}
    monitor: TableMonitor | None = None
    transitions: list[Transition] = []
    state_frames: dict[str, Counter[str]] = {}
    started_at: datetime | None = None  # timestamp of the first frame
    last_frame_at: datetime | None = None
    table_seated: dict[str, list[int]] = {}
    seated_obs = unassigned_obs = ambiguous_obs = 0
    pipeline: PersonPipeline | None = None  # created on the first frame (needs the image size)
    posture_obs: Counter[str] = Counter()
    exclusion_obs: Counter[str] = Counter()
    staff_tracks: set[int] = set()
    track_spans: dict[int, list[datetime]] = {}
    stationary_obs = tracked_obs = eligible_obs = 0
    tracking_ms: list[float] = []
    dedup_config = load_dedup_config()
    duplicates_removed = 0
    smoother = counting.smoother()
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
    venue = load_venue_settings()
    capacity_settings = venue.capacity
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
                started_at = started_at or frame.timestamp
                t0 = time.perf_counter()
                result = detector.predict(frame.image)
                t1 = time.perf_counter()
                latency.append((t1 - t0) * 1000)
                # The log keeps raw detector output; duplicates are removed downstream only.
                deduped = remove_duplicates(result.people, dedup_config)
                duplicates_removed += len(deduped.removed)
                people = deduped.kept
                if pipeline is None:
                    pipeline = PersonPipeline(
                        fps=fps_out,
                        image_size=(frame.width, frame.height),
                        layout=layout,
                        tracking=tracking_config,
                        posture=posture_config,
                        staff=staff_config,
                        association=association_config,
                        posture_thresholds=posture_config.for_camera(camera_id),
                    )
                t_track = time.perf_counter()
                frame_result = pipeline.update(frame.timestamp, people, image=frame.image)
                states = frame_result.people
                association = frame_result.association
                if layout is not None:
                    if monitor is None:
                        monitor = TableMonitor(
                            layout, state_timers, start=frame.timestamp, counts=count_config
                        )
                        event_log = JsonlEventLog(events_path)
                        timeline_start = frame.timestamp
                        first_at, layout_hash = frame.timestamp, layout.content_hash()
                        db, version, snap = open_history(
                            db_path, camera_id, venue.timezone, layout, first_at, args.resume
                        )
                        if snap is not None:
                            monitor.restore(snap["tables"])
                            sessions.restore(snap["sessions"])
                            restored_baselines = snap["tabletop_baselines"]
                            resumed_from = str(snap["taken_at"])
                            timeline_start = datetime.fromisoformat(resumed_from)
                            logger.info("Resumed from snapshot taken at %s", resumed_from)
                        elif args.resume:
                            logger.warning("No usable snapshot in %s: starting fresh", db_path)
                        abandoned_sessions = begin_run(
                            db, run_id, camera_id, first_at, version, resumed_from, sessions
                        )
                        table_timelines = {
                            tid: TableTimeline(tid, timeline_start, initial=m.state)
                            for tid, m in monitor.machines.items()
                        }
                    new_transitions = monitor.update(frame.timestamp, association)
                    new_counts = list(monitor.count_changes)
                    transitions += new_transitions
                    locked_changes += new_counts
                    due = last_tabletop_check is None or (
                        (frame.timestamp - last_tabletop_check).total_seconds() >= tabletop_interval
                    )
                    if object_detector is not None and due:
                        last_tabletop_check = frame.timestamp
                        t_obj = time.perf_counter()
                        objects = object_detector.predict(frame.image).detections
                        if tabletop is None:
                            tabletop = TabletopAnalyzer(
                                layout, tabletop_scaled, (frame.width, frame.height)
                            )
                            tabletop.restore_baselines(restored_baselines)
                        checks = tabletop.check(
                            frame.timestamp,
                            objects,
                            people,
                            {t: m.base for t, m in monitor.machines.items()},
                        )
                        tabletop_transitions = monitor.update_tabletops(
                            {t: c.observation for t, c in checks.items()}
                        )
                        transitions += tabletop_transitions
                        new_transitions = new_transitions + tabletop_transitions
                        tabletop_ms.append((time.perf_counter() - t_obj) * 1000)
                        tabletop_checks += 1
                        for t, c in checks.items():
                            table_items[t] = c.observation.has_items
                            tabletop_items[t] += int(bool(c.observation.has_items))
                    assert event_log is not None and db is not None
                    stores = (event_log, db)
                    for tr in new_transitions:
                        table_timelines[tr.table_id].add(tr)
                        for store in stores:
                            store.append(transition_event(camera_id, tr))
                        for done in sessions.on_transition(tr):
                            for store in stores:
                                store.append(session_event(camera_id, done, frame.timestamp))
                    for change in new_counts:
                        sessions.on_count(change)
                        for store in stores:
                            store.append(count_event(camera_id, change))
                    if last_snapshot is None or (
                        (frame.timestamp - last_snapshot).total_seconds() >= snapshot_interval
                    ):
                        last_snapshot = frame.timestamp
                        save_state(
                            db,
                            camera_id,
                            layout_hash,
                            monitor,
                            sessions,
                            tabletop,
                            frame.timestamp,
                        )
                    last_frame_at = frame.timestamp
                    for tid, table_state in monitor.states().items():
                        state_frames.setdefault(tid, Counter())[table_state.value] += 1
                if association is not None:
                    for table_id, tc in association.tables.items():
                        table_seated.setdefault(table_id, []).append(tc.seated)
                    seated_obs += len(association.assignments) + len(association.unassigned)
                    unassigned_obs += len(association.unassigned)
                    ambiguous_obs += sum(a.ambiguous for a in association.assignments)
                tracking_ms.append((time.perf_counter() - t_track) * 1000)
                for st in states:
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
                    labels=person_labels(states),
                )
                if args.show_layout and layout is not None:
                    occupied = (
                        {a.seat_id: OCCUPIED_SEAT for a in association.assignments}
                        if association
                        else {}
                    )
                    table_states = monitor.states() if monitor else {}
                    locked = monitor.counts() if monitor else {}
                    seated_now = (
                        {t: c.seated for t, c in association.tables.items()} if association else {}
                    )
                    # after anonymisation: never un-blurs faces
                    draw_layout(
                        image,
                        layout,
                        seat_colors=occupied,
                        table_colors={t: STATE_COLORS[s] for t, s in table_states.items()},
                        table_text={
                            t: table_label(
                                t, s, locked.get(t), seated_now.get(t, 0), table_items.get(t)
                            )
                            for t, s in table_states.items()
                        },
                    )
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
            if object_detector is not None:
                object_detector.close()
            detector.close()
            if (
                db is not None
                and monitor is not None
                and layout is not None
                and last_frame_at is not None
            ):
                # final state: a later --resume continues from here
                save_state(
                    db,
                    camera_id,
                    layout.content_hash(),
                    monitor,
                    sessions,
                    tabletop,
                    last_frame_at,
                )
                end_at, hour_from = last_frame_at, started_at or last_frame_at
                db.defer(lambda r: r.end_run(run_id, end_at))
                db.defer(lambda r: refresh_hourly_metrics(r, camera_id, hour_from, end_at))
                consistency = db.call(lambda r: check_consistency(r, now=end_at)).as_dict()
            if db is not None:
                db_stats = {
                    "writes": db.written,
                    "failures": db.failures,
                    "last_error": db.last_error,
                    "job_ms_p50": round(statistics.median(db.job_ms), 3) if db.job_ms else None,
                    "job_ms_max": round(max(db.job_ms), 3) if db.job_ms else None,
                }
                db.close()
            if event_log is not None:
                event_log.close()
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
                "run_id": run_id if db_stats else None,
                "abandoned_open_sessions": abandoned_sessions,
                **db_stats,
                "consistency": consistency,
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
