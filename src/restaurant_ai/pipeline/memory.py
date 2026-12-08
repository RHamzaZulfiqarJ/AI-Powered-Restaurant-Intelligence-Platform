"""Memory-growth watch for the running service (Module 3.2, decision 2026-12-08).

A leak shows up only over hours, so the service samples its own memory (private bytes;
on Windows RSS is the working set, which the OS trims) every ``sample_s`` seconds and
fits a least-squares slope over the last ``window_s``. It reports a problem when:

* the slope exceeds ``max_slope_mb_per_h`` once the samples span ``min_span_s`` (a
  short span cannot tell a one-off allocation from growth), or
* memory exceeds an absolute ``limit_mb`` (optional; machine dependent).

The first ``warmup_s`` are not sampled: models, CUDA, allocator pools and the
time-bounded buffers (tracks, locked-count history) fill up then.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class MemoryTrend:
    current_mb: float | None
    slope_mb_per_h: float | None  # None until the samples span ``min_span_s``
    growth_mb: float | None  # last minus first sample in the window
    span_h: float
    samples: int

    def as_dict(self) -> dict[str, float | int | None]:
        return {
            "current_mb": self.current_mb,
            "slope_mb_per_h": self.slope_mb_per_h,
            "growth_mb": self.growth_mb,
            "span_h": round(self.span_h, 2),
            "samples": self.samples,
        }


class MemoryWatch:
    def __init__(
        self,
        *,
        sample_s: float,
        warmup_s: float,
        window_s: float,
        min_span_s: float,
        max_slope_mb_per_h: float,
        limit_mb: float | None = None,
    ) -> None:
        if not 0 < min_span_s <= window_s:
            raise ValueError("need 0 < min_span_s <= window_s")
        self.sample_s, self.warmup_s, self.window_s = sample_s, warmup_s, window_s
        self.min_span_s, self.max_slope, self.limit_mb = min_span_s, max_slope_mb_per_h, limit_mb
        self._start: float | None = None
        self._next = 0.0
        self._current: float | None = None
        self._samples: deque[tuple[float, float]] = deque()

    def due(self, mono: float) -> bool:
        if self._start is None:
            self._start = mono
            self._next = mono + self.warmup_s
        return mono >= self._next

    def add(self, mono: float, mb: float) -> None:
        """Record a sample (call when ``due``)."""
        self._current = mb
        self._next = mono + self.sample_s
        self._samples.append((mono, mb))
        while self._samples and mono - self._samples[0][0] > self.window_s:
            self._samples.popleft()

    def trend(self) -> MemoryTrend:
        s = self._samples
        span = s[-1][0] - s[0][0] if s else 0.0
        slope = None
        if len(s) >= 3 and span >= self.min_span_s:
            t = [m for m, _ in s]
            y = [v for _, v in s]
            mt, my = statistics.fmean(t), statistics.fmean(y)
            var = sum((a - mt) ** 2 for a in t)
            cov = sum((a - mt) * (b - my) for a, b in zip(t, y, strict=True))
            slope = round(cov / var * 3600, 2) if var else None
        return MemoryTrend(
            current_mb=self._current,
            slope_mb_per_h=slope,
            growth_mb=round(s[-1][1] - s[0][1], 1) if s else None,
            span_h=span / 3600,
            samples=len(s),
        )

    def problems(self) -> list[tuple[str, str]]:
        """(severity, detail) for each finding; empty when memory looks healthy."""
        found: list[tuple[str, str]] = []
        tr = self.trend()
        if (
            self.limit_mb is not None
            and tr.current_mb is not None
            and tr.current_mb > self.limit_mb
        ):
            found.append(("error", f"memory {tr.current_mb:.0f} MB above {self.limit_mb:.0f} MB"))
        if tr.slope_mb_per_h is not None and tr.slope_mb_per_h > self.max_slope:
            found.append((
                "warning",
                f"memory growing {tr.slope_mb_per_h:.1f} MB/h over {tr.span_h:.1f} h "
                f"(+{tr.growth_mb} MB, limit {self.max_slope:g} MB/h)",
            ))  # fmt: skip
        return found
