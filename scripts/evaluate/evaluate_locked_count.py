"""Module 2.8 — evaluate the locked occupancy count without new labelling. CPU only.

Part 1, **scenarios with a known party size** (3 FPS, configured timers): the table's
state machine (2.7) and locked count (2.8) run on simulated seated counts. Noise per
frame: each guest missed, a false "seated" blip, a dropped frame. Occlusions hide
guests without changing the true party size; a visitor who stops by is not part of it.

Scored per run, against the true party size:
    accuracy           share of time the locked count is right
    settled accuracy   the same, excluding the settling time after each true change
                       (state confirmation or count timer + evidence window)
    longest wrong      longest continuous wrong stretch outside settling time
                       (a count that stays wrong would show here: "never stuck")
    changes / hour     locked-count changes

Part 2, **stock clips** (timers x ``--scale``): locked count per table at every second
with derived human truth (Module 2.6), after warm-up.

Usage:
    python scripts/evaluate/evaluate_locked_count.py
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.occupancy.association import load_association_config
from restaurant_ai.state import (
    LockedCount,
    LockedCountConfig,
    StateTimers,
    TableObservation,
    TableStateMachine,
    load_table_states_config,
)
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path

sys.path.insert(0, str(Path(__file__).parent))
import evaluate_association as ea

T0 = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
FPS = 3.0


@dataclass(frozen=True)
class Segment:
    seconds: float
    party: int  # true number of customers at the table
    hidden: int = 0  # of which not visible (occlusion)
    visitor: int = 0  # extra people seated who are not customers of the table


def occluded(seconds: float, party: int, hidden: int, every: float, length: float) -> list[Segment]:
    """``party`` for ``seconds``; ``hidden`` guests hidden for ``length`` s every ``every`` s."""
    out: list[Segment] = []
    t = 0.0
    while t < seconds:
        out.append(Segment(min(every - length, seconds - t), party))
        t += every - length
        if t < seconds:
            out.append(Segment(min(length, seconds - t), party, hidden))
            t += length
    return out


SCENARIOS: dict[str, list[Segment]] = {
    "couple, third guest joins, one leaves early": [
        Segment(60, 0), Segment(600, 2), Segment(900, 3), Segment(600, 2), Segment(400, 0),
    ],
    "family of four, waiters hide two guests 30 s every 2 min": [
        Segment(60, 0), *occluded(1800, 4, 2, every=120, length=30), Segment(400, 0),
    ],
    "one long occlusion (90 s, two of three guests)": [
        Segment(60, 0), Segment(600, 3), Segment(90, 3, hidden=2), Segment(600, 3),
        Segment(400, 0),
    ],
    "visitor stops by for 20 s": [
        Segment(60, 0), Segment(600, 2), Segment(20, 2, visitor=1), Segment(600, 2),
        Segment(400, 0),
    ],
}  # fmt: skip
NOISE = {"light": (0.1, 0.01, 0.02), "moderate": (0.3, 0.03, 0.05), "heavy": (0.5, 0.05, 0.1)}


def settle_windows(
    segments: list[Segment], timers: StateTimers, counts: LockedCountConfig
) -> list[tuple[float, float]]:
    """Periods after each true party change in which the count cannot be right yet."""
    out, t, prev = [], 0.0, 0
    for seg in segments:
        if seg.party != prev:
            if prev == 0:
                lag = timers.t_enter + timers.evidence_window
            elif seg.party == 0:  # guests leave: Away, then the grace, then 0
                lag = timers.t_away_grace + timers.evidence_window
            elif seg.party > prev:
                lag = counts.t_count_change + counts.evidence_window
            else:
                lag = counts.t_count_drop + counts.evidence_window
            out.append((t, t + lag + 1.0))
        t += seg.seconds
        prev = seg.party
    return out


def run_scenario(
    segments: list[Segment],
    timers: StateTimers,
    counts: LockedCountConfig,
    noise: tuple[float, float, float],
    seed: int,
    fps: float = FPS,
) -> dict[str, float]:
    rng = random.Random(seed)  # noqa: S311 - simulation noise, not security
    missed, blip, dropped = noise
    machine = TableStateMachine("T", timers, capacity=6, start=T0)
    locked = LockedCount("T", counts, capacity=6)
    settle = settle_windows(segments, timers, counts)
    dt = 1 / fps
    t, right, total, settled_right, settled_total = 0.0, 0.0, 0.0, 0.0, 0.0
    wrong_run = longest_wrong = 0.0
    changes = 0
    for seg in segments:
        end = t + seg.seconds
        while t < end - 1e-9:
            ts = T0 + timedelta(seconds=t)
            seen: int | None = None
            if rng.random() < dropped:
                machine.tick(ts)
            else:
                visible = seg.party - seg.hidden + seg.visitor
                seen = sum(rng.random() >= missed for _ in range(visible)) + (rng.random() < blip)
                machine.observe(TableObservation(ts, seen))
            if locked.update(ts, seen, machine.base, machine.session_id) is not None:
                changes += 1
            ok = locked.locked == seg.party
            right += ok * dt
            total += dt
            if not any(a <= t < b for a, b in settle):
                settled_right += ok * dt
                settled_total += dt
                wrong_run = 0.0 if ok else wrong_run + dt
                longest_wrong = max(longest_wrong, wrong_run)
            else:
                wrong_run = 0.0
            t += dt
    hours = total / 3600
    return {
        "accuracy": right / total,
        "settled_accuracy": settled_right / settled_total if settled_total else 1.0,
        "longest_wrong_s": longest_wrong,
        "changes_per_hour": changes / hours,
    }


def clips(scale: float, root: Path, fps: float | None = None) -> list[dict[str, object]]:
    cfg = load_table_states_config()
    timers, counts = cfg.default.scaled(scale), cfg.locked_count.scaled(scale)
    truth_labels, _ = ea.derive_truth(root)
    warm_up = max(timers.t_enter, load_association_config().seated_dwell_seconds) + 1.0
    rows = []
    for clip in sorted({lab.clip for lab in truth_labels}):
        layout = load_layout(layout_path(ea.LAYOUTS[clip]))
        frames = ea.replay(clip, load_association_config(), root, fps)
        machines = {
            t.id: TableStateMachine(t.id, timers, capacity=t.effective_capacity, start=T0)
            for t in layout.tables
        }
        locks = {
            t.id: LockedCount(t.id, counts, capacity=t.effective_capacity) for t in layout.tables
        }
        series: dict[float, dict[str, int | None]] = {}
        for seconds, result in frames:
            ts = T0 + timedelta(seconds=seconds)
            assert result.association is not None
            for tid, m in machines.items():
                c = result.association.tables[tid]
                m.observe(TableObservation(ts, c.seated, c.ambiguous))
                locks[tid].update(ts, c.seated, m.base, m.session_id)
            series[seconds] = {tid: lc.locked for tid, lc in locks.items()}
        errors = []
        for lab in truth_labels:
            if lab.clip != clip or lab.time_s < warm_up:
                continue
            nearest = min(series, key=lambda s: abs(s - lab.time_s))
            predicted = series[nearest][lab.table_id]
            errors.append((predicted if predicted is not None else 0) - lab.seated_count)
        rows.append(
            {
                "clip": clip,
                "table_observations": len(errors),
                "exact": round(sum(e == 0 for e in errors) / len(errors), 3) if errors else None,
                "mae": round(statistics.fmean(abs(e) for e in errors), 3) if errors else None,
                "bias": round(statistics.fmean(errors), 3) if errors else None,
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the locked count (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "locked_count_eval"
    )
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--scale", type=float, default=0.1)
    parser.add_argument("--fps", type=float, default=FPS, help="Scenario processing rate (4.1)")
    args = parser.parse_args()
    cfg = load_table_states_config()
    timers, counts = cfg.default, cfg.locked_count

    rows: list[dict[str, object]] = []
    for name, segments in SCENARIOS.items():
        for level, noise in NOISE.items():
            runs = [
                run_scenario(segments, timers, counts, noise, s, args.fps)
                for s in range(args.seeds)
            ]
            agg: dict[str, list[float]] = defaultdict(list)
            for r in runs:
                for k, v in r.items():
                    agg[k].append(v)
            rows.append(
                {
                    "scenario": name,
                    "noise": level,
                    "accuracy": round(statistics.fmean(agg["accuracy"]), 3),
                    "settled_accuracy": round(statistics.fmean(agg["settled_accuracy"]), 3),
                    "worst_settled_accuracy": round(min(agg["settled_accuracy"]), 3),
                    "longest_wrong_s_max": round(max(agg["longest_wrong_s"]), 1),
                    "changes_per_hour": round(statistics.fmean(agg["changes_per_hour"]), 1),
                }
            )
    clip_rows = clips(args.scale, args.root, args.fps)
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "timers": timers.model_dump(),
        "locked_count": counts.model_dump(),
        "noise": NOISE,
        "seeds": args.seeds,
        "scenarios": rows,
        "stock_clips": {"timer_scale": args.scale, "results": clip_rows},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Locked count evaluation (Module 2.8)",
        "",
        f"## Scenarios with known party size ({args.seeds} seeds, {args.fps:g} FPS, "
        "configured timers)",
        "",
        "Noise = (guest missed, false seated blip, dropped frame) per frame: "
        + ", ".join(f"{k} {v}" for k, v in NOISE.items())
        + ". *Settled* excludes the settling time after each true change.",
        "",
        "| Scenario | Noise | Accuracy | Settled accuracy (mean / worst run) "
        "| Longest wrong stretch, settled (s, worst run) | Count changes / hour |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row['scenario']} | {row['noise']} | {row['accuracy']} "
            f"| {row['settled_accuracy']} / {row['worst_settled_accuracy']} "
            f"| {row['longest_wrong_s_max']} | {row['changes_per_hour']} |"
        )
    lines += [
        "",
        f"## Stock clips (timers x {args.scale:g}): locked count vs derived human truth",
        "",
        "| Clip | Table observations (after warm-up) | Exact | MAE | Bias |",
        "|---|---|---|---|---|",
    ]
    for c in clip_rows:
        lines.append(
            f"| {c['clip']} | {c['table_observations']} | {c['exact']} | {c['mae']} | {c['bias']} |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
