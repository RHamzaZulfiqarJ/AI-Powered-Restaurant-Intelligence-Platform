"""Module 2.5 — evaluate staff / non-customer filtering against role labels. CPU only.

Replays each labelled clip through the shared per-frame pipeline
(``occupancy.pipeline.PersonPipeline``: tracking, posture, staff filter) at the
production processing rate, with the clip's layout where one exists, and reads each
labelled person at the nearest processed frame (best box overlap, IoU >= 0.5).

Reported per role (customer / staff / other):
    eligible     share the filter leaves as possible seated customers
    at a table   the same, for people whose anchor is at a table (outline or seat)
    reasons      which exclusions applied

Acceptance metric (plan): **staff-near-table false-occupied rate** = share of staff
and other non-customers *at a table* that remain eligible. Customers excluded as
``staff`` are the price paid. ``hop_tables`` (waiter-like table hopping) is swept.

Motion is used only on clips with a stable camera (as in Module 2.4).

Usage:
    python scripts/evaluate_staff_filter.py [--labels data/ground_truth/public_mixkit_roles.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation.draw import AnnotationStyle, draw_people
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter
from restaurant_ai.camera import load_cameras_config
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.records import DetectionRecord, read_detection_log
from restaurant_ai.detection.types import BoundingBox, Detection
from restaurant_ai.evaluation.ground_truth import RoleLabel, load_role_labels
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.occupancy.counting import load_counting_config
from restaurant_ai.occupancy.pipeline import PersonPipeline, PersonState
from restaurant_ai.occupancy.staff_filter import StaffFilterConfig, load_staff_filter_config
from restaurant_ai.posture import load_posture_config
from restaurant_ai.table_mapping import CameraLayout, load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.tracking import CameraMotion, load_tracking_config

LAYOUTS = {"mixkit_4385-1080": "cam01", "mixkit_12933-720": "stock_12933"}
STABLE = {"mixkit_12933-720"}  # motion valid (Module 2.4, section 4.2)
MIN_IOU = 0.5
NON_CUSTOMER = ("staff", "other")


@dataclass
class Outcome:
    label: RoleLabel
    detection: Detection
    state: PersonState | None  # None: not seen by the pipeline at the nearest frame

    @property
    def eligible(self) -> bool:
        return bool(self.state and self.state.candidate and self.state.candidate.eligible)

    @property
    def at_table(self) -> bool:
        return bool(self.state and self.state.candidate and self.state.candidate.table_id)

    @property
    def reasons(self) -> tuple[str, ...]:
        if self.state is None:
            return ("not seen",)
        if self.state.candidate is None:
            return ("not tracked",)
        return tuple(e.value for e in self.state.candidate.exclusions)


def counted(record: DetectionRecord, min_conf: float) -> list[Detection]:
    people = [p.to_detection() for p in record.people if p.confidence >= min_conf]
    return list(remove_duplicates(people, load_dedup_config()).kept)


def replay(
    clip: str,
    log: list[DetectionRecord],
    stride: int,
    layout: CameraLayout | None,
    staff: StaffFilterConfig,
    min_conf: float,
) -> dict[int, list[PersonState]]:
    native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
    posture = load_posture_config()
    stable = clip in STABLE
    reader = FrameReader(Path(f"data/raw/public_mixkit/{clip}.mp4"))
    image = reader.read(0)
    pipeline = PersonPipeline(
        fps=native / stride,
        image_size=(int(image.shape[1]), int(image.shape[0])),
        layout=layout,
        tracking=load_tracking_config(),
        posture=posture,
        staff=staff,
        posture_thresholds=posture.default.model_copy(update={"use_motion": stable}),
    )
    camera = CameraMotion() if stable else None
    out = {}
    try:
        for record in log[::stride]:
            offset = camera.update(reader.read(record.frame_index)) if camera else None
            out[record.frame_index] = pipeline.update(
                record.timestamp, counted(record, min_conf), camera_offset=offset
            ).people
    finally:
        reader.close()
    return out


def nearest(
    states: dict[int, list[PersonState]], frame: int, box: BoundingBox
) -> PersonState | None:
    best = min(states, key=lambda f: abs(f - frame))
    scored = [(s.detection.box.iou(box), s) for s in states[best]]
    if not scored:
        return None
    iou, state = max(scored, key=lambda c: c[0])
    return state if iou >= MIN_IOU else None


def evaluate(labels_path: Path, root: Path, staff: StaffFilterConfig) -> list[Outcome]:
    labels = load_role_labels(labels_path)
    processing_fps = load_cameras_config().cameras[0].processing_fps
    min_conf = load_counting_config().min_confidence
    outcomes = []
    for clip in sorted({c.clip for c in labels.crops}):
        log = read_detection_log(root / clip / "detections.jsonl")
        native = (len(log) - 1) / (log[-1].timestamp - log[0].timestamp).total_seconds()
        stride = max(1, round(native / processing_fps))
        layout = load_layout(layout_path(LAYOUTS[clip])) if clip in LAYOUTS else None
        states = replay(clip, log, stride, layout, staff, min_conf)
        by_frame = {r.frame_index: r for r in log}
        for label in labels.for_clip(clip):
            record = by_frame.get(label.frame_index)
            exact = next(
                (d for d in counted(record, min_conf) if d.box.as_tuple() == label.box), None
            ) if record else None  # fmt: skip
            if exact is None:
                continue
            outcomes.append(Outcome(label, exact, nearest(states, label.frame_index, exact.box)))
    return outcomes


def share(items: list[Outcome], pred: str) -> tuple[int, int, float | None]:
    n = len(items)
    k = sum(1 for o in items if getattr(o, pred))
    return k, n, (round(k / n, 3) if n else None)


def summarise(outcomes: list[Outcome]) -> dict[str, object]:
    out: dict[str, object] = {}
    groups: dict[str, list[Outcome]] = defaultdict(list)
    for o in outcomes:
        groups[o.label.role].append(o)
        groups[f"{o.label.role} @ {o.label.clip}"].append(o)
    for name, items in sorted(groups.items()):
        at_table = [o for o in items if o.at_table]
        k, n, rate = share(items, "eligible")
        kt, nt, rate_t = share(at_table, "eligible")
        out[name] = {
            "labelled": n,
            "eligible": k,
            "eligible_rate": rate,
            "at_table": nt,
            "eligible_at_table": kt,
            "eligible_rate_at_table": rate_t,
            "marked_staff": sum(1 for o in items if "staff" in o.reasons),
            "reasons": dict(Counter(r for o in items for r in o.reasons).most_common()),
        }
    non = [o for o in outcomes if o.label.role in NON_CUSTOMER]
    near = [o for o in non if o.at_table]
    k, n, rate = share(near, "eligible")
    out["staff_near_table_false_occupied"] = {"eligible": k, "at_table": n, "rate": rate}
    return out


def review_sheet(outcomes: list[Outcome], path: Path) -> None:
    path.unlink(missing_ok=True)
    if not outcomes:
        return
    tiles = []
    for o in outcomes[:24]:
        reader = FrameReader(Path(f"data/raw/public_mixkit/{o.label.clip}.mp4"))
        try:
            image = reader.read(o.label.frame_index).copy()
        finally:
            reader.close()
        PrivacyFilter(BlurMethod.PIXELATE).apply(image, [o.detection])
        draw_people(image, [o.detection], AnnotationStyle(draw_confidence=False))
        b = o.detection.box
        pad = 0.15 * b.height
        region = image[
            max(0, int(b.y1 - pad)) : int(b.y2 + pad), max(0, int(b.x1 - pad)) : int(b.x2 + pad)
        ]
        crop = cv2.resize(region, (200, 280))
        text = f"{o.label.role}: {'eligible' if o.eligible else ','.join(o.reasons)[:18]}"
        cv2.putText(crop, text, (3, 272), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 255, 255), 1)
        tiles.append(crop)
    while len(tiles) % 6:
        tiles.append(np.zeros_like(tiles[0]))
    cv2.imwrite(
        str(path), np.vstack([np.hstack(tiles[k : k + 6]) for k in range(0, len(tiles), 6)])
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate staff filtering (CPU)")
    gt = data_dir() / "ground_truth" / "public_mixkit_roles.json"
    parser.add_argument("--labels", type=Path, default=gt)
    parser.add_argument("--root", type=Path, default=data_dir() / "processed" / "detections")
    parser.add_argument(
        "--out", type=Path, default=reports_dir() / "benchmarks" / "staff_filter_eval"
    )
    args = parser.parse_args()
    if not args.labels.is_file():
        sys.exit(f"No role labels at {args.labels}. Label with label_posture.py --task role.")
    base = load_staff_filter_config()
    review = data_dir() / "processed" / "staff_review"
    review.mkdir(parents=True, exist_ok=True)

    results: dict[str, object] = {}
    configured: list[Outcome] = []
    for hop in (None, 2, 3):
        cfg = base.model_copy(update={"hop_tables": hop})
        outcomes = evaluate(args.labels, args.root, cfg)
        results[f"hop_tables={hop}"] = summarise(outcomes)
        if hop == base.hop_tables:
            configured = outcomes
    wrong_staff = [o for o in configured if o.label.role in NON_CUSTOMER and o.eligible]
    lost = [o for o in configured if o.label.role == "customer" and "staff" in o.reasons]
    review_sheet(wrong_staff, review / "non_customers_eligible.jpg")
    review_sheet(lost, review / "customers_marked_staff.jpg")

    report = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "labels": str(args.labels),
        "config": base.model_dump(),
        "layouts": LAYOUTS,
        "motion_on": sorted(STABLE),
        "results": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# Staff filter evaluation (Module 2.5)",
        "",
        f"Labels: `{args.labels.name}`. Layouts: "
        + ", ".join(f"{c} -> {lid}" for c, lid in LAYOUTS.items())
        + " (other clips: no zones or tables). Pipeline replayed at the production rate.",
        "",
        "| hop_tables | Group | Labelled | Eligible | At a table | Eligible at a table "
        "| Marked staff | Reasons |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for setting, summary in results.items():
        assert isinstance(summary, dict)
        for name, r in summary.items():
            if name == "staff_near_table_false_occupied":
                continue
            reasons = ", ".join(f"{k} {v}" for k, v in r["reasons"].items())
            lines.append(
                f"| {setting} | {name} | {r['labelled']} | {r['eligible']} ({r['eligible_rate']}) "
                f"| {r['at_table']} | {r['eligible_at_table']} ({r['eligible_rate_at_table']}) "
                f"| {r['marked_staff']} | {reasons} |"
            )
        f = summary["staff_near_table_false_occupied"]
        lines.append(
            f"| {setting} | **staff/other at a table left eligible** | {f['at_table']} "
            f"| {f['eligible']} ({f['rate']}) | | | | |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
