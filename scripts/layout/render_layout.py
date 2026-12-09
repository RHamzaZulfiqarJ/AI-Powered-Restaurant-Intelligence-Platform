"""Module 2.1 — visual verification image of a camera layout.

Draws the layout on a reference frame and, if a detection log is given, marks where
people were over the whole recording (box anchor: bottom of the upper 60 % of the box,
the plan's fallback anchor when hips are hidden). Seat zones should contain the
clusters of seated people, walkways the walking paths. CPU only.

Faces in the reference frame are anonymised with the configured privacy filter
(pose-free head regions from the logged boxes + YuNet), as for any exported image.

Usage:
    python scripts/layout/render_layout.py --layout config/layouts/cam01.json \\
        --video data/raw/public_mixkit/mixkit_4385-1080.mp4 --frame 168 \\
        --detections data/processed/detections/mixkit_4385-1080/detections.jsonl
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2

from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.annotation.layout_overlay import draw_layout
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.records import read_detection_log
from restaurant_ai.detection.types import BoundingBox, CocoClass, Detection
from restaurant_ai.evaluation.labelling import FrameReader
from restaurant_ai.table_mapping import load_layout

ANCHOR_COLOR = (0, 255, 0)


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a layout verification image")
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--frame", type=int, default=0)
    parser.add_argument("--detections", type=Path, help="detections.jsonl of the same video")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    layout = load_layout(args.layout)
    reader = FrameReader(args.video)
    try:
        image = reader.read(args.frame).copy()
    finally:
        reader.close()
    h, w = image.shape[:2]
    if abs(w / h - layout.reference.width / layout.reference.height) > 0.01:
        parser.error(f"video aspect {w}x{h} differs from the layout reference")

    log = read_detection_log(args.detections) if args.detections else []
    people = [
        Detection(int(CocoClass.PERSON), "person", p.confidence, BoundingBox(*p.box))
        for r in log
        if r.frame_index == args.frame
        for p in r.people
    ]
    load_privacy_config().build_filter().apply(image, people)
    draw_layout(image, layout)
    for record in log:
        for p in record.people:
            x1, y1, x2, y2 = p.box
            anchor = (int((x1 + x2) / 2), int(y1 + 0.6 * (y2 - y1)))
            cv2.circle(image, anchor, max(2, w // 900), ANCHOR_COLOR, -1)

    out = args.out or data_dir() / "processed" / "layouts" / f"{layout.camera_id}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), image)
    print(f"{out} | capacity {layout.capacity} | hash {layout.content_hash()[:12]}")
    for warning in layout.warnings():
        print(f"WARNING: {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
