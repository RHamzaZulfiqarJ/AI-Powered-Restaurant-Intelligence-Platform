"""Module 3.4 — measure the live video stream of a running system (HTTP client only).

Start the system first (``python main.py``), then:

    python scripts/measure/measure_stream.py --camera cam01 --viewers 3 --seconds 60

Opens ``--viewers`` concurrent MJPEG streams and reports, per viewer, frames
received, frame interval and frame age (capture to send, from the ``X-Frame-Age-Ms``
header). Writes ``reports/benchmarks/stream_latency.{md,json}``. No frame is saved.
"""

from __future__ import annotations

import argparse
import itertools
import json
import statistics
import threading
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from restaurant_ai.core.paths import reports_dir


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q / 100 * len(ordered)))], 1)


def watch(url: str, seconds: float, out: dict[str, Any]) -> None:
    arrivals: list[float] = []
    ages: list[float] = []
    sizes: list[int] = []
    error = None
    deadline = time.perf_counter() + seconds
    try:
        with httpx.stream("GET", url, timeout=10) as response:
            if response.status_code != 200:
                raise RuntimeError(f"HTTP {response.status_code}: {response.read()[:200]!r}")
            buffer = b""
            for chunk in response.iter_bytes():
                buffer += chunk
                while b"\r\n\r\n" in buffer:
                    head, _, rest = buffer.partition(b"\r\n\r\n")
                    lines = head.decode(errors="replace").split("\r\n")
                    fields = dict(line.split(": ", 1) for line in lines if ": " in line)
                    size = int(fields["Content-Length"])
                    if len(rest) < size + 2:
                        break
                    if rest[:2] != b"\xff\xd8":
                        raise RuntimeError("part is not a JPEG")
                    buffer = rest[size + 2 :]
                    arrivals.append(time.perf_counter())
                    sizes.append(size)
                    if "X-Frame-Age-Ms" in fields:
                        ages.append(float(fields["X-Frame-Age-Ms"]))
                if time.perf_counter() >= deadline:
                    break
    except Exception as exc:  # reported, not raised: one failing viewer is a finding
        error = repr(exc)
    gaps = [(b - a) * 1000 for a, b in itertools.pairwise(arrivals)]
    out.update(
        frames=len(arrivals),
        fps=round(len(arrivals) / seconds, 2),
        interval_ms_p50=pct(gaps, 50),
        interval_ms_p95=pct(gaps, 95),
        age_ms_p50=pct(ages, 50),
        age_ms_p95=pct(ages, 95),
        age_ms_max=round(max(ages), 1) if ages else None,
        jpeg_kb_mean=round(statistics.fmean(sizes) / 1024, 1) if sizes else None,
        error=error,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the live MJPEG stream")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--camera", default="cam01")
    parser.add_argument("--viewers", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=60.0)
    args = parser.parse_args()
    url = f"{args.base_url}/stream/{args.camera}"
    results: list[dict[str, Any]] = [{} for _ in range(args.viewers)]
    threads = [threading.Thread(target=watch, args=(url, args.seconds, r)) for r in results]
    for t in threads:
        t.start()
    time.sleep(min(5.0, args.seconds / 2))
    health = httpx.get(f"{args.base_url}/api/metrics/performance", timeout=10).json()
    for t in threads:
        t.join()
    service = health["cameras"].get(args.camera, {})
    summary = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "camera": args.camera,
        "viewers": args.viewers,
        "seconds": args.seconds,
        "target_fps": service.get("target_fps"),
        "processing_fps": service.get("processing_fps"),
        "live_frames_during_run": service.get("live_frames"),
        "render_ms_p50": (service.get("ms") or {}).get("render_p50"),
        "per_viewer": results,
        "ok": all(r.get("error") is None and r.get("frames", 0) > 0 for r in results),
    }
    out = reports_dir() / "benchmarks" / "stream_latency"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    lines = [
        f"# Live stream ({args.camera}, {args.viewers} viewers, {args.seconds:g} s)",
        "",
        f"{'OK' if summary['ok'] else 'PROBLEM'} — {summary['generated_at']}; processing "
        f"{summary['processing_fps']} / {summary['target_fps']} FPS; render p50 "
        f"{summary['render_ms_p50']} ms",
        "",
        "| Viewer | Frames | FPS | Interval p50 / p95 (ms) | Age p50 / p95 / max (ms) "
        "| JPEG KB | Error |",
        "|---|---|---|---|---|---|---|",
        *(
            f"| {i + 1} | {r['frames']} | {r['fps']} | {r['interval_ms_p50']} / "
            f"{r['interval_ms_p95']} | {r['age_ms_p50']} / {r['age_ms_p95']} / "
            f"{r['age_ms_max']} | {r['jpeg_kb_mean']} | {r['error'] or ''} |"
            for i, r in enumerate(results)
        ),
    ]
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
