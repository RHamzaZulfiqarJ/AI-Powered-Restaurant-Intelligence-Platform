"""Module 3.5 — compare table detection: COCO "dining table" vs the open-vocabulary
detector (YOLOE prompted with table words). GPU; run by the user.

For each source, frames are sampled and both detectors run on every frame. The
automatic layout's table discovery (furniture only) is then run three ways: COCO
alone, open-vocabulary alone, both. Where a hand-drawn layout exists (the stock
clips) the found tables are scored against it (tabletop IoU >= 0.5). Speed and GPU
memory of each detector are reported.

    python scripts/evaluate/compare_table_detectors.py                       # the stock clips
    python scripts/evaluate/compare_table_detectors.py --video data/raw/office.mp4
    python scripts/evaluate/compare_table_detectors.py --camera ipcam --save-overlay

``--camera`` reads a configured camera directly (stop main.py first if it uses the
same webcam). ``--save-overlay`` writes one picture per source with the tables each
detector found, faces blurred, to ``data/processed/table_detectors/`` (git-ignored).
Writes ``reports/benchmarks/table_detector_compare.{md,json}``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.camera.reader import CameraReader
from restaurant_ai.camera.sources import build_source
from restaurant_ai.camera.types import Image
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.open_vocab import OpenVocabDetector
from restaurant_ai.detection.types import Detection
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.layout_discovery import LayoutDiscovery, load_auto_layout_config
from restaurant_ai.layout_discovery.discovery import iou
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.geometry import Polygon
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout

STOCK = [
    ("stock 4385 (restaurant, raised)", "data/raw/public_mixkit/mixkit_4385-1080.mp4", "cam01"),
    ("stock 12933 (close-up)", "data/raw/public_mixkit/mixkit_12933-720.mp4", "stock_12933"),
]
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
MATCH_IOU = 0.5


def video_frames(path: Path, count: int) -> list[Image]:
    capture = cv2.VideoCapture(str(path))
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    frames = []
    for i in np.linspace(0, max(total - 1, 0), count).astype(int):
        capture.set(cv2.CAP_PROP_POS_FRAMES, int(i))
        ok, image = capture.read()
        if ok:
            frames.append(np.ascontiguousarray(image, dtype=np.uint8))
    capture.release()
    return frames


def camera_frames(camera_id: str, count: int, interval_s: float = 1.0) -> list[Image]:
    camera = load_cameras_config().get(camera_id)
    reader = CameraReader(camera, build_source(camera))
    reader.start()
    frames: list[Image] = []
    try:
        last, deadline = -1, time.monotonic() + count * interval_s + 30
        while len(frames) < count and time.monotonic() < deadline:
            frame = reader.latest(after_sequence=last, timeout=2.0)
            if frame is not None:
                last = frame.sequence
                frames.append(frame.image.copy())
                time.sleep(interval_s)
    finally:
        reader.stop()
    return frames


def bbox(p: Polygon) -> tuple[float, float, float, float]:
    xs, ys = [q[0] for q in p.points], [q[1] for q in p.points]
    return (min(xs), min(ys), max(xs), max(ys))


def discover(
    camera_id: str, size: tuple[int, int], per_frame: list[tuple[Detection, ...]]
) -> CameraLayout | None:
    config = load_auto_layout_config().model_copy(update={"history": max(len(per_frame), 2)})
    d = LayoutDiscovery(camera_id, config, size)
    for i, dets in enumerate(per_frame):
        d.observe_objects(T0 + timedelta(seconds=2 * i), dets)
    return d.build(T0 + timedelta(seconds=2 * len(per_frame)), set())


def score(layout: CameraLayout | None, hand: CameraLayout | None) -> dict[str, Any]:
    found = [t for t in layout.tables if t.tabletop is not None] if layout else []
    out: dict[str, Any] = {"tables": len(found)}
    if hand is None:
        out["boxes"] = [[round(v, 3) for v in bbox(t.tabletop)] for t in found if t.tabletop]
        return out
    matched, ious = 0, []
    for h in hand.tables:
        ref = bbox(h.tabletop or h.polygon)
        best = max((iou(bbox(t.tabletop), ref) for t in found if t.tabletop), default=0.0)
        ious.append(round(best, 2))
        matched += best >= MATCH_IOU
    extra = sum(
        all(iou(bbox(t.tabletop), bbox(h.tabletop or h.polygon)) < MATCH_IOU for h in hand.tables)
        for t in found
        if t.tabletop
    )
    out |= {"hand_tables": len(hand.tables), "matched": matched, "extra": extra, "iou": ious}
    return out


def gpu_mb() -> float | None:
    import torch

    return (
        round(torch.cuda.max_memory_allocated() / 2**20, 1) if torch.cuda.is_available() else None
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="COCO vs open-vocabulary table detection")
    parser.add_argument("--video", type=Path, action="append", help="Extra video (repeatable)")
    parser.add_argument("--camera", action="append", help="Configured camera id (repeatable)")
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--no-stock", action="store_true", help="Skip the stock clips")
    parser.add_argument("--save-overlay", action="store_true")
    args = parser.parse_args()
    init_process(log_file_name="compare_table_detectors.log")
    import torch

    auto = load_auto_layout_config()
    coco_spec = load_models_config().objects
    assert coco_spec is not None
    sources: list[tuple[str, str, list[Image], CameraLayout | None]] = []
    if not args.no_stock:
        for label, video, hand_id in STOCK:
            sources.append((label, hand_id, video_frames(Path(video), args.frames),
                            load_layout(layout_path(hand_id))))  # fmt: skip
    for video in args.video or []:
        sources.append((str(video), video.stem, video_frames(video, args.frames), None))
    for camera_id in args.camera or []:
        sources.append((f"camera {camera_id}", camera_id, camera_frames(camera_id, args.frames),
                        None))  # fmt: skip

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    coco = YoloDetector(coco_spec)
    coco.warmup()
    coco_mb = gpu_mb()
    ov = OpenVocabDetector(auto.table_detector)
    ov.warmup()
    both_mb = gpu_mb()
    privacy = load_privacy_config().build_filter() if args.save_overlay else None
    pose = YoloDetector(load_models_config().people) if args.save_overlay else None

    results: list[dict[str, Any]] = []
    for label, cid, frames, hand in sources:
        if not frames:
            results.append({"source": label, "error": "no frames"})
            continue
        h, w = frames[0].shape[:2]
        per: dict[str, list[tuple[Detection, ...]]] = {"coco": [], "open_vocab": []}
        ms: dict[str, list[float]] = {"coco": [], "open_vocab": []}
        for image in frames:
            for key, det in (("coco", coco), ("open_vocab", ov)):
                t0 = time.perf_counter()
                found = det.predict(image).detections
                ms[key].append((time.perf_counter() - t0) * 1000)
                per[key].append(found)
        layouts = {
            "coco": discover(cid, (w, h), per["coco"]),
            "open_vocab": discover(cid, (w, h), per["open_vocab"]),
            "both": discover(cid, (w, h), [a + b for a, b in zip(per["coco"], per["open_vocab"],
                                                                 strict=True)]),
        }  # fmt: skip
        row: dict[str, Any] = {
            "source": label,
            "frames": len(frames),
            "size": [w, h],
            "ms_p50": {k: round(statistics.median(v), 1) for k, v in ms.items()},
            "raw_tables_per_frame": {
                "coco": round(
                    statistics.fmean(
                        sum(d.class_name == "dining table" for d in f) for f in per["coco"]
                    ),
                    2,
                ),
                "open_vocab": round(statistics.fmean(len(f) for f in per["open_vocab"]), 2),
            },
            "result": {k: score(v, hand) for k, v in layouts.items()},
        }
        results.append(row)
        if args.save_overlay and pose is not None and privacy is not None:
            image = frames[len(frames) // 2].copy()
            privacy.apply(image, pose.predict(image).detections)
            for key, colour in (("coco", (0, 200, 255)), ("open_vocab", (255, 120, 0))):
                layout = layouts[key]
                for t in layout.tables if layout else ():
                    if t.tabletop is not None:
                        cv2.polylines(image, [t.tabletop.to_pixels(w, h)], True, colour, 3)
                        x, y = t.tabletop.to_pixels(w, h)[0]
                        cv2.putText(image, f"{key}:{t.id}", (int(x), int(y) - 6),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, colour, 2)  # fmt: skip
            out_dir = data_dir() / "processed" / "table_detectors"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"{cid}.jpg"
            cv2.imwrite(str(path), image)
            row["overlay"] = str(path.relative_to(data_dir().parent))
    for d in (coco, ov, pose):
        if d is not None:
            d.close()

    summary: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "coco": coco_spec.name,
        "open_vocab": auto.table_detector.name,
        "prompts": list(auto.table_detector.prompts),
        "open_vocab_conf": auto.table_detector.conf,
        "gpu_peak_mb": {"coco_only": coco_mb, "coco_and_open_vocab": both_mb},
        "match_iou": MATCH_IOU,
        "sources": results,
    }
    out = reports_dir() / "benchmarks" / "table_detector_compare"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Table detection: COCO 'dining table' vs open-vocabulary",
        "",
        f"{summary['generated_at']}; {summary['coco']} vs {summary['open_vocab']} "
        f"(prompts: {', '.join(summary['prompts'])}; conf {summary['open_vocab_conf']}); "
        f"GPU peak MB {summary['gpu_peak_mb']}",
        "",
        "| Source | Detector | Tables found | Matched / hand | Extra | Best IoU per hand table | "
        "Raw per frame | ms p50 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if "error" in r:
            lines.append(f"| {r['source']} | - | {r['error']} | | | | | |")
            continue
        for key, s in r["result"].items():
            raw = r["raw_tables_per_frame"].get(key, "-")
            speed = r["ms_p50"].get(key, "-")
            vs_hand = f"{s['matched']} / {s['hand_tables']}" if "hand_tables" in s else "-"
            lines.append(
                f"| {r['source']} | {key} | {s['tables']} | {vs_hand} | {s.get('extra', '-')} | "
                f"{s.get('iou', s.get('boxes', '-'))} | {raw} | {speed} |"
            )
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
