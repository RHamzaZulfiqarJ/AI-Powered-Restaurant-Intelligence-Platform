"""Processing-rate throttle based on frame timestamps (works at any replay speed)."""

from __future__ import annotations

from datetime import datetime, timedelta

_TOLERANCE = timedelta(milliseconds=1)


class FrameThrottle:
    """Accept at most ``fps`` frames per second of *observation time*.

    Uses frame timestamps rather than the wall clock, so an 8x replay is
    processed at the same per-observed-second rate as a live camera.

    Slots are scheduled on a fixed grid (``next_due += interval``) rather than
    relative to the last accepted frame, so the long-run rate does not drift
    when the camera frame rate is not a multiple of ``fps``.
    """

    def __init__(self, fps: float) -> None:
        if fps <= 0:
            raise ValueError("fps must be > 0")
        self._interval = timedelta(seconds=1.0 / fps)
        self._next_due: datetime | None = None
        self._last_seen: datetime | None = None

    def accept(self, timestamp: datetime) -> bool:
        went_backwards = self._last_seen is not None and timestamp < self._last_seen
        self._last_seen = timestamp
        if self._next_due is None or went_backwards:
            # First frame, or clock reset (e.g. replay restarted): start a new grid.
            self._next_due = timestamp + self._interval
            return True
        if timestamp + _TOLERANCE < self._next_due:
            return False
        self._next_due += self._interval
        if timestamp >= self._next_due:
            # After a gap (camera outage), don't burst to catch up: realign the grid.
            self._next_due = timestamp + self._interval
        return True

    def reset(self) -> None:
        self._next_due = None
        self._last_seen = None
