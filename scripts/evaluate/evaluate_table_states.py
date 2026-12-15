"""Module 2.7 — evaluate the table state machine without new labelling. CPU only.

Part 1, **scenario replays**: synthetic dining scenarios at the production rate
(3 FPS) with the configured (plan default) timers. Each scenario is run clean and
with noise: seated people missed in a share of frames, false one-frame "seated" blips,
and dropped frames. Compared with the clean run: false transitions, missed
transitions, mean delay of matched transitions.

Part 2, **stock clips**: clips 4385 and 12933 are 10 to 15 s long, so the timers are
scaled down ten times (``--scale``). The machine runs on the pipeline's per-table
seated counts (Module 2.6) and, separately, on the per-table counts derived from the
human posture and role labels (one per second, as in Module 2.6). Transitions are
compared (a transition matches if same table and target state within the scaled
30 s plus the pipeline's seated dwell, which the derived truth does not have).

Usage:
    python scripts/evaluate/evaluate_table_states.py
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
    StateTimers,
    TableObservation,
    TableStateMachine,
    TabletopObservation,
    Transition,
    load_table_states_config,
)
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path

sys.path.insert(0, str(Path(__file__).parent))
import evaluate_association as ea

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
FPS = 3.0

# ----------------------------------------------------------------------- scenarios


@dataclass(frozen=True)
class Segment:
    seconds: float
    seated: int
    items: bool | None = None  # tabletop: None = not observed
    observed: bool = True


SCENARIOS: dict[str, list[Segment]] = {
    "meal with restroom and smoke breaks": [
        Segment(120, 0, False),
        Segment(1200, 2, True),
        Segment(240, 1, True),  # one guest at the restroom: still occupied
        Segment(600, 2, True),
        Segment(180, 0, True),  # both out for a smoke: away, then back
        Segment(600, 2, True),
        Segment(400, 0, True),  # gone: away, then needs cleaning after the grace
        Segment(300, 0, False),  # cleared: empty after t_clean_confirm
    ],
    "quick coffee": [Segment(60, 0, False), Segment(480, 1, True), Segment(500, 0, False)],
    "waiter visits an empty table": [
        seg for _ in range(10) for seg in (Segment(110, 0, False), Segment(10, 1, False))
    ],
    "camera outage during a meal": [
        Segment(60, 0, False),
        Segment(600, 3, True),
        Segment(120, 3, True, observed=False),
        Segment(600, 3, True),
        Segment(400, 0, False),
    ],
    "crowd at a 4-seat table": [
        Segment(60, 0, False),
        Segment(300, 4, True),
        Segment(180, 6, True),  # over capacity for 3 min: needs verification
        Segment(300, 4, True),
    ],
}
NOISE = {  # (missed share, false blip share, dropped frame share)
    "clean": (0.0, 0.0, 0.0),
    "light": (0.1, 0.01, 0.02),
    "moderate": (0.3, 0.03, 0.05),
    "heavy": (0.5, 0.05, 0.1),
}


def run_scenario(
    segments: list[Segment],
    timers: StateTimers,
    noise: tuple[float, float, float],
    seed: int,
    fps: float = FPS,
) -> list[Transition]:
    rng = random.Random(seed)  # noqa: S311 - simulation noise, not security
    missed, blip, dropped = noise
    m = TableStateMachine("T", timers, capacity=4, start=T0)
    out: list[Transition] = []
    t, next_tabletop = 0.0, 0.0
    for seg in segments:
        end = t + seg.seconds
        while t < end - 1e-9:
            ts = T0 + timedelta(seconds=t)
            if not seg.observed or rng.random() < dropped:
                out += m.tick(ts)
            else:
                seated = sum(rng.random() >= missed for _ in range(seg.seated))
                if rng.random() < blip:
                    seated += 1
                out += m.observe(TableObservation(ts, seated))
                if t >= next_tabletop - 1e-9:  # tabletop every 5 s, at any rate
                    out += m.observe_tabletop(TabletopObservation(ts, seg.items))
                    next_tabletop += 5.0
            t += 1 / fps
    return out


def compare(
    truth: list[Transition], predicted: list[Transition], match_s: float
) -> dict[str, float | int | None]:
    """Greedy match by (table, target state) within ``match_s``."""
    unmatched = list(predicted)
    delays: list[float] = []
    missed = 0
    for tr in truth:
        hit = next(
            (
                p
                for p in unmatched
                if p.table_id == tr.table_id
                and p.to_state is tr.to_state
                and abs((p.timestamp - tr.timestamp).total_seconds()) <= match_s
            ),
            None,
        )
        if hit is None:
            missed += 1
        else:
            unmatched.remove(hit)
            delays.append((hit.timestamp - tr.timestamp).total_seconds())
    return {
        "expected": len(truth),
        "predicted": len(predicted),
        "matched": len(delays),
        "missed": missed,
        "false": len(unmatched),
        "mean_delay_s": round(statistics.fmean(delays), 2) if delays else None,
    }


# ----------------------------------------------------------------------- stock clips


def machines(timers: StateTimers, capacity: dict[str, int]) -> dict[str, TableStateMachine]:
    return {
        tid: TableStateMachine(tid, timers, capacity=c, start=T0) for tid, c in capacity.items()
    }


def clip_transitions(
    timers: StateTimers, root: Path, fps: float | None = None
) -> dict[str, dict[str, list[Transition]]]:
    """Per clip: transitions from the pipeline's counts and from the derived truth."""
    truth_labels, _ = ea.derive_truth(root)
    config = load_association_config()
    out: dict[str, dict[str, list[Transition]]] = {}
    for clip in sorted({lab.clip for lab in truth_labels}):
        frames = ea.replay(clip, config, root, fps)
        layout = load_layout(layout_path(ea.LAYOUTS[clip]))
        capacity = {t.id: t.effective_capacity for t in layout.tables}

        predicted = machines(timers, capacity)
        pred: list[Transition] = []
        for seconds, result in frames:
            ts = T0 + timedelta(seconds=seconds)
            assert result.association is not None
            for tid, m in predicted.items():
                count = result.association.tables[tid]
                pred += m.observe(TableObservation(ts, count.seated, count.ambiguous))
        reference = machines(timers, capacity)
        ref: list[Transition] = []
        by_time: dict[float, dict[str, int]] = defaultdict(dict)
        for lab in truth_labels:
            if lab.clip == clip:
                by_time[lab.time_s][lab.table_id] = lab.seated_count
        for seconds in sorted(by_time):
            ts = T0 + timedelta(seconds=seconds)
            for tid, m in reference.items():
                ref += m.observe(TableObservation(ts, by_time[seconds].get(tid, 0)))
        out[clip] = {"pipeline": pred, "truth": ref}
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the table state machine (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "table_states_eval"
    )
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--scale", type=float, default=0.1, help="Timer scale for stock clips")
    parser.add_argument("--match-s", type=float, default=60.0, help="Scenario matching window")
    parser.add_argument("--fps", type=float, default=FPS, help="Scenario processing rate (4.1)")
    args = parser.parse_args()
    timers = load_table_states_config().default

    scenario_rows: list[dict[str, object]] = []
    for name, segments in SCENARIOS.items():
        clean = run_scenario(segments, timers, NOISE["clean"], seed=0, fps=args.fps)
        hours = sum(s.seconds for s in segments) / 3600
        for level, noise in NOISE.items():
            if level == "clean":
                continue
            totals: dict[str, list[float]] = defaultdict(list)
            for seed in range(args.seeds):
                run = run_scenario(segments, timers, noise, seed, args.fps)
                c = compare(clean, run, args.match_s)
                for k, v in c.items():
                    if v is not None:
                        totals[k].append(float(v))
            scenario_rows.append(
                {
                    "scenario": name,
                    "noise": level,
                    "expected": [f"{t.from_state.value}->{t.to_state.value}" for t in clean],
                    "missed_mean": round(statistics.fmean(totals["missed"]), 2),
                    "false_mean": round(statistics.fmean(totals["false"]), 2),
                    "false_per_hour": round(statistics.fmean(totals["false"]) / hours, 2),
                    "mean_delay_s": round(statistics.fmean(totals["mean_delay_s"]), 1)
                    if totals["mean_delay_s"]
                    else None,
                }
            )

    scaled = timers.scaled(args.scale)
    # The derived truth is sampled once per second: an unobserved threshold at or below
    # that spacing would read every sample gap as an outage (Module 2.10 reconciling).
    scaled = scaled.model_copy(update={"t_unknown": max(scaled.t_unknown, 3.0)})
    clips = clip_transitions(scaled, args.root, args.fps)
    clip_rows = []
    for clip, runs in clips.items():
        # the derived truth has no seated dwell (Module 2.6): the pipeline is expected to
        # lag by it, on top of the scaled timer tolerance
        window = 30 * args.scale + load_association_config().seated_dwell_seconds
        c = compare(runs["truth"], runs["pipeline"], match_s=window)
        clip_rows.append(
            {
                "clip": clip,
                **c,
                "truth": [f"{t.table_id}@{(t.timestamp - T0).total_seconds():.1f}s "
                          f"{t.from_state.value}->{t.to_state.value}" for t in runs["truth"]],
                "pipeline": [f"{t.table_id}@{(t.timestamp - T0).total_seconds():.1f}s "
                             f"{t.from_state.value}->{t.to_state.value}" for t in runs["pipeline"]],
            }
        )  # fmt: skip

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "timers": timers.model_dump(),
        "noise": NOISE,
        "seeds": args.seeds,
        "scenarios": scenario_rows,
        "stock_clips": {"timer_scale": args.scale, "results": clip_rows},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Table state machine evaluation (Module 2.7)",
        "",
        f"## Scenario replays ({args.seeds} noise seeds each, {args.fps:g} FPS, "
        "plan default timers)",
        "",
        "Noise = (seated people missed, false one-frame seated blip, dropped frame) per frame: "
        + ", ".join(f"{k} {v}" for k, v in NOISE.items() if k != "clean")
        + ". Compared with the clean run of the same scenario.",
        "",
        "| Scenario | Noise | Expected transitions (clean) | Missed (mean) | False (mean) "
        "| False / hour | Mean delay (s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in scenario_rows:
        expected = ", ".join(r["expected"]) if r["noise"] == "light" else "same"  # type: ignore[arg-type]
        lines.append(
            f"| {r['scenario']} | {r['noise']} | {expected} | {r['missed_mean']} "
            f"| {r['false_mean']} | {r['false_per_hour']} | {r['mean_delay_s']} |"
        )
    lines += [
        "",
        f"## Stock clips (timers x {args.scale:g}): pipeline vs derived human truth",
        "",
        "| Clip | Truth transitions | Pipeline transitions | Matched | Missed | False "
        "| Mean delay (s) |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in clip_rows:
        lines.append(
            f"| {row['clip']} | {row['expected']} | {row['predicted']} | {row['matched']} "
            f"| {row['missed']} | {row['false']} | {row['mean_delay_s']} |"
        )
    for row in clip_rows:
        for kind in ("truth", "pipeline"):
            events = row[kind]
            assert isinstance(events, list)
            lines += ["", f"`{row['clip']}` {kind}: " + "; ".join(events)]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
