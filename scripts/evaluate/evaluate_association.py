"""Module 2.6 — evaluate seat association: per-table seated counts. CPU only.

Replays each labelled clip that has a layout through the shared per-frame pipeline
(``PersonPipeline``: tracking, posture, staff filter, seat association) at the
production processing rate, and compares each table's seated count with the human
table labels (``label_clip.py tables``) at the nearest processed frame.

Reported per configuration: per-table count MAE, exact share, occupied/empty
agreement, bias (predicted - true); over all labels and **after warm-up**. Every clip
starts with people already seated, but nobody can be "seated" before the seated dwell
(counted from arriving at the place, settling included), so the first seconds of every
clip are a start-up effect that a running camera does not have.

Ground truth, in this order:

* ``--labels`` table-state CSV (``label_clip.py tables``), if given and present;
* otherwise **derived from the existing human labels** (no new labelling): at every
  frame with posture and role labels (Modules 2.4, 2.5; every counted person labelled),
  a table's true seated count is the number of people labelled *sitting* and *customer*
  whose box anchor (hip midpoint if the box anchor is at no table) lies inside the
  table's outline or one of its seats. People the detector missed are not in it, so
  this measures association given the detections, not detection recall.

Sweeps (one setting at a time, others as configured): anchor policy, seated dwell,
seat tolerance.

Usage:
    python scripts/evaluate/evaluate_association.py [--labels <table states CSV>]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from restaurant_ai.camera import load_cameras_config
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.detection.types import Detection
from restaurant_ai.evaluation.ground_truth import (
    TableStateLabel,
    load_posture_labels,
    load_role_labels,
    load_table_state_labels,
)
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.occupancy.anchor import anchor_point, box_anchor
from restaurant_ai.occupancy.association import (
    AnchorPolicy,
    AssociationConfig,
    load_association_config,
)
from restaurant_ai.occupancy.counting import load_counting_config
from restaurant_ai.occupancy.pipeline import FrameResult, PersonPipeline
from restaurant_ai.occupancy.staff_filter import load_staff_filter_config
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.posture import load_posture_config
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.tracking import CameraMotion, load_tracking_config

LAYOUTS = {"mixkit_4385-1080": "cam01", "mixkit_12933-720": "stock_12933"}
STABLE = {"mixkit_12933-720"}  # motion valid and drift compensated (Modules 2.4, 2.5)


@dataclass(frozen=True, slots=True)
class Scored:
    label: TableStateLabel
    predicted: int
    warm: bool  # label time is after the warm-up


def counted(record: DetectionRecord, min_conf: float) -> list[Detection]:
    people = [p.to_detection() for p in record.people if p.confidence >= min_conf]
    return list(remove_duplicates(people, load_dedup_config()).kept)


def replay(
    clip: str, config: AssociationConfig, root: Path, fps: float | None = None
) -> list[tuple[float, FrameResult]]:
    """(seconds from clip start, frame result) per processed frame; ``fps``: processing
    rate (default: ``config/cameras.json``)."""
    log = read_detection_log(root / clip / "detections.jsonl")
    native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
    rate = fps or load_cameras_config().cameras[0].processing_fps
    stride = max(1, round(native / rate))
    posture = load_posture_config()
    stable = clip in STABLE
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
    image = reader.read(0)
    pipeline = PersonPipeline(
        fps=native / stride,
        image_size=(int(image.shape[1]), int(image.shape[0])),
        layout=load_layout(layout_path(LAYOUTS[clip])),
        tracking=load_tracking_config(),
        posture=posture,
        staff=load_staff_filter_config(),
        association=config,
        posture_thresholds=posture.default.model_copy(update={"use_motion": stable}),
    )
    camera = CameraMotion() if stable else None
    min_conf = load_counting_config().min_confidence
    out = []
    try:
        for record in log[::stride]:
            offset = camera.update(reader.read(record.frame_index)) if camera else None
            result = pipeline.update(
                record.timestamp, counted(record, min_conf), camera_offset=offset
            )
            out.append(((record.timestamp - log[0].timestamp).total_seconds(), result))
    finally:
        reader.close()
    return out


def derive_truth(root: Path) -> tuple[list[TableStateLabel], dict[str, int]]:
    """Per-table seated counts from the posture and role labels (see module doc)."""
    gt = data_dir() / "ground_truth"
    posture = load_posture_labels(gt / "public_mixkit_posture.json")
    roles = {c.key: c.role for c in load_role_labels(gt / "public_mixkit_roles.json").crops}
    truth: list[TableStateLabel] = []
    unplaced = {"seated_customers": 0, "not_at_a_table": 0}
    for clip, layout_id in LAYOUTS.items():
        crops = posture.for_clip(clip)
        if not crops:
            continue
        layout = load_layout(layout_path(layout_id))
        log = read_detection_log(root / clip / "detections.jsonl")
        native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
        reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
        h, w = reader.read(0).shape[:2]
        reader.close()
        by_frame = {r.frame_index: r for r in log}
        for frame in sorted({c.frame_index for c in crops}):
            seated = dict.fromkeys((t.id for t in layout.tables), 0)
            dets = {p.box: p.to_detection() for p in by_frame[frame].people}
            for c in (c for c in crops if c.frame_index == frame):
                if c.posture != "sitting" or roles.get(c.key, "customer") != "customer":
                    continue
                unplaced["seated_customers"] += 1
                det = dets[c.box]
                table = None
                for anchor in (box_anchor(det), anchor_point(det)):
                    x, y = anchor.normalised(w, h)
                    table = next(
                        (
                            t.id
                            for t in layout.tables
                            if t.polygon.contains(x, y)
                            or any(s.polygon.contains(x, y) for s in t.seats)
                        ),
                        None,
                    )
                    if table:
                        break
                if table is None:
                    unplaced["not_at_a_table"] += 1
                else:
                    seated[table] += 1
            for tid, n in seated.items():
                state = TableState.OCCUPIED if n else TableState.EMPTY
                truth.append(
                    TableStateLabel(clip, frame / native, tid, state, n, "derived:posture+roles")
                )
    return truth, unplaced


def score(
    labels: list[TableStateLabel], config: AssociationConfig, root: Path, fps: float | None = None
) -> list[Scored]:
    # dwell counts from arriving at the place (settling included): nobody present at the
    # start can be seated before max(settling, dwell)
    warm_up = max(load_tracking_config().stationary_window_seconds, config.seated_dwell_seconds)
    scored = []
    for clip in sorted({lab.clip for lab in labels} & set(LAYOUTS)):
        frames = replay(clip, config, root, fps)
        for lab in labels:
            if lab.clip != clip or lab.state is TableState.UNKNOWN:
                continue
            _, result = min(frames, key=lambda f: abs(f[0] - lab.time_s))
            assert result.association is not None
            table = result.association.tables.get(lab.table_id)
            if table is None:
                raise SystemExit(f"{clip}: table {lab.table_id} is not in the layout")
            scored.append(Scored(lab, table.seated, lab.time_s >= warm_up))
    return scored


def metrics(items: list[Scored]) -> dict[str, float | int | None]:
    if not items:
        return {"labels": 0, "mae": None, "exact": None, "occupied_agreement": None, "bias": None}
    errors = [s.predicted - s.label.seated_count for s in items]
    return {
        "labels": len(items),
        "mae": round(statistics.fmean(abs(e) for e in errors), 3),
        "exact": round(sum(e == 0 for e in errors) / len(errors), 3),
        "occupied_agreement": round(
            sum((s.predicted > 0) == (s.label.seated_count > 0) for s in items) / len(items), 3
        ),
        "bias": round(statistics.fmean(errors), 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate seat association (CPU)")
    gt = data_dir() / "ground_truth" / "public_mixkit_table_states.csv"
    parser.add_argument("--labels", type=Path, default=gt, help="Table-state CSV (optional)")
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "association_eval"
    )
    parser.add_argument("--fps", type=float, help="Processing rate (default: cameras.json)")
    args = parser.parse_args()
    rate = f"{args.fps:g}" if args.fps else "the production rate"
    unplaced: dict[str, int] = {}
    if args.labels.is_file():
        labels, truth_source = load_table_state_labels(args.labels), args.labels.name
    else:
        labels, unplaced = derive_truth(args.root)
        truth_source = "derived from the posture and role labels (no table labels)"
    base = load_association_config()

    variants: list[tuple[str, AssociationConfig]] = [("configured", base)]
    for anchor in AnchorPolicy:
        if anchor is not base.anchor:
            variants.append((f"anchor={anchor.value}", base.model_copy(update={"anchor": anchor})))
    for dwell in (0.0, 1.0, 2.0, 5.0):
        if dwell != base.seated_dwell_seconds:
            variants.append(
                (f"dwell={dwell:g}s", base.model_copy(update={"seated_dwell_seconds": dwell}))
            )
    for tol in (0.1, 0.5):
        if tol != base.seat_tolerance:
            variants.append((f"tolerance={tol:g}", base.model_copy(update={"seat_tolerance": tol})))

    results: dict[str, dict[str, dict[str, float | int | None]]] = {}
    per_table: dict[str, object] = {}
    for name, cfg in variants:
        scored = score(labels, cfg, args.root, args.fps)
        groups = {"all": scored, "after warm-up": [s for s in scored if s.warm]}
        for clip in sorted({s.label.clip for s in scored}):
            groups[f"{clip} after warm-up"] = [s for s in scored if s.warm and s.label.clip == clip]
        results[name] = {g: metrics(items) for g, items in groups.items()}
        if name == "configured":
            per_table = {
                f"{s.label.clip} t={s.label.time_s:g}s {s.label.table_id}": {
                    "true": s.label.seated_count,
                    "predicted": s.predicted,
                    "warm": s.warm,
                }
                for s in scored
            }

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "truth": truth_source,
        "derived_truth_unplaced": unplaced,
        "config": base.model_dump(),
        "results": results,
        "configured_per_label": per_table,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Seat association evaluation (Module 2.6)",
        "",
        f"Ground truth: {truth_source}"
        + (
            f" ({unplaced['seated_customers']} seated customers, {unplaced['not_at_a_table']} "
            "of them at no table)"
            if unplaced
            else ""
        )
        + ". State `unknown` skipped. Per-table "
        f"seated count at the nearest frame processed at {rate} FPS. Warm-up: "
        "the seated dwell (or settling, if longer) from the start of each clip.",
        "",
        "| Configuration | Group | Labels | MAE | Exact | Occupied agreement | Bias |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, by_group in results.items():
        for group, m in by_group.items():
            lines.append(
                f"| {name} | {group} | {m['labels']} | {m['mae']} | {m['exact']} "
                f"| {m['occupied_agreement']} | {m['bias']} |"
            )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
