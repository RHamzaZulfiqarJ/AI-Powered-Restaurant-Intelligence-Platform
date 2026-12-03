"""Latency and resource benchmarking for detectors.

Measures *end-to-end* wall-clock time per frame (pre-processing + inference +
post-processing, GPU synchronised) as well as the per-stage split reported by
the backend, peak GPU memory and process CPU usage.
"""

from __future__ import annotations

import gc
import logging
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass

import numpy as np
import numpy.typing as npt
import psutil

from restaurant_ai.detection.yolo import Frame, YoloDetector

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LatencyStats:
    mean_ms: float
    p50_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    samples: int

    @classmethod
    def from_samples(cls, samples_ms: Sequence[float]) -> LatencyStats:
        if not samples_ms:
            raise ValueError("no samples")
        arr: npt.NDArray[np.float64] = np.asarray(samples_ms, dtype=np.float64)
        return cls(
            mean_ms=round(float(arr.mean()), 2),
            p50_ms=round(float(np.percentile(arr, 50)), 2),
            p95_ms=round(float(np.percentile(arr, 95)), 2),
            min_ms=round(float(arr.min()), 2),
            max_ms=round(float(arr.max()), 2),
            samples=len(arr),
        )

    @property
    def fps(self) -> float:
        return round(1000.0 / self.mean_ms, 1) if self.mean_ms > 0 else 0.0


@dataclass(frozen=True, slots=True)
class BenchmarkResult:
    model: str
    device: str
    frame_size: str
    end_to_end: LatencyStats
    preprocess_mean_ms: float
    inference_mean_ms: float
    postprocess_mean_ms: float
    peak_gpu_memory_mb: float | None
    process_rss_mb: float
    cpu_percent: float

    def as_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["fps"] = self.end_to_end.fps
        return data


def _cuda_sync() -> None:
    import torch

    if torch.cuda.is_available():
        torch.cuda.synchronize()


def benchmark_detector(
    detector: YoloDetector,
    frames: Sequence[Frame],
    *,
    warmup_runs: int = 5,
    repeats: int = 1,
) -> BenchmarkResult:
    """Benchmark ``detector`` over ``frames`` (each processed ``repeats`` times)."""
    import torch

    if not frames:
        raise ValueError("frames must not be empty")
    on_gpu = detector.device.startswith("cuda")
    height, width = frames[0].shape[:2]

    for i in range(warmup_runs):
        detector.predict(frames[i % len(frames)])
    _cuda_sync()
    if on_gpu:
        torch.cuda.reset_peak_memory_stats()

    process = psutil.Process()
    process.cpu_percent(None)  # prime the counter
    e2e: list[float] = []
    pre: list[float] = []
    inf: list[float] = []
    post: list[float] = []

    for _ in range(repeats):
        for frame in frames:
            start = time.perf_counter()
            result = detector.predict(frame)
            _cuda_sync()
            e2e.append((time.perf_counter() - start) * 1000)
            pre.append(result.timing.preprocess_ms)
            inf.append(result.timing.inference_ms)
            post.append(result.timing.postprocess_ms)

    cpu = process.cpu_percent(None) / (psutil.cpu_count() or 1)  # normalise to whole machine
    peak = torch.cuda.max_memory_allocated() / 1024**2 if on_gpu else None

    return BenchmarkResult(
        model=detector.name,
        device=detector.device,
        frame_size=f"{width}x{height}",
        end_to_end=LatencyStats.from_samples(e2e),
        preprocess_mean_ms=round(float(np.mean(pre)), 2),
        inference_mean_ms=round(float(np.mean(inf)), 2),
        postprocess_mean_ms=round(float(np.mean(post)), 2),
        peak_gpu_memory_mb=round(peak, 1) if peak is not None else None,
        process_rss_mb=round(process.memory_info().rss / 1024**2, 1),
        cpu_percent=round(cpu, 1),
    )


def release_gpu_memory() -> None:
    """Free cached GPU memory between models so peak-memory figures are per model."""
    import torch

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
