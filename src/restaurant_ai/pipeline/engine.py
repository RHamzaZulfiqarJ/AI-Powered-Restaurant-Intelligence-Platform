"""Per-camera processing engine: one frame in, everything Phase 2 knows out (3.2).

Extracted from ``scripts/run/run_detection.py`` so the CLI and the long-running service
run exactly the same logic:

detections → duplicate removal (2.2) → tracking, posture, staff filter, seats
(2.3-2.6) → table states and locked counts (2.7, 2.8) → tabletop every interval
(2.9) → plates every interval (4.2) → timers, sessions, events (2.10) → history
database (3.1).

Detectors are injected (anything with ``predict(image) -> DetectionResult``), so the
engine runs on CPU in tests from logged detections. It is single-threaded: one
owner calls ``process`` / ``tick`` in time order. It never closes the detectors (their
owner does, in a fixed shutdown order); ``finish`` closes the history database.
"""

from __future__ import annotations

import json
import logging
import statistics
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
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
from restaurant_ai.layout_discovery import AutoLayoutConfig, LayoutDiscovery
from restaurant_ai.layout_discovery.view import ViewMonitor
from restaurant_ai.occupancy.association import (
    AssociationConfig,
    AssociationResult,
    SeatCandidate,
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
from restaurant_ai.plates import (
    PlateAnalyzer,
    PlateModel,
    PlatesConfig,
    PlateView,
    load_plates_config,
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

VIEW_CHECK_S = 1.0  # how often the camera's view is compared with its reference (~10 ms)


def _abandon(repo: Any, camera: str, at: datetime, keep: list[tuple[str, datetime]]) -> int:
    """Close open sessions in the history except ``keep`` (tables that left)."""
    return int(repo.abandon_open_sessions(camera, at, keep=keep))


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
    plates: PlatesConfig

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
            plates=load_plates_config(),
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
    # milliseconds per stage of this frame (4.1, profiling): only the stages that ran
    stages: dict[str, float] = field(default_factory=dict)
    plates: tuple[PlateView, ...] = ()  # every plate known now (4.2)
    plates_ms: float | None = None  # the plate check, when it ran in this frame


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
        auto_layout: AutoLayoutConfig | None = None,
        auto_state_path: Path | None = None,
        table_detector: Detector | None = None,
        plate_models: PlateModel | None = None,
    ) -> None:
        """``auto_layout``: discover the layout automatically when ``layout`` is None
        (Module 3.5); ``auto_state_path``: where the learned evidence is kept;
        ``table_detector``: open-vocabulary detector for any kind of table, run with
        the discovery's object checks; ``plate_models``: plate detector and has-food /
        empty classifier (Module 4.2), run every ``config/plates.json`` interval."""
        self.camera_id, self.fps, self.layout = camera_id, fps, layout
        self.detector, self.object_detector = detector, object_detector
        self.table_detector = table_detector
        self.cfg = configs or EngineConfigs.load()
        self.plates_config = self.cfg.plates.scaled(timer_scale)
        self.plate_models = plate_models if self.plates_config.enabled else None
        self.plates: PlateAnalyzer | None = None
        self._last_plates: datetime | None = None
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
        self._capacity_override = capacity_override
        self.capacity, self.capacity_source = resolve_capacity(
            camera_id, self.cfg.venue.capacity, layout, override=capacity_override
        )
        self.auto_config = (
            auto_layout.scaled(timer_scale)
            if auto_layout is not None and auto_layout.enabled and layout is None
            else None
        )
        self.auto_state_path = auto_state_path
        self.discovery: LayoutDiscovery | None = None
        self.base_layout = layout  # hand-drawn at start (None: automatic or no layout)
        self.override: CameraLayout | None = None  # set by the server (Module 3.10)
        self.layout_changes = 0
        self._last_objects: datetime | None = None
        self._last_rebuild: datetime | None = None  # last layout rebuild (discovery)
        self._last_frame_at: datetime | None = None
        self._last_persist: datetime | None = None
        self.view = ViewMonitor()
        self.view_changed_at: datetime | None = None
        self._last_view: datetime | None = None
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
        stages: dict[str, float] = {}
        mark = time.perf_counter

        def lap(name: str, since: float) -> float:
            now = mark()
            stages[name] = stages.get(name, 0.0) + (now - since) * 1000
            return now

        t0 = mark()
        result = self.detector.predict(frame.image)
        t1 = lap("detect", t0)
        deduped = remove_duplicates(result.people, self.cfg.dedup)
        people = deduped.kept
        if self.pipeline is None:
            self.pipeline = self._make_pipeline(frame)
        if self.auto_config is not None and self.discovery is None:
            self._start_discovery(frame)
        t = lap("dedup", t1)
        frame_result = self.pipeline.update(frame.timestamp, people, image=frame.image)
        association = frame_result.association
        t = lap("track", t)
        if self._last_view is None or (frame.timestamp - self._last_view).total_seconds() >= (
            VIEW_CHECK_S
        ):
            self._last_view = frame.timestamp
            if self.view.observe(frame.image, people):
                self._view_changed(frame.timestamp)
                association = frame_result.association if self.layout is not None else None
            t = lap("view", t)
        transitions: list[Transition] = []
        changes: list[CountChange] = []
        completed: list[Session] = []
        tabletop_ms: float | None = None
        plates_ms: float | None = None
        ts = frame.timestamp
        tabletop_due = self.layout is not None and (
            self._last_tabletop is None
            or (ts - self._last_tabletop).total_seconds() >= self.tabletop_interval
        )
        discovery_due = self.discovery is not None and (
            self._last_objects is None
            or (ts - self._last_objects).total_seconds() >= self._object_interval(ts)
        )
        objects: tuple[Detection, ...] | None = None
        if self.object_detector is not None and (tabletop_due or discovery_due):
            t_obj = time.perf_counter()
            objects = self.object_detector.predict(frame.image).detections
            tabletop_ms = (time.perf_counter() - t_obj) * 1000
            lap("objects", t_obj)
        evidence = objects if discovery_due else None
        if discovery_due and self.table_detector is not None:
            t_tab = time.perf_counter()
            tables = self.table_detector.predict(frame.image).detections
            evidence = (evidence or ()) + tables  # any kind of table, for discovery only
            tabletop_ms = (tabletop_ms or 0.0) + (time.perf_counter() - t_tab) * 1000
            lap("table_model", t_tab)
        t = mark()
        if self.discovery is not None and self._discover(frame, frame_result.seated, evidence):
            assert self.pipeline.seats is not None  # the new layout's seats
            association = self.pipeline.seats.assign(list(frame_result.seated))
        t = lap("discovery", t)
        if self.layout is not None:
            if self.monitor is None:
                self._start_tables(self.layout, ts)
            assert self.monitor is not None
            transitions = self.monitor.update(ts, association)
            changes = list(self.monitor.count_changes)
            t = lap("tables", t)
            if objects is not None and tabletop_due:
                t_tab = time.perf_counter()
                transitions += self._check_tabletops(self.layout, frame, people, objects)
                tabletop_ms = (tabletop_ms or 0.0) + (time.perf_counter() - t_tab) * 1000
                t = lap("tabletop", t_tab)
            if self._plates_due(ts):
                t_pl = time.perf_counter()
                self._check_plates(self.layout, frame, people)
                plates_ms = (time.perf_counter() - t_pl) * 1000
                t = lap("plates", t_pl)
            completed = self._record(transitions, changes, ts)
            self.last_at = ts
            t = lap("record", t)
        self._last_frame_at = ts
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
        logic_ms = (time.perf_counter() - t1) * 1000 - (tabletop_ms or 0.0) - (plates_ms or 0.0)
        views = self.table_views(frame.timestamp, association)
        lap("count", t)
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
            tables=views,
            tabletop_checked=tabletop_ms is not None,
            detect_ms=(t1 - t0) * 1000,
            logic_ms=logic_ms,
            tabletop_ms=tabletop_ms,
            stages=stages,
            plates=self.plate_views(),
            plates_ms=plates_ms,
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

    def plate_views(self) -> tuple[PlateView, ...]:
        """Every plate known now (empty without plate models or a layout)."""
        if self.plates is None or self.plates.layout is not self.layout:
            return ()
        return self.plates.views()

    def _plates_due(self, ts: datetime) -> bool:
        return self.plate_models is not None and (
            self._last_plates is None
            or (ts - self._last_plates).total_seconds() >= self.plates_config.interval_seconds
        )

    def _check_plates(
        self, layout: CameraLayout, frame: Frame, people: Sequence[Detection]
    ) -> None:
        """One plate check of the tables due (Module 4.2). A new layout starts afresh:
        plates belong to tables and seats of the layout they were seen with."""
        assert self.plate_models is not None
        self._last_plates = frame.timestamp
        if self.plates is None or self.plates.layout is not layout:
            self.plates = PlateAnalyzer(
                layout, self.plates_config, (frame.width, frame.height), self.plate_models
            )
        self.plates.check(frame.timestamp, frame.image, people)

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
        self._persist_discovery()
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

    # ------------------------------------------------------------ auto layout

    def _view_changed(self, at: datetime) -> None:
        """The camera now shows another view. After a small move (the view still
        matches) an automatic layout follows the picture: tables keep their ids, state
        and capacity. Another view is cleared and learned again (tables still in
        progress are closed as abandoned). A hand-drawn layout cannot be redrawn here,
        so health reports a warning."""
        self.view_changed_at = at
        change = self.view.change
        why = change.as_dict() if change is not None else {"verdict": "new resolution"}
        logger.warning("%s: camera view changed (%s)", self.camera_id, why)
        if self.override is not None:  # the server's layout stays until the server changes it
            logger.warning(
                "%s: camera view changed: the layout set by the server may no longer match",
                self.camera_id,
            )
            if self.discovery is not None:
                self.discovery.reset()  # keeps learning the new view in the background
                self._persist_discovery(at)
            return
        if (
            self.discovery is not None
            and self.auto_config is not None
            and self.auto_config.follow_moves
            and change is not None
            and change.verdict == "moved"
            and change.matrix is not None
            and change.inliers >= self.auto_config.follow_min_inliers
        ):
            logger.warning("%s: the layout follows the camera's move", self.camera_id)
            self.discovery.follow(change.apply, at)
            in_use = (
                {t for t, m in self.monitor.machines.items() if m.state is not TableState.EMPTY}
                if self.monitor is not None
                else set()
            )
            new = self.discovery.update(at, in_use)
            if new is not None:
                self._apply_layout(new, at)
            elif self.layout is not None:
                empty = self.layout.model_copy(update={"tables": (), "zones": ()})
                self._apply_layout(CameraLayout.model_validate(empty.model_dump()), at)
            self._persist_discovery(at)
            return
        if self.discovery is None:
            if self.layout is not None:
                logger.warning(
                    "%s: camera view changed: the hand-drawn layout may no longer match",
                    self.camera_id,
                )
            return
        logger.warning("%s: learning the tables of the new view", self.camera_id)
        self.discovery.reset()
        if self.layout is not None:
            empty = self.layout.model_copy(update={"tables": (), "zones": ()})
            self._apply_layout(CameraLayout.model_validate(empty.model_dump()), at)
        self._persist_discovery(at)

    @property
    def view_warning(self) -> str | None:
        """For health: a hand-drawn layout whose camera view has changed."""
        if self.view_changed_at is None or self.layout is None:
            return None
        if self.override is not None:
            return (
                f"camera view changed at {self.view_changed_at:%H:%M:%S}: the layout set by "
                "the server may no longer match"
            )
        if self.discovery is not None:
            return None
        return (
            f"camera view changed at {self.view_changed_at:%H:%M:%S}: the hand-drawn "
            "layout may no longer match"
        )

    # ------------------------------------------------------------ commands (3.10)
    # Called on the processor thread (``CameraService.run_in_processor``), between frames.

    def set_layout_override(self, layout: CameraLayout, at: datetime) -> str:
        """Use ``layout`` (set by the server) until it is cleared; returns its hash.
        Automatic discovery keeps learning but no longer changes the layout."""
        if layout.camera_id != self.camera_id:
            raise ValueError(f"layout is for camera {layout.camera_id!r}, not {self.camera_id!r}")
        self.override = layout
        self._apply_layout(layout, at)
        return layout.content_hash()

    def clear_layout_override(self, at: datetime) -> str | None:
        """Back to the hand-drawn layout of the start, or to the automatic layout (None
        while it has no tables yet). Returns the hash of the layout now in use."""
        if self.override is None:
            return (
                self.layout.content_hash()
                if self.layout is not None and self.layout.tables
                else None
            )
        self.override = None
        target = self.base_layout
        if target is None and self.discovery is not None:
            target = self.discovery.published
        if target is None and self.layout is not None:  # automatic, nothing learned yet
            empty = self.layout.model_copy(update={"tables": (), "zones": ()})
            target = CameraLayout.model_validate(empty.model_dump())
        if target is not None:
            self._apply_layout(target, at)
        return target.content_hash() if target is not None and target.tables else None

    def reset_auto_layout(self, at: datetime) -> None:
        """Forget the learned tables and learn them again (automatic layouts only)."""
        if self.auto_config is None:
            raise ValueError("this camera does not discover its layout automatically")
        if self.discovery is not None:
            self.discovery.reset()
            self._persist_discovery(at)
        if self.override is None and self.layout is not None:
            empty = self.layout.model_copy(update={"tables": (), "zones": ()})
            self._apply_layout(CameraLayout.model_validate(empty.model_dump()), at)

    def _object_interval(self, ts: datetime) -> float:
        """Fast while learning (start, view change, a new table being confirmed),
        then the normal pace."""
        assert self.auto_config is not None and self.discovery is not None
        if self.discovery.learning(ts):
            return self.auto_config.burst_interval_s
        return self.auto_config.object_interval_s

    def _start_discovery(self, frame: Frame) -> None:
        """Resume the learned evidence for this camera, or start learning."""
        assert self.auto_config is not None
        size = (frame.width, frame.height)
        path = self.auto_state_path
        if path is not None and path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("camera_id") == self.camera_id and tuple(data["image_size"]) == size:
                    self.discovery = LayoutDiscovery.restore(data, self.auto_config)
                    self.view.restore(data.get("view"))  # a camera turned while off is caught
                    logger.info("%s: automatic layout resumed from %s", self.camera_id, path)
                else:
                    logger.warning(
                        "%s: %s is for another view; learning anew", self.camera_id, path
                    )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                logger.warning("%s: cannot read %s (%s); learning anew", self.camera_id, path, exc)
        if self.discovery is None:
            self.discovery = LayoutDiscovery(self.camera_id, self.auto_config, size)
            logger.info("%s: no layout; discovering tables automatically", self.camera_id)
        if self.discovery.published is not None and self.override is None:
            self._apply_layout(self.discovery.published, frame.timestamp)

    def _discover(
        self, frame: Frame, seated: tuple[SeatCandidate, ...], objects: tuple[Detection, ...] | None
    ) -> bool:
        """Feed the evidence of one frame; apply a new layout if there is one. Returns
        whether the layout changed."""
        assert self.discovery is not None
        ts = frame.timestamp
        dt = (
            1.0 / self.fps
            if self._last_frame_at is None
            else (ts - self._last_frame_at).total_seconds()
        )
        self.discovery.observe_seated(ts, seated, min(max(dt, 0.0), 1.0))
        if objects is not None:
            self.discovery.observe_objects(ts, objects)
            self._last_objects = ts
        elif self._last_rebuild is not None and (ts - self._last_rebuild).total_seconds() < (
            self.discovery.config.update_interval_s
        ):
            return False  # new furniture always rebuilds; seated time can wait
        self._last_rebuild = ts
        in_use = (
            {t for t, m in self.monitor.machines.items() if m.state is not TableState.EMPTY}
            if self.monitor is not None
            else set()
        )
        new = self.discovery.update(ts, in_use)
        if new is not None and self.override is None:
            self._apply_layout(new, ts)
            return True
        if self._last_persist is None or (ts - self._last_persist).total_seconds() >= 60:
            self._persist_discovery(ts)
        return False

    def _apply_layout(self, layout: CameraLayout, at: datetime) -> None:
        """Switch to a new automatic layout. Tables that persist keep their state,
        party size, timers, session and learned table setting; new tables start Empty;
        the database records the new layout version."""
        old_ids = set(self.monitor.machines) if self.monitor is not None else set()
        self.layout = layout
        self.layout_changes += 1
        if self.pipeline is not None:
            self.pipeline.set_layout(layout)
        self.capacity, self.capacity_source = resolve_capacity(
            self.camera_id, self.cfg.venue.capacity, layout, override=self._capacity_override
        )
        new_ids = {t.id for t in layout.tables}
        logger.info(
            "%s: layout %d: %d tables (%s), capacity %s",
            self.camera_id, self.layout_changes, len(new_ids),
            ", ".join(f"{t.id}:{t.effective_capacity}" for t in layout.tables), layout.capacity,
        )  # fmt: skip
        if self.monitor is not None:
            old = self.monitor
            monitor = TableMonitor(layout, self.state_timers, start=at, counts=self.count_config)
            monitor.restore({k: v for k, v in old.snapshot().items() if k in new_ids})
            for tid in old_ids - new_ids:
                if self.sessions.drop(tid) is not None and self.db is not None:
                    camera = self.camera_id
                    keep = [(t, s.start) for t, s in self.sessions.open_sessions().items()]
                    self.db.defer(partial(_abandon, camera=camera, at=at, keep=keep))
                if old.machines[tid].state is not TableState.EMPTY:
                    logger.warning("%s: table %s left the layout while %s", self.camera_id,
                                   tid, old.machines[tid].state.value)  # fmt: skip
            self.monitor = monitor
            self.timelines = {
                tid: self.timelines[tid]
                if tid in self.timelines
                else TableTimeline(tid, at, initial=monitor.machines[tid].state)
                for tid in monitor.machines
            }
            self.table_items = {k: v for k, v in self.table_items.items() if k in new_ids}
            if self.tabletop is not None:
                kept = self.tabletop.baselines()
                self._restored_baselines = {k: v for k, v in kept.items() if k in new_ids}
                self.tabletop = None  # rebuilt for the new layout at the next check
            if self.db is not None:
                camera = self.camera_id
                version = self.db.call(lambda r: r.register_layout(layout, at, camera_id=camera))
                self.db.config_version_id = version
                self._save_state(self.db, layout, at)
                self._last_snapshot = at
        self._persist_discovery(at)

    def _persist_discovery(self, at: datetime | None = None) -> None:
        if self.discovery is None or self.auto_state_path is None:
            return
        path = self.auto_state_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            data = self.discovery.snapshot() | {"view": self.view.snapshot()}
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
            self._last_persist = at
        except OSError as exc:
            logger.warning("%s: cannot save the automatic layout (%s)", self.camera_id, exc)

    def _check_tabletops(
        self,
        layout: CameraLayout,
        frame: Frame,
        people: tuple[Detection, ...],
        objects: tuple[Detection, ...],
    ) -> list[Transition]:
        assert self.monitor is not None
        self._last_tabletop = frame.timestamp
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
