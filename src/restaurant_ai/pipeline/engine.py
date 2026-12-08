"""Per-camera processing engine: one frame in, everything Phase 2 knows out (3.2).

Extracted from ``scripts/run_detection.py`` so the CLI and the long-running service
run exactly the same logic:

detections → duplicate removal (2.2) → tracking, posture, staff filter, seats
(2.3-2.6) → table states and locked counts (2.7, 2.8) → tabletop every interval
(2.9) → timers, sessions, events (2.10) → history database (3.1).

Detectors are injected (anything with ``predict(image) -> DetectionResult``), so the
engine runs on CPU in tests from logged detections. It is single-threaded: one
owner calls ``process`` / ``tick`` in time order. It never closes the detectors (their
owner does, in a fixed shutdown order); ``finish`` closes the history database.
"""

from __future__ import annotations

import logging
import statistics
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from restaurant_ai.analytics.capacity import (
    CapacityReadout,
    CapacitySource,
    capacity_readout,
    resolve_capacity,
)
from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.core.venue import VenueSettings, load_venue_settings
from restaurant_ai.database import DatabaseWriter, check_consistency, refresh_hourly_metrics
from restaurant_ai.detection.dedup import DedupConfig, load_dedup_config, remove_duplicates
from restaurant_ai.detection.types import Detection, DetectionResult
from restaurant_ai.occupancy.association import (
    AssociationConfig,
    AssociationResult,
    load_association_config,
)
from restaurant_ai.occupancy.counting import CountingConfig, count_people, load_counting_config
from restaurant_ai.occupancy.pipeline import PersonPipeline, PersonState
from restaurant_ai.occupancy.staff_filter import StaffFilterConfig, load_staff_filter_config
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.occupancy.tabletop import (
    TabletopAnalyzer,
    TabletopConfig,
    load_tabletop_config,
)
from restaurant_ai.posture import PostureConfig, load_posture_config
from restaurant_ai.state import (
    CountChange,
    TableMonitor,
    TableStatesConfig,
    Transition,
    load_table_states_config,
)
from restaurant_ai.table_mapping.model import CameraLayout
from restaurant_ai.timers import (
    EventStore,
    Session,
    SessionTracker,
    TableTimeline,
    build_snapshot,
    count_event,
    session_event,
    transition_event,
)
from restaurant_ai.tracking import TrackingConfig, load_tracking_config

logger = logging.getLogger(__name__)

SNAPSHOT_SECONDS = 30.0  # plan (2.10)
MIN_SESSION_SECONDS = 120.0  # plan (2.10)


class Detector(Protocol):
    @property
    def name(self) -> str: ...

    def predict(self, frame: Image) -> DetectionResult: ...


@dataclass(frozen=True)
class EngineConfigs:
    """Every configuration the engine reads, loaded once."""

    counting: CountingConfig
    dedup: DedupConfig
    tracking: TrackingConfig
    posture: PostureConfig
    staff: StaffFilterConfig
    association: AssociationConfig
    states: TableStatesConfig
    tabletop: TabletopConfig
    venue: VenueSettings

    @classmethod
    def load(cls) -> EngineConfigs:
        return cls(
            counting=load_counting_config(),
            dedup=load_dedup_config(),
            tracking=load_tracking_config(),
            posture=load_posture_config(),
            staff=load_staff_filter_config(),
            association=load_association_config(),
            states=load_table_states_config(),
            tabletop=load_tabletop_config(),
            venue=load_venue_settings(),
        )


@dataclass(frozen=True, slots=True)
class TableView:
    """One table as shown now."""

    table_id: str
    state: TableState
    state_seconds: float  # how long the displayed state has lasted (retrospective, 2.10)
    locked: int | None  # party size (2.8)
    seated: int  # seated people seen in this frame (2.6)
    capacity: int
    items: bool | None  # last tabletop decision (2.9)
    session_id: int | None
    session_start: datetime | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table_id,
            "state": self.state.value,
            "state_seconds": round(self.state_seconds, 1),
            "party": self.locked,
            "seated_now": self.seated,
            "capacity": self.capacity,
            "items": self.items,
            "session": self.session_id,
            "session_start": None if self.session_start is None else self.session_start.isoformat(),
        }


@dataclass(frozen=True)
class FrameOutput:
    frame: Frame
    detection: DetectionResult
    people: tuple[Detection, ...]  # after duplicate removal
    duplicates_removed: int
    persons: list[PersonState]
    association: AssociationResult | None
    transitions: list[Transition]
    count_changes: list[CountChange]
    completed_sessions: list[Session]
    raw_count: int
    smoothed_count: int
    readout: CapacityReadout
    tables: tuple[TableView, ...]
    tabletop_checked: bool
    detect_ms: float
    logic_ms: float  # tracking to events
    tabletop_ms: float | None


@dataclass
class FinishReport:
    run_id: str | None
    abandoned_open_sessions: int
    writes: int = 0
    failures: int = 0
    last_error: str | None = None
    job_ms_p50: float | None = None
    job_ms_max: float | None = None
    consistency: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "abandoned_open_sessions": self.abandoned_open_sessions,
            "writes": self.writes,
            "failures": self.failures,
            "last_error": self.last_error,
            "job_ms_p50": self.job_ms_p50,
            "job_ms_max": self.job_ms_max,
            "consistency": self.consistency,
        }


class CameraEngine:
    def __init__(
        self,
        camera_id: str,
        fps: float,
        layout: CameraLayout | None,
        detector: Detector,
        object_detector: Detector | None = None,
        *,
        configs: EngineConfigs | None = None,
        timer_scale: float = 1.0,
        capacity_override: int | None = None,
        db_path: Path | None = None,
        resume: bool = False,
        event_log: EventStore | None = None,
    ) -> None:
        self.camera_id, self.fps, self.layout = camera_id, fps, layout
        self.detector, self.object_detector = detector, object_detector
        self.cfg = configs or EngineConfigs.load()
        self.timer_scale = timer_scale
        self.db_path, self.resume, self.event_log = db_path, resume, event_log
        states = self.cfg.states
        self.state_timers = states.for_camera(camera_id).scaled(timer_scale)
        self.count_config = states.locked_count.scaled(timer_scale)
        tt = self.cfg.tabletop
        self.tabletop_interval = tt.interval_seconds * timer_scale
        self.tabletop_config = tt.model_copy(
            update={
                "interval_seconds": self.tabletop_interval,
                "window_seconds": tt.window_seconds * timer_scale,
                "baseline_seconds": tt.baseline_seconds * timer_scale,
            }
        )
        self.snapshot_interval = SNAPSHOT_SECONDS * timer_scale
        self.sessions = SessionTracker(min_session_seconds=MIN_SESSION_SECONDS * timer_scale)
        self.capacity, self.capacity_source = resolve_capacity(
            camera_id, self.cfg.venue.capacity, layout, override=capacity_override
        )
        self.smoother = self.cfg.counting.smoother()
        self.pipeline: PersonPipeline | None = None  # needs the image size
        self.monitor: TableMonitor | None = None
        self.tabletop: TabletopAnalyzer | None = None
        self.timelines: dict[str, TableTimeline] = {}
        self.table_items: dict[str, bool | None] = {}
        self.db: DatabaseWriter | None = None
        self.run_id: str | None = None
        self.resumed_from: str | None = None
        self.abandoned_sessions = 0
        self.started_at: datetime | None = None
        self.last_at: datetime | None = None
        self._last_snapshot: datetime | None = None
        self._last_tabletop: datetime | None = None
        self._restored_baselines: dict[str, dict[str, int]] = {}
        self._finished: FinishReport | None = None

    # ------------------------------------------------------------------ frames

    def process(self, frame: Frame) -> FrameOutput:
        """Analyse one frame (frames in time order)."""
        self.started_at = self.started_at or frame.timestamp
        t0 = time.perf_counter()
        result = self.detector.predict(frame.image)
        t1 = time.perf_counter()
        deduped = remove_duplicates(result.people, self.cfg.dedup)
        people = deduped.kept
        if self.pipeline is None:
            self.pipeline = self._make_pipeline(frame)
        frame_result = self.pipeline.update(frame.timestamp, people, image=frame.image)
        association = frame_result.association
        transitions: list[Transition] = []
        changes: list[CountChange] = []
        completed: list[Session] = []
        tabletop_ms: float | None = None
        if self.layout is not None:
            if self.monitor is None:
                self._start_tables(self.layout, frame.timestamp)
            assert self.monitor is not None
            transitions = self.monitor.update(frame.timestamp, association)
            changes = list(self.monitor.count_changes)
            due = self._last_tabletop is None or (
                (frame.timestamp - self._last_tabletop).total_seconds() >= self.tabletop_interval
            )
            if self.object_detector is not None and due:
                t_obj = time.perf_counter()
                transitions += self._check_tabletops(self.layout, frame, people)
                tabletop_ms = (time.perf_counter() - t_obj) * 1000
            completed = self._record(transitions, changes, frame.timestamp)
            self.last_at = frame.timestamp
        raw = count_people(
            [p.box.as_tuple() for p in people],
            [p.confidence for p in people],
            min_confidence=self.cfg.counting.min_confidence,
            duplicate_iou=self.cfg.counting.duplicate_iou,
        )
        estimate = self.smoother.update(frame.timestamp, raw)
        readout = capacity_readout(
            estimate.smoothed,
            self.capacity,
            near_full_percent=self.cfg.venue.capacity.near_full_percent,
        )
        logic_ms = (time.perf_counter() - t1) * 1000 - (tabletop_ms or 0.0)
        return FrameOutput(
            frame=frame,
            detection=result,
            people=tuple(people),
            duplicates_removed=len(deduped.removed),
            persons=frame_result.people,
            association=association,
            transitions=transitions,
            count_changes=changes,
            completed_sessions=completed,
            raw_count=raw,
            smoothed_count=estimate.smoothed,
            readout=readout,
            tables=self.table_views(frame.timestamp, association),
            tabletop_checked=tabletop_ms is not None,
            detect_ms=(t1 - t0) * 1000,
            logic_ms=logic_ms,
            tabletop_ms=tabletop_ms,
        )

    def tick(self, now: datetime) -> list[Transition]:
        """No usable frame at ``now`` (camera down): time passes unobserved."""
        if self.monitor is None or (self.last_at is not None and now <= self.last_at):
            return []
        transitions = self.monitor.update(now, None)
        self._record(transitions, list(self.monitor.count_changes), now)
        self.last_at = now
        return transitions

    def table_views(
        self, now: datetime, association: AssociationResult | None = None
    ) -> tuple[TableView, ...]:
        if self.monitor is None or self.layout is None:
            return ()
        locked = self.monitor.counts()
        capacity = {t.id: t.effective_capacity for t in self.layout.tables}
        views = []
        for tid, machine in self.monitor.machines.items():
            state, seconds = self.timelines[tid].current(now)
            seated = association.tables[tid].seated if association else 0
            views.append(
                TableView(
                    table_id=tid,
                    state=machine.state,
                    state_seconds=seconds if state is machine.state else 0.0,
                    locked=locked.get(tid),
                    seated=seated,
                    capacity=capacity[tid],
                    items=self.table_items.get(tid),
                    session_id=machine.session_id,
                    session_start=machine.session_start,
                )
            )
        return tuple(views)

    # ----------------------------------------------------------------- history

    def finish(self) -> FinishReport:
        """Final snapshot, end of run, hourly metrics and consistency; closes the
        history database (idempotent)."""
        if self._finished is not None:
            return self._finished
        report = FinishReport(self.run_id, self.abandoned_sessions)
        db = self.db
        if db is not None:
            if self.monitor is not None and self.layout is not None and self.last_at is not None:
                self._save_state(db, self.layout, self.last_at)  # a later resume starts here
                end_at, run_id = self.last_at, self.run_id
                hour_from, camera = self.started_at or end_at, self.camera_id
                assert run_id is not None
                db.defer(lambda r: r.end_run(run_id, end_at))
                db.defer(lambda r: refresh_hourly_metrics(r, camera, hour_from, end_at))
                report.consistency = db.call(lambda r: check_consistency(r, now=end_at)).as_dict()
            report.writes, report.failures, report.last_error = (
                db.written,
                db.failures,
                db.last_error,
            )
            if db.job_ms:
                report.job_ms_p50 = round(statistics.median(db.job_ms), 3)
                report.job_ms_max = round(max(db.job_ms), 3)
            db.close()
        self._finished = report
        return report

    # ---------------------------------------------------------------- internal

    def _make_pipeline(self, frame: Frame) -> PersonPipeline:
        return PersonPipeline(
            fps=self.fps,
            image_size=(frame.width, frame.height),
            layout=self.layout,
            tracking=self.cfg.tracking,
            posture=self.cfg.posture,
            staff=self.cfg.staff,
            association=self.cfg.association,
            posture_thresholds=self.cfg.posture.for_camera(self.camera_id),
        )

    def _start_tables(self, layout: CameraLayout, at: datetime) -> None:
        self.monitor = TableMonitor(layout, self.state_timers, start=at, counts=self.count_config)
        timeline_start = at
        if self.db_path is not None:
            self._open_history(layout, at)
        if self.resumed_from is not None:
            timeline_start = datetime.fromisoformat(self.resumed_from)
        self.timelines = {
            tid: TableTimeline(tid, timeline_start, initial=m.state)
            for tid, m in self.monitor.machines.items()
        }

    def _open_history(self, layout: CameraLayout, at: datetime) -> None:
        assert self.db_path is not None and self.monitor is not None
        camera, timezone = self.camera_id, self.cfg.venue.timezone
        db = self.db = DatabaseWriter(self.db_path)
        db.call(lambda r: r.register_camera(camera, timezone=timezone))
        version = db.call(lambda r: r.register_layout(layout, at, camera_id=camera))
        layout_hash = layout.content_hash()
        snap = db.call(lambda r: r.latest_snapshot(camera, layout_hash)) if self.resume else None
        if snap is not None:
            self.monitor.restore(snap["tables"])
            self.sessions.restore(snap["sessions"])
            self._restored_baselines = snap["tabletop_baselines"]
            self.resumed_from = str(snap["taken_at"])
            logger.info("Resumed from snapshot taken at %s", self.resumed_from)
        elif self.resume:
            logger.warning("No usable snapshot in %s: starting fresh", self.db_path)
        keep = [(t, s.start) for t, s in self.sessions.open_sessions().items()]
        self.abandoned_sessions = db.call(lambda r: r.abandon_open_sessions(camera, at, keep=keep))
        resumed_at = datetime.fromisoformat(self.resumed_from) if self.resumed_from else None
        run_id = self.run_id = uuid.uuid4().hex
        db.call(
            lambda r: r.start_run(
                run_id, camera, at, resumed_from=resumed_at, config_version_id=version
            )
        )
        db.run_id, db.config_version_id = run_id, version

    def _check_tabletops(
        self, layout: CameraLayout, frame: Frame, people: tuple[Detection, ...]
    ) -> list[Transition]:
        assert self.object_detector is not None and self.monitor is not None
        self._last_tabletop = frame.timestamp
        objects = self.object_detector.predict(frame.image).detections
        if self.tabletop is None:
            self.tabletop = TabletopAnalyzer(
                layout, self.tabletop_config, (frame.width, frame.height)
            )
            self.tabletop.restore_baselines(self._restored_baselines)
        checks = self.tabletop.check(
            frame.timestamp, objects, people, {t: m.base for t, m in self.monitor.machines.items()}
        )
        for t, c in checks.items():
            self.table_items[t] = c.observation.has_items
        return self.monitor.update_tabletops({t: c.observation for t, c in checks.items()})

    def _record(
        self, transitions: list[Transition], changes: list[CountChange], at: datetime
    ) -> list[Session]:
        stores = [s for s in (self.event_log, self.db) if s is not None]
        completed: list[Session] = []
        for tr in transitions:
            self.timelines[tr.table_id].add(tr)
            for store in stores:
                store.append(transition_event(self.camera_id, tr))
            for done in self.sessions.on_transition(tr):
                completed.append(done)
                for store in stores:
                    store.append(session_event(self.camera_id, done, at))
        for change in changes:
            self.sessions.on_count(change)
            for store in stores:
                store.append(count_event(self.camera_id, change))
        if (
            self.db is not None
            and self.layout is not None
            and (
                self._last_snapshot is None
                or (at - self._last_snapshot).total_seconds() >= self.snapshot_interval
            )
        ):
            self._last_snapshot = at
            self._save_state(self.db, self.layout, at)
        return completed

    def _save_state(self, db: DatabaseWriter, layout: CameraLayout, at: datetime) -> None:
        """Snapshot, sessions in progress and heartbeat, written in the background."""
        assert self.monitor is not None
        snapshot = build_snapshot(
            camera_id=self.camera_id, layout_hash=layout.content_hash(), taken_at=at,
            tables=self.monitor.snapshot(), sessions=self.sessions.snapshot(),
            tabletop_baselines=self.tabletop.baselines() if self.tabletop else None,
        )  # fmt: skip
        open_now = list(self.sessions.open_sessions(at).values())
        camera, run_id = self.camera_id, self.run_id
        assert run_id is not None
        db.defer(lambda r: r.save_snapshot(snapshot))
        db.defer(lambda r: r.upsert_open_sessions(camera, open_now, at))
        db.defer(lambda r: r.touch_run(run_id, at))


__all__ = [
    "CameraEngine",
    "CapacitySource",
    "Detector",
    "EngineConfigs",
    "FinishReport",
    "FrameOutput",
    "TableView",
]
