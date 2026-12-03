"""Scripted fake video source for deterministic reader tests."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Literal

import numpy as np

from restaurant_ai.camera.sources import SourceOpenError
from restaurant_ai.camera.types import Image

Step = Image | None | Literal["raise"]


def image(value: int = 0) -> Image:
    return np.full((4, 6, 3), value % 256, dtype=np.uint8)


class FakeSource:
    """Replays a script of frames/failures.

    * ``open_failures``: number of initial ``open()`` calls that raise.
    * ``script``: items returned by ``read()``: an image, ``None`` (failed read)
      or ``"raise"`` (exception). Recorded sources then report ``at_end``;
      live sources keep returning ``None`` (or repeat if ``repeat_last``).
    """

    def __init__(
        self,
        script: Sequence[Step] = (),
        *,
        live: bool = True,
        fps: float | None = None,
        open_failures: int = 0,
        always_fail_open: bool = False,
        endless: bool = False,
    ) -> None:
        self._script = list(script)
        self._live = live
        self._fps = fps
        self._open_failures = open_failures
        self._always_fail_open = always_fail_open
        self._endless = endless
        self._cursor = 0
        self.open_calls = 0
        self.close_calls = 0
        self.is_open = False
        self.seeks: list[int] = []
        self.lock = threading.Lock()

    @property
    def description(self) -> str:
        return "fake"

    @property
    def is_live(self) -> bool:
        return self._live

    @property
    def fps(self) -> float | None:
        return self._fps

    @property
    def position(self) -> int:
        return self._cursor

    def open(self) -> None:
        with self.lock:
            self.open_calls += 1
            if self._always_fail_open or self.open_calls <= self._open_failures:
                raise SourceOpenError("fake open failure")
            self.is_open = True
            if not self._live:
                self._cursor = 0  # like OpenCV: reopening a file starts at frame 0

    def read(self) -> Image | None:
        if self._endless:
            self._cursor += 1
            return image(self._cursor)
        if self._cursor >= len(self._script):
            return None
        step = self._script[self._cursor]
        self._cursor += 1
        if isinstance(step, str):
            raise RuntimeError("fake read crash")
        return step

    def at_end(self) -> bool:
        return not self._live and not self._endless and self._cursor >= len(self._script)

    def seek(self, frame_index: int) -> None:
        self.seeks.append(frame_index)
        self._cursor = frame_index

    def close(self) -> None:
        with self.lock:
            self.close_calls += 1
            self.is_open = False
