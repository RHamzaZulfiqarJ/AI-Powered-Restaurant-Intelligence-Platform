"""Deterministic frame sampling from video files for offline evaluation.

(Live/RTSP ingestion is Module 1.3; this helper is for repeatable evaluation only.)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.detection.yolo import Frame


@dataclass(frozen=True, slots=True)
class SampledFrame:
    clip: str
    index: int
    image: Frame


def video_frame_count(path: Path) -> int:
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise OSError(f"Cannot open video: {path}")
        return int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    finally:
        capture.release()


def evenly_spaced_indices(total: int, count: int) -> list[int]:
    """``count`` indices spread uniformly over ``[0, total)``, centred in each segment."""
    if total <= 0 or count <= 0:
        return []
    count = min(count, total)
    step = total / count
    return [int(step * i + step / 2) for i in range(count)]


def sample_frames(path: Path, count: int) -> list[SampledFrame]:
    """Read ``count`` evenly spaced frames from ``path`` (seek + read, deterministic)."""
    indices = evenly_spaced_indices(video_frame_count(path), count)
    capture = cv2.VideoCapture(str(path))
    frames: list[SampledFrame] = []
    try:
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, image = capture.read()
            if not ok or image is None:
                continue
            frames.append(SampledFrame(path.stem, index, np.ascontiguousarray(image)))
    finally:
        capture.release()
    if not frames:
        raise OSError(f"No frames could be read from {path}")
    return frames
