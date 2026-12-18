"""Module 4.1 — processing-rate profile of the real camera service (GPU).

Runs the real service (models, capture, processor, live pictures, database writer) on a
camera (default ``cam01``, the looping stock clip) once per processing rate. A simulated
dashboard viewer keeps the live pictures coming, so they are drawn and measured too.
After a warm-up, it records for ``--seconds``:

* the rate reached (frames processed per second) against the target;
* every stage of a frame, p50 / p95 / max in ms: detect, dedup, track, view, objects,
  table_model, discovery, tables, tabletop, record, count; and of a live picture:
  render.privacy, render.draw, render.resize, render.encode;
* the whole cycle and the frame's age when done; reading (decoding) one camera frame;
* the live video as a viewer gets it: pictures per second and their age;
* CPU (% of the machine, and cores busy), GPU (busy %, memory), process memory.

``max`` as a rate means "as fast as it goes" (60). ``--auto-layout`` ignores a drawn
layout, so the table models (YOLOE and the object model) run as they do in a new
restaurant. A fresh database per rate (``data/db/profile.sqlite``) keeps other runs apart.

Writes ``reports/benchmarks/fps_profile_<label>.md`` and ``.json``.

Usage:
    python scripts/measure/profile_fps.py --label baseline
    python scripts/measure/profile_fps.py --label baseline-auto --auto-layout
    python scripts/measure/profile_fps.py --label quick --rates 3,10 --seconds 30
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.pipeline.config import ServiceConfig, load_service_config
from restaurant_ai.pipeline.factory import build_service

MAX_RATE = 60.0
SMI = shutil.which("nvidia-smi")  # the GPU figures; None without an NVIDIA driver
FRAME_STAGES = (
    "detect", "dedup", "track", "view", "objects", "table_model",
    "discovery", "tables", "tabletop", "plates", "record", "count",
)  # fmt: skip
RENDER_STAGES = ("render.privacy", "render.draw", "render.resize", "render.encode")


def parse_rates(text: str) -> list[float]:
    return [MAX_RATE if r.strip() == "max" else float(r) for r in text.split(",") if r.strip()]


class Sampler(threading.Thread):
    """GPU (nvidia-smi) and CPU samples every second until stopped."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.stop = threading.Event()
        self.gpu_busy: list[float] = []
        self.gpu_mem: list[float] = []
        self.cpu: list[float] = []
        self.gpu_error: str | None = None

    def run(self) -> None:
        process = psutil.Process()
        process.cpu_percent(None)
        while not self.stop.wait(1.0):
            self.cpu.append(process.cpu_percent(None))
            if SMI is None:
                self.gpu_error = "nvidia-smi not found"
                continue
            try:
                out = subprocess.run(  # noqa: S603  (a fixed command)
                    [SMI, "--query-gpu=utilization.gpu,memory.used",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=5, check=True,
                ).stdout.splitlines()[0]  # fmt: skip
                busy, mem = (float(v) for v in out.split(","))
                self.gpu_busy.append(busy)
                self.gpu_mem.append(mem)
            except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
                self.gpu_error = f"{type(exc).__name__}: {exc}"


class Viewer(threading.Thread):
    """A dashboard viewer: takes every new live picture, notes how old it is."""

    def __init__(self, service: Any) -> None:
        super().__init__(daemon=True)
        self.service, self.stop = service, threading.Event()
        self.times: list[float] = []
        self.ages: list[float] = []

    def run(self) -> None:
        frames = self.service.frames
        token = frames.open_viewer(10)
        after = -1
        try:
            while not self.stop.is_set():
                frame = frames.latest(after, 1.0, viewer=token)
                if frame is None:
                    continue
                after = frame.sequence
                self.times.append(time.monotonic())
                if frame.captured_perf is not None:
                    self.ages.append((time.perf_counter() - frame.captured_perf) * 1000)
        finally:
            if token is not None:
                frames.close_viewer(token)


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q / 100 * len(ordered)))], 1)


def profile_config(db: Path, overrides: dict[str, Any]) -> ServiceConfig:
    """The service settings of one profile run: the configured ones, ``--set`` changes,
    a throwaway database, and no rate warnings (the lowest ratio allowed)."""
    base = load_service_config()
    return ServiceConfig.model_validate(
        base.model_dump()
        | overrides
        | {"database": str(db), "resume": False, "min_fps_ratio": 0.01}
    )


def run_rate(args: argparse.Namespace, rate: float, db: Path) -> dict[str, Any]:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)
    config = profile_config(db, args.overrides["service"])
    service = build_service(
        args.camera,
        config,
        processing_fps=rate,
        auto_layout_only=args.auto_layout,
        auto_overrides=args.overrides["auto"],
    )
    viewer = Viewer(service)
    service.start()
    viewer.start()
    try:
        time.sleep(args.warmup)
        service.reset_timings()
        viewer.times.clear()
        viewer.ages.clear()
        sampler = Sampler()
        frames0 = service.health()["frames_processed"]
        t0 = time.monotonic()
        sampler.start()
        time.sleep(args.seconds)
        elapsed = time.monotonic() - t0
        h = service.health()
        sampler.stop.set()
        sampler.join(5)
    finally:
        viewer.stop.set()
        viewer.join(5)
        service.stop()
    frames = h["frames_processed"] - frames0
    shown = [t for t in viewer.times if t >= t0]
    cores = psutil.cpu_count(logical=True) or 1
    cpu_mean = statistics.fmean(sampler.cpu) if sampler.cpu else None
    return {
        "target_fps": rate,
        "reached_fps": round(frames / elapsed, 2),
        "frames": frames,
        "camera_fps": h["camera_fps"],
        "camera_read_ms": h["camera_read_ms"],
        "cycle_p95": h["ms"]["cycle_p95"],
        "frame_age_p95": h["ms"]["frame_age_p95"],
        "stages": h["stages"],
        "video_fps": round(len(shown) / elapsed, 2),
        "video_age_p50": pct(viewer.ages, 50),
        "video_age_p95": pct(viewer.ages, 95),
        "render_skipped": h["live_frames"]["skipped"],
        "cpu_machine_pct": None if cpu_mean is None else round(cpu_mean / cores, 1),
        "cpu_cores_busy": None if cpu_mean is None else round(cpu_mean / 100, 2),
        "gpu_busy_mean": round(statistics.fmean(sampler.gpu_busy), 1) if sampler.gpu_busy else None,
        "gpu_busy_max": max(sampler.gpu_busy) if sampler.gpu_busy else None,
        "gpu_mem_mb_max": max(sampler.gpu_mem) if sampler.gpu_mem else None,
        "gpu_error": sampler.gpu_error,
        "private_mb": h["memory_mb"]["private"],
        "errors": h["errors"],
    }


def stage(r: dict[str, Any], name: str, key: str = "p50") -> str:
    s = r["stages"].get(name)
    return "-" if s is None or s.get(key) is None else f"{s[key]:g}"


def report(meta: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    auto = " (automatic layout: table models on)" if meta["auto_layout"] else ""
    lines = [
        f"# Processing-rate profile: {meta['label']}",
        "",
        f"- Camera `{meta['camera']}`{auto}; {meta['seconds']:g} s measured per rate after "
        f"{meta['warmup']:g} s warm-up; {meta['started']}",
        f"- Machine: {meta['cpu']} logical CPUs; GPU: {meta['gpu']}",
        f"- Settings changed for this run: {', '.join(meta.get('settings') or []) or 'none'}",
        "",
        "## Rate, cycle and video",
        "",
        "| Target | Reached | Cycle p95 ms | Frame age p95 ms | Video pictures/s "
        "| Video age p50 / p95 ms | CPU % (cores) | GPU busy mean / max % | Errors |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        target = "max" if r["target_fps"] >= MAX_RATE else f"{r['target_fps']:g}"
        lines.append(
            f"| {target} | {r['reached_fps']} | {r['cycle_p95']} | {r['frame_age_p95']} | "
            f"{r['video_fps']} | {r['video_age_p50']} / {r['video_age_p95']} | "
            f"{r['cpu_machine_pct']} ({r['cpu_cores_busy']}) | "
            f"{r['gpu_busy_mean']} / {r['gpu_busy_max']} | {r['errors']} |"
        )
    for title, names in (("Frame stages", FRAME_STAGES), ("Live picture stages", RENDER_STAGES)):
        lines += ["", f"## {title} (ms, p50 / p95; n = frames that ran it)", ""]
        lines.append("| Target | " + " | ".join(names) + " |")
        lines.append("|---" * (len(names) + 1) + "|")
        for r in rows:
            target = "max" if r["target_fps"] >= MAX_RATE else f"{r['target_fps']:g}"
            cells = []
            for n in names:
                s = r["stages"].get(n)
                cells.append(
                    "-" if s is None else f"{stage(r, n)} / {stage(r, n, 'p95')} (n {s['n']})"
                )
            lines.append(f"| {target} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Camera reading",
        "",
        "| Target | Camera frames/s | Read (decode) ms p50 / p95 |",
        "|---|---|---|",
    ]
    for r in rows:
        target = "max" if r["target_fps"] >= MAX_RATE else f"{r['target_fps']:g}"
        rd = r["camera_read_ms"]
        lines.append(f"| {target} | {r['camera_fps']} | {rd['p50']} / {rd['p95']} |")
    return "\n".join(lines) + "\n"


def gpu_name() -> str:
    if SMI is None:
        return "not found (nvidia-smi)"
    try:
        return subprocess.run(  # noqa: S603  (a fixed command)
            [SMI, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip() or "?"  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return "not found (nvidia-smi)"


def parse_overrides(items: list[str]) -> dict[str, dict[str, Any]]:
    """``service.thread_switch_ms=null`` / ``auto.burst_interval_s=0`` → settings
    (values are JSON; a bare word is a string)."""
    out: dict[str, dict[str, Any]] = {"service": {}, "auto": {}}
    for item in items:
        key, sep, raw = item.partition("=")
        group, dot, name = key.partition(".")
        if not sep or not dot or group not in out or not name:
            raise SystemExit(f"--set {item!r}: expected service.<name>=<value> or auto.<name>=...")
        try:
            out[group][name] = json.loads(raw)
        except json.JSONDecodeError:
            out[group][name] = raw
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Processing-rate profile (GPU)")
    parser.add_argument("--label", required=True, help="Name of this run, e.g. baseline")
    parser.add_argument("--camera", default="cam01")
    parser.add_argument("--rates", default="3,5,8,10,15,max")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--warmup", type=float, default=15.0)
    parser.add_argument("--auto-layout", action="store_true", help="Table models on (YOLOE)")
    parser.add_argument("--db", type=Path, default=data_dir() / "db" / "profile.sqlite")
    parser.add_argument(
        "--set", action="append", default=[], metavar="GROUP.NAME=VALUE",
        help="Change one setting for this run, e.g. service.thread_switch_ms=null",
    )  # fmt: skip
    args = parser.parse_args()
    args.overrides = parse_overrides(args.set)
    init_process(log_file_name="profile_fps.log")
    meta = {
        "label": args.label, "camera": args.camera, "auto_layout": args.auto_layout,
        "seconds": args.seconds, "warmup": args.warmup, "settings": args.set,
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
        "cpu": psutil.cpu_count(logical=True), "gpu": gpu_name(),
    }  # fmt: skip
    rows = []
    for rate in parse_rates(args.rates):
        print(
            f"rate {rate:g}: warming up {args.warmup:g} s, measuring {args.seconds:g} s", flush=True
        )
        r = run_rate(args, rate, args.db)
        rows.append(r)
        print(
            f"  reached {r['reached_fps']} fps, cycle p95 {r['cycle_p95']} ms, "
            f"video {r['video_fps']} pictures/s, CPU {r['cpu_machine_pct']} %, "
            f"GPU {r['gpu_busy_mean']} %",
            flush=True,
        )
    out = reports_dir() / "benchmarks" / f"fps_profile_{args.label}"
    out.with_suffix(".json").write_text(
        json.dumps({"meta": meta, "rows": rows}, indent=2) + "\n", encoding="utf-8"
    )
    out.with_suffix(".md").write_text(report(meta, rows), encoding="utf-8")
    print(f"written: {out.with_suffix('.md')}")
    return 0 if all(r["errors"] == 0 for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
