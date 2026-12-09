"""Module 2.10 — restart test on the stock clip. CPU only.

Replays clip 4385 through the pipeline (Modules 2.3-2.6), the table states (2.7) and
locked counts (2.8), with timers scaled down (``--scale``), twice:

* **continuous**;
* **restarted**: a snapshot halfway through, a new process (all objects rebuilt from
  the snapshot file) and an outage of ``--gap`` seconds before the rest of the clip.

The restarted run must keep the same sessions (ids, start times) and account the gap
as **unobserved** time, never as empty time.

Usage:
    python scripts/evaluate/evaluate_timers.py
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.occupancy.association import AssociationResult, load_association_config
from restaurant_ai.state import TableMonitor, load_table_states_config
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.timers import (
    UNOBSERVED,
    SessionTracker,
    TableTimeline,
    load_snapshot,
    save_snapshot,
)

sys.path.insert(0, str(Path(__file__).parent))
import evaluate_association as ea

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
CLIP, LAYOUT_ID = "mixkit_4385-1080", "cam01"


class Run:
    def __init__(self, layout_id: str, scale: float, start: datetime) -> None:
        cfg = load_table_states_config()
        self.layout = load_layout(layout_path(layout_id))
        self.monitor = TableMonitor(
            self.layout,
            cfg.default.scaled(scale),
            start=start,
            counts=cfg.locked_count.scaled(scale),
        )
        self.sessions = SessionTracker(min_session_seconds=120 * scale)
        self.timelines = {t: TableTimeline(t, start) for t in self.monitor.machines}

    def step(self, ts: datetime, association: AssociationResult | None) -> None:
        for tr in self.monitor.update(ts, association):
            self.timelines[tr.table_id].add(tr)
            self.sessions.on_transition(tr)
        for change in self.monitor.count_changes:
            self.sessions.on_count(change)

    def result(self, end: datetime) -> dict[str, object]:
        return {
            "sessions": {
                tid: {"session": s.session_id, "start_s": (s.start - T0).total_seconds()}
                for tid, s in sorted(self.sessions.open_sessions().items())
            },
            "completed": [s.as_dict() for s in self.sessions.completed],
            "durations_s": {
                tid: {k: round(v, 1) for k, v in sorted(tl.durations(end).items())}
                for tid, tl in sorted(self.timelines.items())
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Restart test on the stock clip (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "timers_eval")
    parser.add_argument("--scale", type=float, default=0.1)
    parser.add_argument("--gap", type=float, default=60.0, help="Outage at the restart (s)")
    args = parser.parse_args()
    frames = ea.replay(CLIP, load_association_config(), args.root)
    half = frames[len(frames) // 2][0]

    continuous = Run(LAYOUT_ID, args.scale, T0)
    for seconds, result in frames:
        continuous.step(T0 + timedelta(seconds=seconds), result.association)
    end_continuous = T0 + timedelta(seconds=frames[-1][0])

    first = Run(LAYOUT_ID, args.scale, T0)
    for seconds, result in frames:
        if seconds >= half:
            break
        first.step(T0 + timedelta(seconds=seconds), result.association)
        taken = T0 + timedelta(seconds=seconds)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "snapshot.json"
        save_snapshot(
            path, camera_id=LAYOUT_ID, layout_hash=first.layout.content_hash(), taken_at=taken,
            tables=first.monitor.snapshot(), sessions=first.sessions.snapshot(),
        )  # fmt: skip
        data = load_snapshot(path, camera_id=LAYOUT_ID, layout_hash=first.layout.content_hash())
    assert data is not None
    second = Run(LAYOUT_ID, args.scale, taken)  # a new process
    second.monitor.restore(data["tables"])
    second.sessions.restore(data["sessions"])
    second.timelines = {
        tid: TableTimeline(tid, T0, initial=first.timelines[tid].initial, changes=list(tl.changes))
        for tid, tl in first.timelines.items()
    }  # the history before the restart comes from the event log in production
    for seconds, result in frames:
        if seconds >= half:
            second.step(T0 + timedelta(seconds=seconds + args.gap), result.association)
    end_restarted = T0 + timedelta(seconds=frames[-1][0] + args.gap)

    a, b = continuous.result(end_continuous), second.result(end_restarted)
    sessions_a, sessions_b = a["sessions"], b["sessions"]
    assert isinstance(sessions_a, dict) and isinstance(sessions_b, dict)

    def shifted(entry: dict[str, float]) -> dict[str, float]:
        """A session that started after the restart starts ``gap`` s later there."""
        if entry["start_s"] < half:
            return entry
        return {**entry, "start_s": round(entry["start_s"] + args.gap, 6)}

    resumed = sorted(t for t, e in sessions_a.items() if e["start_s"] < half)
    same_sessions = {t: shifted(e) for t, e in sessions_a.items()} == {
        t: {**e, "start_s": round(e["start_s"], 6)} for t, e in sessions_b.items()
    }
    durations_a = a["durations_s"]
    durations_b = b["durations_s"]
    assert isinstance(durations_a, dict) and isinstance(durations_b, dict)
    unobserved = {t: durations_b[t].get(UNOBSERVED, 0.0) for t in durations_b}
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "clip": CLIP,
        "timer_scale": args.scale,
        "restart_at_s": round(half, 2),
        "gap_s": args.gap,
        "sessions_resumed": resumed,
        "sessions_consistent": same_sessions,
        "continuous": a,
        "restarted": b,
        "unobserved_s_after_restart": unobserved,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Restart test on the stock clip (Module 2.10)",
        "",
        f"Clip `{CLIP}`, timers x {args.scale:g}. Restart at {half:.1f} s from a snapshot "
        f"file, after an outage of {args.gap:g} s.",
        "",
        f"Sessions in progress at the restart ({', '.join(resumed)}) resumed with the same id "
        f"and start; sessions started later are shifted by the gap: **{same_sessions}**",
        "",
        "| Table | Session (continuous) | Session (restarted) | Durations, continuous (s) "
        "| Durations, restarted (s) |",
        "|---|---|---|---|---|",
    ]
    sa, sb = a["sessions"], b["sessions"]
    assert isinstance(sa, dict) and isinstance(sb, dict)
    for tid in sorted(durations_a):
        lines.append(
            f"| {tid} | {sa.get(tid, '-')} | {sb.get(tid, '-')} | {durations_a[tid]} "
            f"| {durations_b[tid]} |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
