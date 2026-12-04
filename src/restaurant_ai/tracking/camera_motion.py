"""Global camera motion (translation) by phase correlation.

Fixed CCTV does not need this (the offset stays at zero, and the default config
leaves it off). It exists for cameras that drift, sway or get bumped, and for the
stock clips used in development, which are handheld or panning. Movement of a
person is then measured relative to the scene, not to the image.

Only translation is estimated; rotation, zoom and parallax are not. On a strongly
handheld clip the compensation is therefore approximate.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

Image = npt.NDArray[np.uint8]


class CameraMotion:
    """Cumulative image offset of the static scene since the first frame.

    A scene point seen at ``p`` in the first frame appears at ``p + offset`` later.
    """

    def __init__(self, work_width: int = 480, min_response: float = 0.05) -> None:
        self.work_width = work_width
        self.min_response = min_response
        self._prev: npt.NDArray[np.float32] | None = None
        self._window: npt.NDArray[Any] | None = None
        self._scale = 1.0
        self.offset = (0.0, 0.0)

    def update(self, image: Image) -> tuple[float, float]:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        self._scale = gray.shape[1] / self.work_width
        height = max(1, round(gray.shape[0] / self._scale))
        small = cv2.resize(gray, (self.work_width, height), interpolation=cv2.INTER_AREA)
        cur = small.astype(np.float32)
        if self._window is None or self._window.shape != cur.shape:
            self._window = cv2.createHanningWindow((cur.shape[1], cur.shape[0]), cv2.CV_32F)
            self._prev = None
        if self._prev is not None:
            (dx, dy), response = cv2.phaseCorrelate(self._prev, cur, self._window)
            if response >= self.min_response:  # weak peak: no reliable estimate, assume still
                ox, oy = self.offset
                self.offset = (ox + dx * self._scale, oy + dy * self._scale)
        self._prev = cur
        return self.offset

    def reset(self) -> None:
        self._prev = None
        self.offset = (0.0, 0.0)
