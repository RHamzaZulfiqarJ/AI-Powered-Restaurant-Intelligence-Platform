"""Module 3.1 — history database on the stock clips. CPU only.

Replays the stock clips through the pipeline (Modules 2.3-2.10, timers scaled down)
and records everything through the background ``DatabaseWriter``, then checks:

1. **Fidelity**: timelines and sessions rebuilt from the database equal the live ones.
2. **Idempotency**: replaying every stored event adds no row (plan: no duplicate events).
3. **Clean restart**: snapshot from the database, a 60 s outage, a resumed run: the same
   session rows continue; the outage is unobserved; consistency checks pass.
4. **Crash**: a run that dies without ending, then a fresh start: open sessions are
   abandoned, the dead time is unobserved, and the checks warn (not fail).
5. **Writer cost**: time the pipeline spends handing events over, and the write time.
6. **Load**: a synthetic 20-table venue, 2 hours at 1 observation per second, through the
   real state machines, locked counts and session tracker; then the hourly metrics and
   the consistency checks over the result.

Usage:
    python scripts/evaluate/evaluate_database.py
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.database import (
    DatabaseWriter,
    Repository,
    check_consistency,
    table_timeline,
)
from restaurant_ai.occupancy.association import load_association_config
from restaurant_ai.timers import (
    build_snapshot,
    count_event,
    session_event,
    transition_event,
)

sys.path.insert(0, str(Path(__file__).parent))
import evaluate_association as ea
from evaluate_timers import Run

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
CLIPS = {"mixkit_4385-1080": "cam01", "mixkit_12933-720": "stock_12933"}
TABLES = ("occupancy_events", "count_events", "occupancy_sessions")


class Recorded(Run):
    """A pipeline run that also records into the database, like run_detection.py."""

    def __init__(self, camera: str, scale: float, start: datetime, db: DatabaseWriter) -> None:
        super().__init__(camera, scale, start)
        self.camera, self.db, self.events = camera, db, 0
        self.handover_us: list[float] = []

    def step(self, ts: datetime, association: Any) -> None:
        for tr in self.monitor.update(ts, association):
            self.timelines[tr.table_id].add(tr)
            self._send(transition_event(self.camera, tr))
            for done in self.sessions.on_transition(tr):
                self._send(session_event(self.camera, done, ts))
        for change in self.monitor.count_changes:
            self.sessions.on_count(change)
            self._send(count_event(self.camera, change))

    def _send(self, event: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        self.db.append(event)
        self.handover_us.append((time.perf_counter() - t0) * 1e6)
        self.events += 1

    def save(self, at: datetime) -> None:
        snap = build_snapshot(
            camera_id=self.camera, layout_hash=self.layout.content_hash(), taken_at=at,
            tables=self.monitor.snapshot(), sessions=self.sessions.snapshot(),
        )  # fmt: skip
        open_now = list(self.sessions.open_sessions(at).values())
        run_id, camera = self.db.run_id, self.camera
        assert run_id is not None
        self.db.defer(lambda r: r.save_snapshot(snap))
        self.db.defer(lambda r: r.upsert_open_sessions(camera, open_now, at))
        self.db.defer(lambda r: r.touch_run(run_id, at))


def open_run(
    db: DatabaseWriter, camera: str, scale: float, start: datetime, run_id: str
) -> tuple[Recorded, dict[str, Any] | None]:
    run = Recorded(camera, scale, start, db)
    layout = run.layout
    db.call(lambda r: r.register_camera(camera))
    version = db.call(lambda r: r.register_layout(layout, start, camera_id=camera))
    db.run_id, db.config_version_id = run_id, version
    return run, db.call(lambda r: r.latest_snapshot(camera, layout.content_hash()))


def begin(db: DatabaseWriter, run: Recorded, start: datetime, resumed: datetime | None) -> int:
    keep = [(t, s.start) for t, s in run.sessions.open_sessions().items()]
    camera, run_id = run.camera, db.run_id
    assert run_id is not None
    abandoned = db.call(lambda r: r.abandon_open_sessions(camera, start, keep=keep))
    db.call(lambda r: r.start_run(run_id, camera, start, resumed_from=resumed))
    return abandoned


def durations(repo: Repository, camera: str, tables: list[str], start: datetime,
              end: datetime) -> dict[str, dict[str, float]]:  # fmt: skip
    return {
        t: {
            k: round(v, 1)
            for k, v in sorted(table_timeline(repo, camera, t, start, end).durations(end).items())
        }
        for t in tables
    }


def live_durations(run: Run, end: datetime) -> dict[str, dict[str, float]]:
    return {
        t: {k: round(v, 1) for k, v in sorted(tl.durations(end).items())}
        for t, tl in sorted(run.timelines.items())
    }


def row_counts(repo: Repository) -> dict[str, int]:
    # table names are the constants in TABLES
    return {
        t: int(repo.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])  # noqa: S608
        for t in TABLES
    }


def session_key(s: dict[str, Any]) -> tuple[Any, ...]:
    return (
        s["table_id"], s["started_at"], s["ended_at"], s["status"], s["peak_count"],
        s["avg_count"], round(s["away_seconds"], 1), round(s["unobserved_seconds"], 1),
    )  # fmt: skip


def evaluate_clip(clip: str, camera: str, frames: list[Any], scale: float, gap: float,
                  tmp: Path) -> dict[str, Any]:  # fmt: skip
    end = T0 + timedelta(seconds=frames[-1][0])
    half = frames[len(frames) // 2][0]
    out: dict[str, Any] = {"clip": clip, "camera": camera, "frames": len(frames)}

    # 1-2. continuous run: fidelity and idempotency
    path = tmp / f"{camera}_continuous.sqlite"
    with DatabaseWriter(path) as db:
        run, _ = open_run(db, camera, scale, T0, "continuous")
        begin(db, run, T0, None)
        t0 = time.perf_counter()
        last_save = None
        for seconds, result in frames:
            at = T0 + timedelta(seconds=seconds)
            run.step(at, result.association)
            if last_save is None or (at - last_save).total_seconds() >= 30 * scale:
                run.save(at)
                last_save = at
        run.save(end)
        db.defer(lambda r: r.end_run("continuous", end))
        db.flush()
        wall_s = time.perf_counter() - t0
        stats = {"writes": db.written, "failures": db.failures,
                 "job_ms_p50": round(statistics.median(db.job_ms), 3),
                 "job_ms_max": round(max(db.job_ms), 3)}  # fmt: skip
    repo = Repository.open(path)
    tables = sorted(run.timelines)
    stored = durations(repo, camera, tables, T0, end)
    live = live_durations(run, end)
    db_sessions = repo.sessions(camera)
    live_sessions = [s.as_dict() for s in run.sessions.completed] + [
        s.as_dict() for s in run.sessions.open_sessions(end).values()
    ]
    rows_before = row_counts(repo)
    events = [transition_event(camera, tr) for tr in repo.transitions(camera)]
    events += [count_event(camera, c) for c in repo.count_changes(camera)]
    replayed = sum(repo.insert_event(e, run_id="continuous") for e in events)
    rows_after = row_counts(repo)
    out["continuous"] = {
        "events": run.events,
        "rows": rows_before,
        "timelines_match": stored == live,
        "sessions": len(db_sessions),
        "sessions_match_count": len(db_sessions) == len(live_sessions),
        "session_rows": [session_key(s) for s in db_sessions],
        "replayed_events_added": replayed,
        "rows_unchanged_after_replay": rows_before == rows_after,
        "consistency": check_consistency(repo, now=end).as_dict(),
        "writer": stats,
        "handover_us_p50": round(statistics.median(run.handover_us), 2),
        "handover_us_max": round(max(run.handover_us), 2),
        "pipeline_wall_s": round(wall_s, 2),
    }
    repo.close()

    # 3-4. restart from the database: clean (resume) and crash (fresh start)
    for mode in ("resume", "crash"):
        path = tmp / f"{camera}_{mode}.sqlite"
        with DatabaseWriter(path) as db:
            first, _ = open_run(db, camera, scale, T0, "run1")
            begin(db, first, T0, None)
            taken = T0
            for seconds, result in frames:
                if seconds >= half:
                    break
                taken = T0 + timedelta(seconds=seconds)
                first.step(taken, result.association)
            first.save(taken)
            if mode == "resume":
                db.call(lambda r: r.end_run("run1", taken))  # noqa: B023 (runs now: call)
            db.flush()
        restart = taken + timedelta(seconds=gap)
        with DatabaseWriter(path) as db:  # a new process
            second, snap = open_run(db, camera, scale, restart, "run2")
            resumed = None
            if mode == "resume":
                assert snap is not None
                second.monitor.restore(snap["tables"])
                second.sessions.restore(snap["sessions"])
                resumed = datetime.fromisoformat(snap["taken_at"])
            abandoned = begin(db, second, restart, resumed)
            for seconds, result in frames:
                if seconds >= half:
                    second.step(T0 + timedelta(seconds=seconds + gap), result.association)
            end2 = T0 + timedelta(seconds=frames[-1][0] + gap)
            second.save(end2)
            db.call(lambda r: r.end_run("run2", end2))  # noqa: B023 (runs now: call)
        repo = Repository.open(path)
        unobserved = {
            t: d.get("unobserved", 0.0)
            for t, d in durations(repo, camera, tables, T0, end2).items()
        }
        sessions = repo.sessions(camera)
        out[mode] = {
            "restart_at_s": round((taken - T0).total_seconds(), 2),
            "gap_s": gap,
            "abandoned_sessions": abandoned,
            "unobserved_s": unobserved,
            "sessions": [
                {
                    "table": s["table_id"],
                    "start_s": round(
                        (datetime.fromisoformat(s["started_at"]) - T0).total_seconds(), 2
                    ),
                    "status": s["status"],
                    "unobserved_s": s["unobserved_seconds"],
                }
                for s in sessions
            ],
            "consistency": check_consistency(repo, now=end2).as_dict(),
        }
        repo.close()
    return out


def load_test(tmp: Path, tables: int = 20, hours: float = 2.0, seed: int = 7) -> dict[str, Any]:
    """Synthetic venue: each table alternates empty gaps and parties (1-4 guests,
    20-90 min, an optional break), observed once per second with 10 % missed guests."""
    import random

    from restaurant_ai.database import hourly_metrics
    from restaurant_ai.state import (
        LockedCount,
        LockedCountConfig,
        StateTimers,
        TableObservation,
        TableStateMachine,
    )
    from restaurant_ai.timers import SessionTracker

    rng = random.Random(seed)  # noqa: S311 (simulation, not security)
    camera, horizon = "load", int(hours * 3600)
    path = tmp / "load.sqlite"
    plans: dict[str, list[int]] = {}
    for i in range(tables):
        seated = [0] * horizon
        t = rng.randint(0, 1200)
        while t < horizon:
            length, party = rng.randint(1200, 5400), rng.randint(1, 4)
            brk = rng.randint(t + 300, t + length - 200) if rng.random() < 0.3 else -1
            for k in range(t, min(t + length, horizon)):
                seated[k] = 0 if brk <= k < brk + 150 else party
            t += length + rng.randint(300, 2400)
        plans[f"T{i + 1}"] = seated
    machines = {tid: TableStateMachine(tid, StateTimers(), capacity=4, start=T0) for tid in plans}
    counts = {tid: LockedCount(tid, LockedCountConfig(), capacity=4) for tid in plans}
    tracker = SessionTracker()
    handover: list[float] = []
    with DatabaseWriter(path) as db:
        db.call(lambda r: r.register_camera(camera))
        db.run_id = "load"
        db.call(lambda r: r.start_run("load", camera, T0))
        db.call(lambda r: _register_tables(r, camera, list(plans)))
        t_run = time.perf_counter()

        def send(event: dict[str, Any]) -> None:
            t0 = time.perf_counter()
            db.append(event)
            handover.append((time.perf_counter() - t0) * 1e6)

        for k in range(horizon):
            now = T0 + timedelta(seconds=k)
            for tid, seated in plans.items():
                seen = sum(rng.random() > 0.1 for _ in range(seated[k]))
                machine = machines[tid]
                for tr in machine.observe(TableObservation(now, seen)):
                    send(transition_event(camera, tr))
                    for done in tracker.on_transition(tr):
                        send(session_event(camera, done, now))
                change = counts[tid].update(now, seen, machine.base, machine.session_id)
                if change is not None:
                    tracker.on_count(change)
                    send(count_event(camera, change))
            if k % 30 == 0:
                open_now = list(tracker.open_sessions(now).values())
                db.defer(
                    partial(
                        Repository.upsert_open_sessions, camera_id=camera, sessions=open_now, at=now
                    )
                )
        end = T0 + timedelta(seconds=horizon)
        db.defer(lambda r: r.end_run("load", end))
        db.flush()
        pipeline_s = time.perf_counter() - t_run
        writer = {"writes": db.written, "failures": db.failures,
                  "job_ms_p50": round(statistics.median(db.job_ms), 3),
                  "job_ms_p99": round(sorted(db.job_ms)[int(len(db.job_ms) * 0.99)], 3),
                  "job_ms_max": round(max(db.job_ms), 3)}  # fmt: skip
    repo = Repository.open(path)
    t0 = time.perf_counter()
    metrics = hourly_metrics(repo, camera, T0, end)
    metrics_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    consistency = check_consistency(repo, now=end).as_dict()
    consistency_s = time.perf_counter() - t0
    rows = row_counts(repo)
    repo.close()
    return {
        "tables": tables,
        "hours": hours,
        "observations": horizon * tables,
        "events": len(handover),
        "rows": rows,
        "completed_sessions": len(tracker.completed),
        "pipeline_s": round(pipeline_s, 1),
        "handover_us_p50": round(statistics.median(handover), 2),
        "handover_us_max": round(max(handover), 1),
        "writer": writer,
        "hourly_metrics_s": round(metrics_s, 3),
        "mean_utilisation": round(statistics.mean(m.seat_utilisation or 0 for m in metrics), 3),
        "consistency_s": round(consistency_s, 3),
        "consistency": consistency,
        "db_kb": round(path.stat().st_size / 1024, 1),
    }


def _register_tables(repo: Repository, camera: str, tables: list[str]) -> None:
    """Minimal registry rows for the synthetic venue (no layout file)."""
    with repo.transaction() as c:
        c.execute(
            "INSERT INTO config_versions (camera_id, hash, created_at, content_json) "
            "VALUES (?, 'synthetic', ?, '{}')",
            (camera, T0.isoformat()),
        )
        for tid in tables:
            c.execute(
                "INSERT INTO restaurant_tables (camera_id, id, label, capacity, group_id, "
                "active, config_version_id) VALUES (?, ?, ?, 4, NULL, 1, 1)",
                (camera, tid, tid),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="History database on the stock clips (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "database_eval")
    parser.add_argument("--scale", type=float, default=0.1)
    parser.add_argument("--gap", type=float, default=60.0)
    args = parser.parse_args()
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for clip, camera in CLIPS.items():
            frames = ea.replay(clip, load_association_config(), args.root)
            results.append(evaluate_clip(clip, camera, frames, args.scale, args.gap, Path(tmp)))
        load = load_test(Path(tmp))
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "timer_scale": args.scale,
        "clips": results,
        "load": load,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# History database on the stock clips (Module 3.1)",
        "",
        f"Timers x {args.scale:g}; restart after an outage of {args.gap:g} s.",
        "",
        "| Clip | Events | Timelines = live | Replay adds | Consistency | Resume: unobserved (s) "
        "| Crash: abandoned / consistency | Handover p50 (us) | Write p50 / max (ms) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        c, res, cr = r["continuous"], r["resume"], r["crash"]
        lines.append(
            f"| {r['clip']} | {c['events']} | {c['timelines_match']} | "
            f"{c['replayed_events_added']} | {_verdict(c['consistency'])} | "
            f"{res['unobserved_s']} ({_verdict(res['consistency'])}) | "
            f"{cr['abandoned_sessions']} / {_verdict(cr['consistency'])} | "
            f"{c['handover_us_p50']} | {c['writer']['job_ms_p50']} / {c['writer']['job_ms_max']} |"
        )
    lines += [
        "",
        f"## Load: {load['tables']} tables, {load['hours']:g} h, 1 observation/s (synthetic)",
        "",
        f"- {load['observations']} observations, {load['events']} events, rows {load['rows']}, "
        f"{load['completed_sessions']} completed sessions, database {load['db_kb']} kB",
        f"- handover p50 {load['handover_us_p50']} us (max {load['handover_us_max']} us); "
        f"writer {load['writer']}",
        f"- hourly metrics {load['hourly_metrics_s']} s; consistency checks "
        f"{load['consistency_s']} s: {_verdict(load['consistency'])}",
    ]
    for f in load["consistency"]["findings"]:
        lines.append(f"  - {f['severity']}: {f['detail']}")
    for r in results:
        lines += ["", f"## {r['clip']}: sessions", ""]
        for mode in ("resume", "crash"):
            lines.append(f"- {mode}: {r[mode]['sessions']}")
            for f in r[mode]["consistency"]["findings"]:
                lines.append(f"  - {f['severity']}: {f['detail']}")
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


def _verdict(consistency: dict[str, Any]) -> str:
    if not consistency["ok"]:
        return f"FAIL ({consistency['errors']} errors)"
    return f"ok, {consistency['warnings']} warnings"


if __name__ == "__main__":
    raise SystemExit(main())
