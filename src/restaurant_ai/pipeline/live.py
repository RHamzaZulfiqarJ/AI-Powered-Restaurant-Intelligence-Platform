"""Live frames for the browser (Modules 3.2 and 3.4).

``FrameBuffer`` holds the newest annotated, anonymised JPEG of one camera. Viewers
(MJPEG streams) wait for a newer one; nothing is queued, so a slow viewer only skips
frames and never delays the pipeline or the other viewers.

**Render on demand.** Blurring faces costs 140-240 ms per frame on the CPU, so the
service renders only while someone watches: a stream holds a *viewer lease* that it
renews on every wait, and a snapshot request asks for frames for a few seconds. A
lease that is not renewed (a dropped connection whose clean-up never ran) expires on
its own, so a lost viewer can never keep the renderer busy forever.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import NamedTuple


class LiveFrame(NamedTuple):
    sequence: int
    jpeg: bytes
    timestamp: datetime | None  # when the camera captured it (frame clock)
    captured_perf: float | None  # time.perf_counter() at capture, for the frame's age


def _pct(values: deque[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q / 100 * len(ordered)))], 1)


class FrameBuffer:
    def __init__(
        self,
        *,
        enabled: bool = True,
        always_render: bool = False,
        demand_s: float = 10.0,
        lease_s: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``enabled``: live frames configured at all. ``always_render``: render even
        without viewers (tests, recording). ``demand_s``: how long a snapshot request
        keeps frames coming. ``lease_s``: a viewer that does not wait again within
        this time no longer counts."""
        self.enabled = enabled
        self.always_render = always_render
        self._demand_s, self._lease_s, self._clock = demand_s, lease_s, clock
        self._cond = threading.Condition()
        self._frame: LiveFrame | None = None
        self._closed = False
        self._viewers: dict[int, float] = {}  # token -> last renewal
        self._tokens = itertools.count(1)
        self._demand_until = 0.0
        self._sent = 0
        self._age_ms: deque[float] = deque(maxlen=600)

    # ------------------------------------------------------------- producer

    def publish(
        self,
        jpeg: bytes,
        *,
        timestamp: datetime | None = None,
        captured_perf: float | None = None,
    ) -> None:
        with self._cond:
            sequence = -1 if self._frame is None else self._frame.sequence
            self._frame = LiveFrame(sequence + 1, jpeg, timestamp, captured_perf)
            self._cond.notify_all()

    @property
    def wanted(self) -> bool:
        """Whether the service should render live frames now."""
        if not self.enabled:
            return False
        with self._cond:
            self._expire()
            return self.always_render or bool(self._viewers) or self._clock() < self._demand_until

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    # ------------------------------------------------------------- consumers

    @property
    def closed(self) -> bool:
        return self._closed

    def latest(
        self, after: int = -1, timeout: float | None = None, *, viewer: int | None = None
    ) -> LiveFrame | None:
        """The newest frame with a sequence above ``after``; ``None`` on timeout or when
        closed. ``viewer``: renew that viewer's lease."""
        with self._cond:
            if viewer is not None and viewer in self._viewers:
                self._viewers[viewer] = self._clock()
            self._cond.wait_for(
                lambda: (self._frame is not None and self._frame.sequence > after) or self._closed,
                timeout,
            )
            if viewer is not None and viewer in self._viewers:
                self._viewers[viewer] = self._clock()
            frame = self._frame
            return frame if frame is not None and frame.sequence > after else None

    def open_viewer(self, max_viewers: int) -> int | None:
        """A viewer token, or ``None`` if ``max_viewers`` are already watching."""
        with self._cond:
            self._expire()
            if len(self._viewers) >= max_viewers:
                return None
            token = next(self._tokens)
            self._viewers[token] = self._clock()
            return token

    def close_viewer(self, token: int) -> None:
        with self._cond:
            self._viewers.pop(token, None)

    def request(self) -> None:
        """Ask for frames for ``demand_s`` (a snapshot or a viewer about to connect)."""
        with self._cond:
            self._demand_until = max(self._demand_until, self._clock() + self._demand_s)

    def record_sent(self, age_ms: float | None) -> None:
        with self._cond:
            self._sent += 1
            if age_ms is not None:
                self._age_ms.append(age_ms)

    def stats(self) -> dict[str, float | int | bool | None]:
        with self._cond:
            self._expire()
            return {
                "enabled": self.enabled,
                "viewers": len(self._viewers),
                "sent": self._sent,
                "age_p50_ms": _pct(self._age_ms, 50),
                "age_p95_ms": _pct(self._age_ms, 95),
            }

    def _expire(self) -> None:
        cutoff = self._clock() - self._lease_s
        for token in [t for t, seen in self._viewers.items() if seen < cutoff]:
            del self._viewers[token]
