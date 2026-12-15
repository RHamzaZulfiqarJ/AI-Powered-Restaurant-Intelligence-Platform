"""Module 3.5 — evaluate the automatic table layout on the stock clips (CPU, no labels).

The recorded detections of each clip (people every frame, objects every processed
frame) are replayed through the engine twice: once with the **hand-drawn** layout,
once with **no layout** (automatic discovery). The hand-drawn layouts serve as the
reference; nothing new is labelled.

1. **Layout match**: each hand table is matched to the automatic table whose tabletop
   overlaps it most (IoU >= 0.5); reports matches, extra automatic tables, capacity.
2. **Occupancy agreement**: on every frame where both runs have the matched table,
   the displayed state and the locked party size are compared.

Clips are short, so they are looped (``--loops``) with timers scaled like the other
stock-clip evaluations (``--scale 0.1``), and the object check runs on every
processed frame (the recorded objects exist only for those frames).

    python scripts/evaluate/evaluate_auto_layout.py
"""

from __future__ import annotations

import argparse
import itertools
import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2

from restaurant_ai.camera import offline
from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.objects_log import read_object_log
from restaurant_ai.detection.records import read_detection_log
from restaurant_ai.detection.types import DetectionResult, InferenceTiming
from restaurant_ai.layout_discovery import load_auto_layout_config
from restaurant_ai.layout_discovery.discovery import iou
from restaurant_ai.pipeline.engine import CameraEngine, FrameOutput
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout

CLIPS = [  # clip, hand layout, people log
    ("mixkit_4385-1080", "cam01", "detections/mixkit_4385-1080/detections.jsonl"),
    ("mixkit_12933-720", "stock_12933", "detections/mixkit_12933-720/detections.jsonl"),
]
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
MATCH_IOU = 0.5


class Logged:
    """Replays recorded detections by frame index (people or objects)."""

    def __init__(self, records: dict[int, DetectionResult]) -> None:
        self.records = records
        self.current = 0
        self.name = "logged"

    def predict(self, image: Image) -> DetectionResult:
        hit = self.records.get(self.current)
        if hit is None:  # nearest earlier record
            earlier = [i for i in self.records if i <= self.current]
            hit = self.records[max(earlier)] if earlier else None
        h, w = image.shape[:2]
        if hit is None:
            return DetectionResult((), w, h, InferenceTiming(0, 0, 0), "logged")
        return hit


def bbox(p: Polygon) -> tuple[float, float, float, float]:
    xs, ys = [q[0] for q in p.points], [q[1] for q in p.points]
    return (min(xs), min(ys), max(xs), max(ys))


def video_fps(video: Path) -> float:
    capture = cv2.VideoCapture(str(video))
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    capture.release()
    return float(fps)


def frames(video: Path, stride: int, loops: int) -> Iterator[Frame]:
    capture = cv2.VideoCapture(str(video))
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    duration = timedelta(seconds=count / fps)
    for loop in range(loops):
        yield from offline.iter_video_frames(video, start_time=T0 + loop * duration, stride=stride)


def run(
    clip: str,
    layout: CameraLayout | None,
    people_log: Path,
    loops: int,
    scale: float,
    fps: float | None = None,
) -> list[tuple[FrameOutput, CameraLayout | None]]:
    """``fps`` None: every frame of the object log (its stride, 3 FPS); otherwise the
    clip processed at ``fps`` (the object log must then hold every frame), with furniture
    checked at most every 1/3 s, as at 3 FPS (Module 4.1)."""
    objects = read_object_log(data_dir() / "processed" / "objects" / clip / "objects.jsonl")
    log_stride = objects[1].frame_index - objects[0].frame_index
    video = data_dir() / "raw" / "public_mixkit" / f"{clip}.mp4"
    native = video_fps(video)
    stride = log_stride if fps is None else max(1, round(native / fps))
    if stride % log_stride:
        raise SystemExit(f"{clip}: objects logged every {log_stride} frames; need every frame")
    people = Logged({})
    obj = Logged({})
    out: list[tuple[FrameOutput, CameraLayout | None]] = []
    interval = 0.0 if fps is None else 0.33  # 0.33: the 3 FPS pace at any rate
    auto = load_auto_layout_config().model_copy(
        update={"object_interval_s": interval, "burst_interval_s": interval}
    )
    engine = CameraEngine(
        "eval", native / stride, layout, people, obj, timer_scale=scale,
        auto_layout=auto if layout is None else None,
    )  # fmt: skip
    for f in frames(video, stride, loops):
        h, w = f.image.shape[:2]
        if not people.records:
            people.records = {
                r.frame_index: DetectionResult(
                    tuple(p.to_detection() for p in r.people), w, h,
                    InferenceTiming(0, r.inference_ms, 0), r.model,
                )
                for r in read_detection_log(people_log)
            }  # fmt: skip
            obj.records = {
                r.frame_index: DetectionResult(r.objects, w, h, InferenceTiming(0, 1, 0), r.model)
                for r in objects
            }
        people.current = obj.current = f.sequence
        out.append((engine.process(f), engine.layout))
    engine.finish()
    return out


def evaluate(
    clip: str, hand_id: str, people_log: str, loops: int, scale: float, fps: float | None = None
) -> dict[str, Any]:
    hand = load_layout(layout_path(hand_id))
    log = data_dir() / "processed" / people_log
    ref = run(clip, hand, log, loops, scale, fps)
    auto = run(clip, None, log, loops, scale, fps)
    final = auto[-1][1]
    first = next((i for i, (_, layout) in enumerate(auto) if layout is not None), None)
    changes = sum(
        1
        for (_, a), (_, b) in itertools.pairwise(auto)
        if b is not None and (a is None or a.content_hash() != b.content_hash())
    )
    matches: dict[str, str] = {}
    tables = []
    for t in hand.tables:
        ref_box = bbox(t.tabletop or t.polygon)
        best, best_iou = None, 0.0
        for a in final.tables if final else ():
            score = iou(bbox(a.tabletop or a.polygon), ref_box)
            if score > best_iou:
                best, best_iou = a, score
        matched = best is not None and best_iou >= MATCH_IOU
        if matched:
            assert best is not None
            matches[t.id] = best.id
        tables.append({
            "hand": t.id, "hand_capacity": t.effective_capacity,
            "auto": best.id if matched and best else None,
            "auto_capacity": best.effective_capacity if matched and best else None,
            "tabletop_iou": round(best_iou, 2),
        })  # fmt: skip
    extra = [a.id for a in (final.tables if final else ()) if a.id not in matches.values()]
    agree: Counter[str] = Counter()
    per_table: dict[str, Counter[str]] = {t: Counter() for t in matches}
    for (r_out, _), (a_out, _) in zip(ref, auto, strict=True):
        r_views = {v.table_id: v for v in r_out.tables}
        a_views = {v.table_id: v for v in a_out.tables}
        for h_id, a_id in matches.items():
            if a_id not in a_views:
                continue
            rv, av = r_views[h_id], a_views[a_id]
            c = per_table[h_id]
            c["frames"] += 1
            c["state"] += rv.state is av.state
            c["party"] += rv.locked == av.locked
            c["seated"] += rv.seated == av.seated
    for c in per_table.values():
        agree.update(c)

    def pct(n: int, d: int) -> float | None:
        return round(100 * n / d, 1) if d else None

    return {
        "clip": clip,
        "hand_layout": hand_id,
        "processed_frames": len(auto),
        "first_layout_after_s": (
            None  # video time of the first frame with a layout (any processing rate)
            if first is None
            else round(
                (auto[first][0].frame.timestamp - auto[0][0].frame.timestamp).total_seconds(), 1
            )
        ),
        "layout_changes": changes,
        "hand_tables": len(hand.tables),
        "auto_tables": len(final.tables) if final else 0,
        "matched": len(matches),
        "extra_auto_tables": extra,
        "hand_capacity": hand.capacity,
        "auto_capacity": final.capacity if final else 0,
        "tables": tables,
        "agreement": {
            "frames": agree["frames"],
            "state_pct": pct(agree["state"], agree["frames"]),
            "party_pct": pct(agree["party"], agree["frames"]),
            "seated_pct": pct(agree["seated"], agree["frames"]),
            "per_table": {
                t: {
                    "frames": c["frames"],
                    "state_pct": pct(c["state"], c["frames"]),
                    "party_pct": pct(c["party"], c["frames"]),
                }
                for t, c in per_table.items()
            },
        },
        "final_layout": final.model_dump(mode="json") if final else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the automatic table layout")
    parser.add_argument("--loops", type=int, default=3)
    parser.add_argument("--scale", type=float, default=0.1)
    parser.add_argument(
        "--fps", type=float, help="Processing rate (default: the object log's, 3 FPS) (4.1)"
    )
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "auto_layout_eval"
    )
    args = parser.parse_args()
    results = [evaluate(c, h, p, args.loops, args.scale, args.fps) for c, h, p in CLIPS]
    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "loops": args.loops,
        "timer_scale": args.scale,
        "fps": args.fps,
        "match_iou": MATCH_IOU,
        "clips": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Automatic table layout vs hand-drawn layouts (stock clips)",
        "",
        f"{summary['generated_at']}; clips looped x{args.loops}; timers x{args.scale:g}; "
        f"a table matches at tabletop IoU >= {MATCH_IOU}; "
        f"processing rate: {f'{args.fps:g} FPS (nearest frame stride)' if args.fps else '3 FPS'}",
        "",
        "| Clip | Hand tables | Auto tables | Matched | Extra | Capacity hand / auto | "
        "First layout | Changes | State agree | Party agree | Seated agree |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        a = r["agreement"]
        lines.append(
            f"| {r['clip']} | {r['hand_tables']} | {r['auto_tables']} | {r['matched']} | "
            f"{', '.join(r['extra_auto_tables']) or '-'} | {r['hand_capacity']} / "
            f"{r['auto_capacity']} | {r['first_layout_after_s']} s | {r['layout_changes']} | "
            f"{a['state_pct']} % | {a['party_pct']} % | {a['seated_pct']} % |"
        )
    lines += ["", "| Clip | Hand table | Auto table | Tabletop IoU | Capacity hand / auto | "
              "State agree | Party agree |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for r in results:
        for t in r["tables"]:
            pt = r["agreement"]["per_table"].get(t["hand"], {})
            lines.append(
                f"| {r['clip']} | {t['hand']} | {t['auto'] or '(none)'} | {t['tabletop_iou']} | "
                f"{t['hand_capacity']} / {t['auto_capacity'] or '-'} | "
                f"{pt.get('state_pct', '-')} % | {pt.get('party_pct', '-')} % |"
            )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
