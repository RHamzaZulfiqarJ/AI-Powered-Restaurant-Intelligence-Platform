"""Module 1.3 — soak test: replay a camera in real time with live inference and check that
processing lag and memory do not grow.

Usage:
    python scripts/measure/soak_camera.py --camera cam01 --minutes 30 --processing-fps 5 \
        --out reports/benchmarks/soak_camera

Lag = time from frame capture (reader thread) until inference on that frame finished.
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import psutil
import torch

from restaurant_ai.camera import CameraReader, FrameThrottle, build_source, load_cameras_config
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.yolo import YoloDetector

logger = logging.getLogger("soak_camera")


def pct(values: list[float], q: float) -> float:
    return round(float(np.percentile(values, q)), 1) if values else float("nan")


def summarise(window: list[dict[str, float]]) -> dict[str, float]:
    lags = [s["lag_ms"] for s in window]
    pick = [s["pickup_ms"] for s in window]
    return {
        "frames": len(window),
        "lag_mean_ms": round(statistics.fmean(lags), 1) if lags else float("nan"),
        "lag_p95_ms": pct(lags, 95),
        "lag_max_ms": round(max(lags), 1) if lags else float("nan"),
        "pickup_p95_ms": pct(pick, 95),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--camera", default="cam01")
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--processing-fps", type=float, default=None)
    parser.add_argument("--out", type=Path, default=Path("reports/benchmarks/soak_camera"))
    args = parser.parse_args()

    init_process(log_file_name="soak_camera.log")
    camera = load_cameras_config().get(args.camera)
    fps = args.processing_fps or camera.processing_fps
    detector = YoloDetector(load_models_config().people)
    detector.warmup()
    process = psutil.Process()

    samples: list[dict[str, float]] = []
    minutes: list[dict[str, object]] = []
    throttle = FrameThrottle(fps)
    started = time.perf_counter()
    next_report = started + 60
    rss_start = process.memory_info().rss / 1024**2

    with CameraReader(camera, build_source(camera)) as reader:
        for frame in reader.frames(poll_timeout=5):
            now = time.perf_counter()
            if now - started >= args.minutes * 60:
                break
            if not throttle.accept(frame.timestamp):
                continue
            pickup_ms = frame.age_ms(now)
            result = detector.predict(frame.image)
            done = time.perf_counter()
            samples.append(
                {
                    "t": done - started,
                    "lag_ms": frame.age_ms(done),
                    "pickup_ms": pickup_ms,
                    "people": len(result.people),
                }
            )
            if done >= next_report:
                next_report += 60
                health = reader.health()
                minute = int((done - started) // 60)
                window = [s for s in samples if minute - 1 <= s["t"] / 60 < minute]
                entry: dict[str, object] = {
                    "minute": minute,
                    **summarise(window),
                    "rss_mb": round(process.memory_info().rss / 1024**2, 1),
                    "gpu_alloc_mb": round(torch.cuda.memory_allocated() / 1024**2, 1)
                    if torch.cuda.is_available()
                    else None,
                    "camera_status": health.status.value,
                    "captured": health.frames_captured,
                    "dropped": health.frames_dropped,
                    "camera_fps": health.measured_fps,
                }
                minutes.append(entry)
                logger.info("minute %s: %s", minute, entry)
        final_health = reader.health()

    duration_min = (time.perf_counter() - started) / 60
    first = [s for s in samples if s["t"] < 300]
    last = [s for s in samples if s["t"] >= (duration_min - 5) * 60]
    rss_end = process.memory_info().rss / 1024**2
    # Baseline after the first minute: decoder/CUDA buffers are allocated during start-up,
    # so growth is judged from steady state, not from process start.
    rss_baseline = float(minutes[0]["rss_mb"]) if minutes else rss_start  # type: ignore[arg-type]
    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "camera": args.camera,
        "source": camera.source.model_dump(mode="json"),
        "processing_fps": fps,
        "model": detector.name,
        "duration_min": round(duration_min, 2),
        "frames_processed": len(samples),
        "effective_processing_fps": round(len(samples) / (duration_min * 60), 3),
        "overall": summarise(samples),
        "first_5_min": summarise(first),
        "last_5_min": summarise(last),
        "rss_start_mb": round(rss_start, 1),
        "rss_baseline_minute1_mb": round(rss_baseline, 1),
        "rss_end_mb": round(rss_end, 1),
        "camera_health_end": {
            k: (v.value if hasattr(v, "value") else v) for k, v in asdict(final_health).items()
        },
        "per_minute": minutes,
    }
    lag_growth = summary["last_5_min"]["lag_p95_ms"] - summary["first_5_min"]["lag_p95_ms"]
    summary["verdict"] = {
        "lag_p95_growth_ms": round(lag_growth, 1),
        "rss_growth_since_minute1_mb": round(rss_end - rss_baseline, 1),
        "no_lag_growth": lag_growth <= 20,
        "no_memory_growth": (rss_end - rss_baseline) <= 100,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    lines = [
        "# Camera soak test\n",
        f"- Duration: {summary['duration_min']} min, processing {fps} FPS with `{detector.name}`",
        f"- Frames processed: {summary['frames_processed']} "
        f"({summary['effective_processing_fps']} FPS effective)",
        f"- Lag (capture → inference done) overall: {summary['overall']}",
        f"- First 5 min: {summary['first_5_min']}",
        f"- Last 5 min: {summary['last_5_min']}",
        f"- RSS: start {summary['rss_start_mb']} → minute 1 {summary['rss_baseline_minute1_mb']} "
        f"→ end {summary['rss_end_mb']} MB",
        f"- Verdict: {summary['verdict']}",
        "",
        "| Minute | Frames | Lag mean ms | Lag p95 ms | Lag max ms | RSS MB | GPU MB | Camera FPS "
        "| Dropped (cum.) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {m['minute']} | {m['frames']} | {m['lag_mean_ms']} | {m['lag_p95_ms']} | "
        f"{m['lag_max_ms']} | {m['rss_mb']} | {m['gpu_alloc_mb']} | {m['camera_fps']} | "
        f"{m['dropped']} |"
        for m in minutes
    ]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info("Soak verdict: %s", summary["verdict"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
