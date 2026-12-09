"""Module 1.2 — speed/resource benchmark across YOLO26 model variants.

Usage:
    python scripts/evaluate/benchmark_models.py --clips data/raw/public_mixkit/a.mp4 b.mp4 \
        --frames-per-clip 25 --out reports/benchmarks/model_speed

Writes ``<out>.json`` (full data) and ``<out>.md`` (summary table).
"""

from __future__ import annotations

import argparse
import itertools
import json
import logging
import platform
from datetime import UTC, datetime
from pathlib import Path

import torch
import ultralytics

from restaurant_ai.core.logging_setup import setup_logging
from restaurant_ai.core.performance import apply_cpu_affinity
from restaurant_ai.core.settings import RuntimeSettings
from restaurant_ai.detection.config import ModelSpec, ModelTask
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.evaluation.benchmark import benchmark_detector, release_gpu_memory
from restaurant_ai.evaluation.frames import sample_frames

logger = logging.getLogger("benchmark_models")

DETECT_SIZES = ("n", "s", "m", "l", "x")
POSE_SIZES = ("n", "s", "m")
MODES = (
    {"nms_free": False, "half": False},
    {"nms_free": True, "half": False},
    {"nms_free": True, "half": True},
    {"nms_free": False, "half": True},
)


def build_specs(imgsizes: list[int]) -> list[ModelSpec]:
    specs: list[ModelSpec] = []
    for task, sizes, suffix in (
        (ModelTask.DETECT, DETECT_SIZES, ""),
        (ModelTask.POSE, POSE_SIZES, "-pose"),
    ):
        for size, imgsz, mode in itertools.product(sizes, imgsizes, MODES):
            specs.append(
                ModelSpec(weights=f"yolo26{size}{suffix}.pt", task=task, imgsz=imgsz, **mode)
            )
    return specs


def to_markdown(rows: list[dict[str, object]]) -> str:
    header = (
        "| Model | Frame | Mean ms | p50 ms | p95 ms | FPS | Pre ms | Inf ms | Post ms "
        "| Peak GPU MB | CPU % |\n|---|---|---|---|---|---|---|---|---|---|---|\n"
    )
    lines = []
    for r in rows:
        e2e = r["end_to_end"]
        assert isinstance(e2e, dict)
        lines.append(
            f"| {r['model']} | {r['frame_size']} | {e2e['mean_ms']} | {e2e['p50_ms']} | "
            f"{e2e['p95_ms']} | {r['fps']} | {r['preprocess_mean_ms']} | "
            f"{r['inference_mean_ms']} | {r['postprocess_mean_ms']} | "
            f"{r['peak_gpu_memory_mb']} | {r['cpu_percent']} |"
        )
    return header + "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clips", nargs="+", type=Path, required=True)
    parser.add_argument("--frames-per-clip", type=int, default=25)
    parser.add_argument("--imgsz", nargs="+", type=int, default=[640, 960])
    parser.add_argument("--out", type=Path, default=Path("reports/benchmarks/model_speed"))
    parser.add_argument("--include", nargs="*", help="Only model names containing these substrings")
    parser.add_argument(
        "--cpu-affinity",
        default=None,
        help="CPU list to pin to, e.g. '0-15'. Defaults to RAI_CPU_AFFINITY. 'none' = OS default.",
    )
    args = parser.parse_args()

    settings = RuntimeSettings(log_to_file=False)
    setup_logging(settings)
    affinity = settings.cpu_affinity if args.cpu_affinity is None else args.cpu_affinity
    applied = apply_cpu_affinity(None if affinity in (None, "", "none") else affinity)
    frames = [f.image for clip in args.clips for f in sample_frames(clip, args.frames_per_clip)]
    logger.info("Benchmarking on %d frames", len(frames))

    rows: list[dict[str, object]] = []
    specs = build_specs(args.imgsz)
    if args.include:
        specs = [s for s in specs if any(token in s.name for token in args.include)]
    for spec in specs:
        detector = YoloDetector(spec)
        result = benchmark_detector(detector, frames)
        rows.append(result.as_dict())
        logger.info(
            "%s: %.1f ms (p95 %.1f)", spec.name, result.end_to_end.mean_ms, result.end_to_end.p95_ms
        )
        del detector
        release_gpu_memory()

    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "device": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "cpu",
        "torch": torch.__version__,
        "cpu_affinity": affinity if applied else "OS default",
        "ultralytics": ultralytics.__version__,
        "platform": platform.platform(),
        "frames": len(frames),
        "clips": [c.name for c in args.clips],
        "method": (
            "end-to-end wall clock per predict() incl. pre/post-processing, "
            "CUDA synchronised, after 5 warm-up frames; batch size 1"
        ),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps({"meta": meta, "results": rows}, indent=2) + "\n", encoding="utf-8"
    )
    args.out.with_suffix(".md").write_text(
        f"# Model speed benchmark\n\n```json\n{json.dumps(meta, indent=2)}\n```\n\n"
        + to_markdown(rows),
        encoding="utf-8",
    )
    logger.info("Wrote %s(.json|.md)", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
