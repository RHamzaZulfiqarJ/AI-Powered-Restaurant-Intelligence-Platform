"""Plate check on the stock clips (Module 4.2, Step E; GPU).

Runs the people model and the plate check, exactly as the service does, every
``--every`` seconds of clip time over each clip with a hand-drawn layout, and records
every plate at every check (table, seat, state, P(empty), visible). For the check by
eye it saves, per check, the tables side by side with each plate outlined in its state's
colour (green has food, orange empty, grey not decided yet; thin = not visible) and
faces anonymised with the service's privacy filter, to
``data/processed/plates_eval/<clip>/`` (git-ignored).

Writes ``reports/benchmarks/plates_clips.{md,json}``: plates per table, states, checks
and the plate check's time per check.

    python scripts/evaluate/evaluate_plates_clips.py
    python scripts/evaluate/evaluate_plates_clips.py --every 0.5 --clip mixkit_4385-1080.mp4
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.camera.types import Image
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.dedup import load_dedup_config, remove_duplicates
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.pipeline.render import draw_plates
from restaurant_ai.plates import PlateAnalyzer, PlateModels, load_plates_config
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from restaurant_ai.table_mapping.model import CameraLayout

# clip -> layout drawn for it (config/layouts/)
CLIPS = {
    "mixkit_4385-1080.mp4": "cam01",
    "mixkit_12933-720.mp4": "stock_12933",
    # Module 4.2 test clips (Mixkit Stock Video Free License): people eating, plates in view
    "mixkit_51239-720.mp4": "stock_51239",
    "mixkit_44007-720.mp4": "stock_44007",
    "mixkit_43998-720.mp4": "stock_43998",
    "mixkit_42144-720.mp4": "stock_42144",
    "mixkit_26084-720.mp4": "stock_26084",
}
TILE = 360
T0 = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)


def table_sheet(image: Image, layout: CameraLayout, margin: float) -> Image:
    """The tables of ``layout`` side by side (each crop scaled to ``TILE`` px)."""
    h, w = image.shape[:2]
    tiles = []
    for table in layout.tables:
        surface = table.tabletop if table.tabletop is not None else table.polygon
        pts = surface.to_pixels(w, h)
        (x0, y0), (x1, y1) = pts.min(axis=0), pts.max(axis=0)
        m = margin * max(x1 - x0, y1 - y0)
        crop = image[
            int(max(0, y0 - m)) : int(min(h, y1 + m)), int(max(0, x0 - m)) : int(min(w, x1 + m))
        ]
        s = TILE / max(crop.shape[:2])
        crop = cv2.resize(crop, (int(crop.shape[1] * s), int(crop.shape[0] * s)))
        tile = np.zeros((TILE + 20, TILE, 3), np.uint8)
        tile[: crop.shape[0], : crop.shape[1]] = crop
        cv2.putText(tile, table.id, (4, TILE + 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (255, 255, 255), 1)  # fmt: skip
        tiles.append(tile)
    return np.hstack(tiles)


def run_clip(
    clip: Path,
    layout: CameraLayout,
    every: float,
    people_model: YoloDetector,
    plates: PlateModels,
    out_dir: Path,
) -> dict[str, Any]:
    cfg = plates.config
    privacy = load_privacy_config().build_filter()
    dedup = load_dedup_config()
    cap = cv2.VideoCapture(str(clip))
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, round(every * fps))
    analyzer: PlateAnalyzer | None = None
    rows: list[dict[str, Any]] = []
    times: list[float] = []
    out_dir.mkdir(parents=True, exist_ok=True)
    for check, index in enumerate(range(0, total, step)):
        cap.set(cv2.CAP_PROP_POS_FRAMES, index)
        ok, image = cap.read()
        if not ok:
            break
        ts = T0 + timedelta(seconds=index / fps)
        people = remove_duplicates(people_model.predict(image).people, dedup).kept
        if analyzer is None:
            analyzer = PlateAnalyzer(layout, cfg, (image.shape[1], image.shape[0]), plates)
        started = time.perf_counter()
        analyzer.check(ts, image, people)
        times.append((time.perf_counter() - started) * 1000)
        views = analyzer.views()
        for v in views:
            rows.append({"check": check, "frame": index, "second": round(index / fps, 2)}
                        | v.as_dict())  # fmt: skip
        shown = image.copy()
        privacy.apply(shown, people)  # faces first: drawing never un-blurs
        draw_plates(shown, views)
        sheet = table_sheet(shown, layout, cfg.crop_margin)
        cv2.putText(sheet, f"check {check} frame {index} ({index / fps:.1f} s)", (4, 14),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 255), 1)  # fmt: skip
        cv2.imwrite(str(out_dir / f"check_{check:03d}.jpg"), sheet)
    cap.release()
    checks = len(times)
    per_table: dict[str, dict[str, int]] = {}
    for r in rows:
        t = per_table.setdefault(r["table"], {"has_food": 0, "empty": 0, "unknown": 0,
                                              "not_visible": 0, "plates": 0})  # fmt: skip
        t[r["state"]] += 1
        t["not_visible"] += 0 if r["visible"] else 1
    for tid in per_table:
        per_table[tid]["plates"] = len({r["plate"] for r in rows if r["table"] == tid})
    return {
        "clip": clip.name,
        "layout": layout.camera_id,
        "checks": checks,
        "every_s": every,
        "plate_readings": per_table,
        "check_ms_p50": round(statistics.median(times), 1) if times else None,
        "check_ms_p95": round(float(np.percentile(times, 95)), 1) if times else None,
        "sheets": str(out_dir),
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Plate check on the stock clips (GPU)")
    parser.add_argument("--clip", action="append", help="Clip file name (default: all)")
    parser.add_argument("--every", type=float, default=1.0, help="Seconds of clip per check")
    parser.add_argument("--clips-dir", type=Path, default=data_dir() / "raw" / "public_mixkit")
    parser.add_argument("--device", default=None, help="e.g. cpu (default: as configured)")
    parser.add_argument("--detector", default=None, help="detector weights in models/plates")
    parser.add_argument("--name", default="", help="suffix for the report and sheet folders")
    args = parser.parse_args()
    init_process(log_file_name="evaluate_plates_clips.log")
    models = load_models_config()
    people_spec, plates_cfg = models.people, load_plates_config()
    if args.device:
        people_spec = people_spec.model_copy(update={"device": args.device})
        plates_cfg = plates_cfg.model_copy(update={"device": args.device})
    if args.detector:
        plates_cfg = plates_cfg.model_copy(update={"detector_weights": args.detector})
    suffix = f"_{args.name}" if args.name else ""
    people_model = YoloDetector(people_spec)
    plates = PlateModels(plates_cfg)
    results = []
    try:
        people_model.warmup()
        plates.warmup()
        for name in args.clip or list(CLIPS):
            path = args.clips_dir / name
            if not path.is_file():
                print(f"missing clip: {path}")
                continue
            layout = load_layout(layout_path(CLIPS[name]))
            out_dir = data_dir() / "processed" / f"plates_eval{suffix}" / path.stem
            results.append(run_clip(path, layout, args.every, people_model, plates, out_dir))
            r = results[-1]
            print(f"{name}: {r['checks']} checks, {r['check_ms_p50']} ms p50 / "
                  f"{r['check_ms_p95']} ms p95 per check; sheets in {out_dir}")  # fmt: skip
    finally:
        plates.close()
        people_model.close()
    started = datetime.now(UTC).isoformat(timespec="seconds")
    out = reports_dir() / "benchmarks" / f"plates_clips{suffix}"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(
        json.dumps({"started": started, "plates": plates.name, "results": results}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    lines = [
        "# Plate check on the stock clips",
        "",
        f"{started}; models `{plates.name}`; settings `config/plates.json`.",
        "",
        "| Clip | Checks | Every | Plates | Readings: has food / empty / undecided / not visible "
        "| ms per check p50 / p95 |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        for tid, t in sorted(r["plate_readings"].items()):
            lines.append(
                f"| {r['clip']} {tid} | {r['checks']} | {r['every_s']} s | {t['plates']} | "
                f"{t['has_food']} / {t['empty']} / {t['unknown']} / {t['not_visible']} | "
                f"{r['check_ms_p50']} / {r['check_ms_p95']} |"
            )
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
