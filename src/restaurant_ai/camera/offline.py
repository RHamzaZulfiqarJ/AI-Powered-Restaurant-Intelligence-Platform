"""Deterministic, sequential frame iteration for offline processing.

Unlike :class:`~restaurant_ai.camera.reader.CameraReader` (latest-frame semantics,
frames are skipped while the consumer is busy), this yields *every* ``stride``-th
frame in order. Use it to produce complete annotated videos and for evaluation.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.camera.types import Frame

DEFAULT_FPS = 25.0


def video_fps(path: Path) -> float:
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise OSError(f"Cannot open video: {path}")
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        return fps if 0 < fps < 240 else DEFAULT_FPS
    finally:
        capture.release()


def iter_video_frames(
    path: Path,
    *,
    camera_id: str = "offline",
    start_time: datetime | None = None,
    stride: int = 1,
    max_frames: int | None = None,
) -> Iterator[Frame]:
    """Yield every ``stride``-th frame of ``path`` with video-time timestamps.

    ``Frame.sequence`` is the 0-based frame index in the video, so results can be
    joined with ground-truth labels by index.
    """
    if stride < 1:
        raise ValueError("stride must be >= 1")
    if start_time is not None and start_time.tzinfo is None:
        raise ValueError("start_time must be timezone-aware")
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise OSError(f"Cannot open video: {path}")
    try:
        fps = float(capture.get(cv2.CAP_PROP_FPS))
        fps = fps if 0 < fps < 240 else DEFAULT_FPS
        origin = start_time or datetime.now(UTC)
        index = 0
        produced = 0
        while max_frames is None or produced < max_frames:
            if index % stride:
                if not capture.grab():  # skip without decoding into a numpy array
                    break
                index += 1
                continue
            ok, image = capture.read()
            if not ok or image is None:
                break
            yield Frame(
                camera_id=camera_id,
                sequence=index,
                timestamp=origin + timedelta(seconds=index / fps),
                captured_monotonic=time.perf_counter(),
                image=np.ascontiguousarray(image),
            )
            produced += 1
            index += 1
    finally:
        capture.release()
