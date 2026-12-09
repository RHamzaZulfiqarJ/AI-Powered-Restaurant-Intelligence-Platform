"""Module 2.9 — evaluate tabletop analysis without new labelling. CPU only.

Part 1, **stock clip**: the people pipeline (Modules 2.3-2.6, from the detection log)
and the object log (``run_objects.py``) are replayed together; every processed frame is
a tabletop check. Timers are scaled down (``--scale``) so the 15 s clip can show
them. Output: a per-second timeline per table (items, excess over the learned
baseline, people coverage, decision, table state) and crop sheets with the decision
drawn on each tabletop (faces pixelated) for visual verification.

Part 2, **cleaning delay on synthetic test streams** (plan acceptance: "cleaning-delay
metric produced on a test clip"): dining sessions where guests leave items and staff
clear the table after a known delay, with item-detection noise (items missed, false
items, guests covering the tabletop). Reported: Needs Cleaning detected, and the
measured cleaning delay (Needs Cleaning to the moment the tabletop became clear, the
Empty transition's ``since``) against the true one (grace expiry to cleared).

Usage:
    python scripts/evaluate/evaluate_tabletop.py
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.objects_log import read_object_log
from restaurant_ai.detection.records import read_detection_log
from restaurant_ai.detection.types import BoundingBox, Detection
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.occupancy.association import load_association_config
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.occupancy.tabletop import (
    TabletopAnalyzer,
    TabletopCheck,
    TabletopConfig,
    load_tabletop_config,
)
from restaurant_ai.state import (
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
CLIP, LAYOUT_ID = "mixkit_4385-1080", "cam01"


def scaled_tabletop(cfg: TabletopConfig, scale: float) -> TabletopConfig:
    return cfg.model_copy(
        update={
            "interval_seconds": cfg.interval_seconds * scale,
            "window_seconds": cfg.window_seconds * scale,
            "baseline_seconds": cfg.baseline_seconds * scale,
        }
    )


# ------------------------------------------------------------------------ part 1


def stock_clip(root: Path, scale: float, review: Path) -> dict[str, object]:
    states_cfg = load_table_states_config()
    timers = states_cfg.default.scaled(scale)
    tt_cfg = scaled_tabletop(load_tabletop_config(), scale)
    layout = load_layout(layout_path(LAYOUT_ID))
    objects = {
        r.frame_index: r for r in read_object_log(root.parent / "objects" / CLIP / "objects.jsonl")
    }
    frames = ea.replay(CLIP, load_association_config(), root)
    log = read_detection_log(root / CLIP / "detections.jsonl")
    by_time = {round((r.timestamp - log[0].timestamp).total_seconds(), 3): r for r in log}
    reader = FrameReader(Path(f"data/raw/public_mixkit/{CLIP}.mp4"))
    size = (int(reader.read(0).shape[1]), int(reader.read(0).shape[0]))
    analyzer = TabletopAnalyzer(layout, tt_cfg, size)
    machines = {
        t.id: TableStateMachine(t.id, timers, capacity=t.effective_capacity, start=T0)
        for t in layout.tables
    }
    timeline: dict[str, list[dict[str, object]]] = {t.id: [] for t in layout.tables}
    transitions = []
    sheets: dict[str, list[np.ndarray]] = {t.id: [] for t in layout.tables}
    last_second = -1
    try:
        for seconds, result in frames:
            ts = T0 + timedelta(seconds=seconds)
            record = by_time[min(by_time, key=lambda s: abs(s - seconds))]
            people = [p.to_detection() for p in record.people if p.confidence >= 0.25]
            assert result.association is not None
            for tid, m in machines.items():
                c = result.association.tables[tid]
                transitions += m.observe(TableObservation(ts, c.seated, c.ambiguous))
            obj = objects[record.frame_index].objects
            checks = analyzer.check(ts, obj, people, {t: m.base for t, m in machines.items()})
            for tid, check in checks.items():
                transitions += machines[tid].observe_tabletop(check.observation)
            second = int(seconds)
            if second != last_second:  # one timeline row and crop per second
                last_second = second
                image = reader.read(record.frame_index).copy()
                PrivacyFilter(BlurMethod.PIXELATE).apply(image, people)
                for tid, check in checks.items():
                    timeline[tid].append(row(second, check, machines[tid].state))
                    if second % 2 == 0:
                        sheets[tid].append(
                            crop(
                                image,
                                layout.table(tid).tabletop or layout.table(tid).polygon,
                                check,
                                obj,
                                tt_cfg,
                            )
                        )
    finally:
        reader.close()
    review.mkdir(parents=True, exist_ok=True)
    for tid, tiles in sheets.items():
        cv2.imwrite(str(review / f"{CLIP}_{tid}.jpg"), np.hstack(tiles))
    return {
        "clip": CLIP,
        "timer_scale": scale,
        "baselines": {t: analyzer.baseline(t) for t in machines},
        "timeline": timeline,
        "transitions": [
            f"{t.table_id}@{(t.timestamp - T0).total_seconds():.1f}s "
            f"{t.from_state.value}->{t.to_state.value} ({t.reason})"
            for t in transitions
        ],
    }


def row(second: int, check: TabletopCheck, state: TableState) -> dict[str, object]:
    return {
        "s": second,
        "items": check.items,
        "excess": check.excess,
        "coverage": check.coverage,
        "has_items": check.observation.has_items,
        "state": state.value,
    }


def crop(
    image: np.ndarray,
    surface: object,
    check: TabletopCheck,
    objects: tuple[Detection, ...],
    cfg: TabletopConfig,
) -> np.ndarray:
    from restaurant_ai.table_mapping.geometry import Polygon

    assert isinstance(surface, Polygon)
    h, w = image.shape[:2]
    pts = surface.to_pixels(w, h)
    view = image.copy()
    cv2.polylines(view, [pts], True, (255, 255, 0), 2)
    for o in objects:
        if o.class_name in cfg.item_classes and o.confidence >= cfg.min_confidence:
            b = o.box
            cv2.rectangle(view, (int(b.x1), int(b.y1)), (int(b.x2), int(b.y2)), (0, 255, 0), 2)
    x, y, bw, bh = cv2.boundingRect(pts)
    m = 40
    tile = view[max(0, y - m) : y + bh + m, max(0, x - m) : x + bw + m]
    tile = cv2.resize(tile, (300, max(1, int(300 * tile.shape[0] / tile.shape[1]))))
    tile = cv2.copyMakeBorder(tile, 0, max(0, 260 - tile.shape[0]), 0, 0, cv2.BORDER_CONSTANT)[:260]
    decision = {True: "ITEMS", False: "clear", None: "covered"}[check.observation.has_items]
    text = f"{check.timestamp - T0} {decision} x{check.excess} c{check.coverage:.1f}"
    cv2.putText(tile, text[-30:], (4, 252), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)
    return tile


# ------------------------------------------------------------------------ part 2


def synthetic_session(
    seed: int,
    timers: StateTimers,
    cfg: TabletopConfig,
    miss: float,
    false_item: float,
    clean_after: float,
) -> dict[str, float | bool | None]:
    """2 guests 20 min; they leave 2 items; staff clear ``clean_after`` s after the grace."""
    rng = random.Random(seed)  # noqa: S311 - simulation noise, not security
    layout = load_layout(layout_path(LAYOUT_ID))
    table = layout.tables[0]
    surface = table.tabletop or table.polygon
    cx, cy = surface.centroid
    w, h = 1920, 1080
    items = [
        Detection(41, "cup", 0.6, BoundingBox(cx * w - 8, cy * h - 20, cx * w + 8, cy * h)),
        Detection(45, "bowl", 0.5, BoundingBox(cx * w - 30, cy * h - 6, cx * w, cy * h + 4)),
    ]
    stray = Detection(41, "cup", 0.3, BoundingBox(cx * w + 10, cy * h - 15, cx * w + 25, cy * h))
    m = TableStateMachine(table.id, timers, capacity=table.effective_capacity, start=T0)
    analyzer = TabletopAnalyzer(layout, cfg, (w, h))
    arrive, leave = 120.0, 120.0 + 1200.0
    cleared_at = leave + timers.t_away_grace + clean_after
    end = cleared_at + 300.0
    needs_cleaning_at = empty_at = None
    t = 0.0
    while t < end:
        ts = T0 + timedelta(seconds=t)
        seated = 2 if arrive <= t < leave else 0
        transitions = m.observe(TableObservation(ts, seated))
        if abs(t / cfg.interval_seconds - round(t / cfg.interval_seconds)) < 1e-6:
            on_table = arrive + 300 <= t < cleared_at
            seen = [d for d in items if on_table and rng.random() >= miss]
            if rng.random() < false_item:
                seen.append(stray)
            covering = (
                [Detection(0, "person", 0.9, BoundingBox(0, 0, w, h))]
                if seated and rng.random() < 0.7
                else []
            )
            check = analyzer.check(ts, seen, covering, {table.id: m.base})[table.id]
            transitions += m.observe_tabletop(check.observation)
        for tr in transitions:  # the grace expires on a seated observation, not a tabletop check
            if tr.to_state is TableState.NEEDS_CLEANING and needs_cleaning_at is None:
                needs_cleaning_at = t
            if tr.to_state is TableState.EMPTY and needs_cleaning_at is not None:
                # cleaned when the tabletop became clear, not when that was confirmed
                assert tr.since is not None
                empty_at = empty_at or (tr.since - T0).total_seconds()
        t += 1.0
    true_delay = clean_after
    measured = (
        empty_at - needs_cleaning_at
        if empty_at is not None and needs_cleaning_at is not None
        else None
    )
    return {
        "needs_cleaning_detected": needs_cleaning_at is not None,
        "true_delay_s": true_delay,
        "measured_delay_s": measured,
        "error_s": None if measured is None else measured - true_delay,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate tabletop analysis (CPU)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument("--out", type=Path, default=reports_dir() / "benchmarks" / "tabletop_eval")
    parser.add_argument("--scale", type=float, default=0.1)
    parser.add_argument("--seeds", type=int, default=20)
    args = parser.parse_args()
    review = data_dir() / "processed" / "tabletop_review"
    clip = stock_clip(args.root, args.scale, review)

    timers = load_table_states_config().default
    cfg = load_tabletop_config()
    synth = []
    for miss, false_item in ((0.0, 0.0), (0.3, 0.02), (0.5, 0.05)):
        for clean_after in (60.0, 300.0, 900.0):
            runs = [
                synthetic_session(s, timers, cfg, miss, false_item, clean_after)
                for s in range(args.seeds)
            ]
            errors = [r["error_s"] for r in runs if r["error_s"] is not None]
            synth.append(
                {
                    "item_missed": miss,
                    "false_item": false_item,
                    "true_delay_s": clean_after,
                    "needs_cleaning_detected": sum(bool(r["needs_cleaning_detected"]) for r in runs)
                    / len(runs),
                    "delay_error_mean_s": round(statistics.fmean(errors), 1) if errors else None,
                    "delay_error_max_s": round(max(errors, key=abs), 1) if errors else None,
                }
            )
    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "config": cfg.model_dump(),
        "stock_clip": clip,
        "synthetic": {"seeds": args.seeds, "results": synth},
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8"
    )
    lines = [
        "# Tabletop evaluation (Module 2.9)",
        "",
        f"## Stock clip {CLIP} (timers x {args.scale:g}), decision per second",
        "",
        "Per table: `has_items` per second (I = items, . = clear, ? = covered) and state.",
        "",
    ]
    timeline = clip["timeline"]
    assert isinstance(timeline, dict)
    for tid, rows in timeline.items():
        marks = "".join({True: "I", False: ".", None: "?"}[r["has_items"]] for r in rows)
        states = " ".join(f"{r['s']}:{str(r['state'])[:3]}" for r in rows)
        lines.append(f"- **{tid}** `{marks}`  ({states})")
    lines += ["", "Transitions: " + "; ".join(clip["transitions"]), ""]  # type: ignore[arg-type]
    lines += [
        "## Cleaning delay on synthetic test streams",
        "",
        f"{args.seeds} sessions per row: 2 guests for 20 min leave 2 items; staff clear the "
        "table a known time after the Away grace. Item detection noise per check: item "
        "missed, false item; guests cover the tabletop in 70 % of checks while seated.",
        "",
        "| Item missed | False item | True cleaning delay (s) | Needs Cleaning detected "
        "| Delay error mean (s) | Delay error worst (s) |",
        "|---|---|---|---|---|---|",
    ]
    for r in synth:
        lines.append(
            f"| {r['item_missed']} | {r['false_item']} | {r['true_delay_s']:g} "
            f"| {r['needs_cleaning_detected']:.2f} | {r['delay_error_mean_s']} "
            f"| {r['delay_error_max_s']} |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
