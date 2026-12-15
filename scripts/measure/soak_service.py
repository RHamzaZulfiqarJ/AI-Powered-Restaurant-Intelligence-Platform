"""Module 3.2 — soak test of the pipeline service (GPU).

Runs the real service (models, capture, processor, render, database writer) on camera
``cam01`` (the looping stock clip, real-time replay) for ``--minutes``, sampling its
health every ``--sample-s`` seconds, then stops it gracefully and checks:

* **throughput** (normal mode): processed frames >= 90 % of minutes x 60 x target FPS;
* **no leak trend** (plan acceptance): after warm-up, process memory and GPU memory
  grow by at most ``--max-slope`` MB per *production hour* (least-squares slope
  against frames processed, scaled to one hour at the camera's production FPS) and
  ``--max-growth`` MB in total. Process memory is **private bytes**: on Windows RSS is
  the working set, which the OS trims under memory pressure (a 2026-12-07 soak
  "passed" on a 1.2 GB trim);
* **no failures**: no failed frames, live frames or database writes; backlog bounded;
* **graceful stop** within the shutdown timeout, and a consistent history.

``--fast`` (accelerated soak): leaks grow per frame and per job, not per wall-clock
hour, so the service processes every replayed frame (``--fast-fps``, default 24)
instead of the camera's rate and runs its periodic jobs every few seconds. 20 minutes
then cover about as many frames as several production hours; the memory criteria are
the same per production hour of frames.

A dashboard viewer watches the live picture throughout (``--no-viewer`` to leave it
idle), so face blurring, drawing and encoding are soaked too; at the normal rate at
least 80 % of the processed frames must reach it (Module 4.1).
``--tracemalloc`` adds Python allocation snapshots
(after warm-up and at the end) and reports the source lines that grew most.

A fresh database (``data/db/soak.sqlite``) keeps the soak apart from other runs.

Usage:
    python scripts/measure/soak_service.py --minutes 60
    python scripts/measure/soak_service.py --fast --minutes 20 --tracemalloc
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir, reports_dir
from restaurant_ai.database import Repository, check_consistency
from restaurant_ai.pipeline.config import load_service_config
from restaurant_ai.pipeline.factory import build_service

sys.path.insert(0, str(Path(__file__).parent))
from profile_fps import Viewer, pct


def slope(x: list[float], y: list[float]) -> float | None:
    """Least-squares slope of ``y`` against ``x``."""
    if len(x) < 3:
        return None
    mx, my = statistics.fmean(x), statistics.fmean(y)
    var = sum((v - mx) ** 2 for v in x)
    if var == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y, strict=True)) / var


def top_growth(before: tracemalloc.Snapshot, after: tracemalloc.Snapshot) -> list[dict[str, Any]]:
    ignore = [tracemalloc.Filter(False, tracemalloc.__file__)]
    stats = after.filter_traces(ignore).compare_to(before.filter_traces(ignore), "lineno")
    return [
        {
            "where": f"{s.traceback[0].filename}:{s.traceback[0].lineno}",
            "growth_kb": round(s.size_diff / 1024, 1),
            "size_kb": round(s.size / 1024, 1),
            "count_diff": s.count_diff,
        }
        for s in sorted(stats, key=lambda s: s.size_diff, reverse=True)[:25]
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Soak test of the pipeline service (GPU)")
    parser.add_argument("--camera", default="cam01")
    parser.add_argument("--minutes", type=float, default=60.0)
    parser.add_argument("--sample-s", type=float, default=10.0)
    parser.add_argument("--warmup-min", type=float, default=5.0, help="Excluded from the trend")
    parser.add_argument("--max-slope", type=float, default=20.0, help="MB per production hour")
    parser.add_argument("--max-growth", type=float, default=50.0, help="MB after warm-up")
    parser.add_argument("--fast", action="store_true", help="Accelerated soak (see above)")
    parser.add_argument("--fast-fps", type=float, default=24.0)
    parser.add_argument("--tracemalloc", action="store_true", help="Python allocation diff")
    parser.add_argument("--db", type=Path, default=data_dir() / "db" / "soak.sqlite")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--no-viewer", action="store_true", help="Leave the live picture idle")
    args = parser.parse_args()
    out_path = args.out or reports_dir() / "benchmarks" / (
        "service_soak_fast" if args.fast else "service_soak"
    )
    init_process(log_file_name="soak_service.log")
    if args.tracemalloc:
        tracemalloc.start(1)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{args.db}{suffix}").unlink(missing_ok=True)
    production_fps = load_cameras_config().get(args.camera).processing_fps
    update: dict[str, object] = {"database": str(args.db), "resume": False}
    if args.fast:
        update |= {
            "health_interval_s": 1.0,
            "metrics_interval_s": 10.0,
            "check_interval_s": 10.0,
            "min_fps_ratio": 0.0,  # the rate is the test's choice, not a fault
        }
    config = load_service_config().model_copy(update=update)
    service = build_service(
        args.camera, config, processing_fps=args.fast_fps if args.fast else None
    )
    samples: list[dict[str, Any]] = []
    checks_seen: dict[str, str] = {}
    snap_warm: tracemalloc.Snapshot | None = None
    started = time.monotonic()
    service.start()
    viewer = None if args.no_viewer else Viewer(service)
    if viewer is not None:
        viewer.start()
    try:
        while time.monotonic() - started < args.minutes * 60:
            time.sleep(args.sample_s)
            h = service.health()
            mem = h["memory_mb"]
            t_s = round(time.monotonic() - started, 1)
            samples.append({
                "t_s": t_s,
                "fps": h["processing_fps"],
                "frames": h["frames_processed"],
                "rendered": h["live_frames"]["rendered"],
                "private_mb": mem["private"],
                "rss_mb": mem["rss"],
                "gpu_reserved_mb": mem.get("gpu_reserved"),
                "gpu_allocated_mb": mem.get("gpu_allocated"),
                "traced_mb": round(tracemalloc.get_traced_memory()[0] / 2**20, 1)
                if args.tracemalloc else None,
                "detect_p50": h["ms"]["detect_p50"],
                "cycle_p95": h["ms"]["cycle_p95"],
                "frame_age_p95": h["ms"]["frame_age_p95"],
                "render_p50": h["ms"]["render_p50"],
                "pending": (h["database"] or {}).get("pending"),
                "status": h["status"],
            })  # fmt: skip
            if args.tracemalloc and snap_warm is None and t_s >= args.warmup_min * 60:
                snap_warm = tracemalloc.take_snapshot()
            for c in h["checks"]:
                checks_seen.setdefault(c["detail"].split(" (")[0], c["severity"])
            print(
                f"{t_s:>7.0f} s  fps {h['processing_fps']}  frames {h['frames_processed']}  "
                f"rendered {h['live_frames']['rendered']}  private {mem['private']} MB  "
                f"rss {mem['rss']} MB  gpu {mem.get('gpu_reserved')} MB  "
                f"pending {samples[-1]['pending']}  {h['status']}",
                flush=True,
            )
    finally:
        if viewer is not None:
            viewer.stop.set()
            viewer.join(5)
        final_health = service.health()
        snap_end = tracemalloc.take_snapshot() if args.tracemalloc else None
        t0 = time.monotonic()
        report = service.stop()
        stop_s = time.monotonic() - t0
    elapsed = time.monotonic() - started - stop_s
    post = [s for s in samples if s["t_s"] >= args.warmup_min * 60]
    frames_per_hour = production_fps * 3600  # one production hour of frames

    def trend(key: str) -> dict[str, float | None]:
        rows = [s for s in post if s[key] is not None]
        if len(rows) != len(post) or not rows:
            return {"slope_mb_per_h": None, "growth_mb": None}
        per_frame = slope([s["frames"] for s in rows], [s[key] for s in rows])
        per_second = slope([s["t_s"] for s in rows], [s[key] for s in rows])
        return {
            "slope_mb_per_h": None if per_frame is None else round(per_frame * frames_per_hour, 2),
            "wall_slope_mb_per_h": None if per_second is None else round(per_second * 3600, 2),
            "growth_mb": round(rows[-1][key] - rows[0][key], 1),
            "first_mb": rows[0][key],
            "last_mb": rows[-1][key],
            "min_mb": min(s[key] for s in rows),
            "max_mb": max(s[key] for s in rows),
        }

    private, rss, gpu = trend("private_mb"), trend("rss_mb"), trend("gpu_reserved_mb")
    traced = trend("traced_mb") if args.tracemalloc else None
    target = final_health["target_fps"]
    expected = (args.minutes * 60) * target
    frames_after_warmup = post[-1]["frames"] - post[0]["frames"] if len(post) > 1 else 0
    fps_values = [s["fps"] for s in post if s["fps"] is not None]
    repo = Repository.open(args.db)
    consistency = check_consistency(repo).as_dict()
    db_rows = {
        k: repo.conn.execute(f"SELECT COUNT(*) FROM {k}").fetchone()[0]  # noqa: S608
        for k in (
            "occupancy_events",
            "count_events",
            "occupancy_sessions",
            "camera_health",
            "hourly_metrics",
            "state_snapshots",
        )
    }
    repo.close()

    def within(m: dict[str, float | None]) -> bool:
        s, g = m["slope_mb_per_h"], m["growth_mb"]
        return s is not None and g is not None and s <= args.max_slope and g <= args.max_growth

    live = final_health["live_frames"]
    # live picture: pictures the viewer received per second over the whole run
    pictures_per_s = None if viewer is None else round(len(viewer.times) / elapsed, 2)
    picture_age_p95 = None if viewer is None or not viewer.ages else pct(viewer.ages, 95)
    criteria = {
        "throughput": None if args.fast else final_health["frames_processed"] >= 0.9 * expected,
        "no_memory_trend": within(private),
        "no_gpu_trend": within(gpu) if gpu["growth_mb"] is not None else None,
        "no_frame_errors": final_health["errors"] == 0,
        "no_live_frame_errors": live["errors"] == 0,
        "live_picture_kept_up": None  # >= 80 % of the processing rate reached the viewer
        if pictures_per_s is None or args.fast
        else pictures_per_s >= 0.8 * production_fps,
        "no_db_failures": report is not None and report.failures == 0,
        "backlog_bounded": max((s["pending"] or 0) for s in samples) < config.max_backlog
        if samples
        else False,
        "graceful_stop": stop_s < config.shutdown_timeout_s,
        "history_consistent": bool(consistency["ok"]),
    }
    result = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "camera": args.camera,
        "mode": "fast" if args.fast else "normal",
        "minutes": args.minutes,
        "run_s": round(elapsed, 1),
        "passed": all(v is not False for v in criteria.values()),
        "criteria": criteria,
        "live_pictures_per_s": pictures_per_s,
        "live_picture_age_p95_ms": picture_age_p95,
        "frames_processed": final_health["frames_processed"],
        "expected_frames": None if args.fast else round(expected),
        "production_fps": production_fps,
        "production_hours_after_warmup": round(frames_after_warmup / frames_per_hour, 2),
        "fps_after_warmup": {
            "mean": round(statistics.fmean(fps_values), 2) if fps_values else None,
            "min": min(fps_values) if fps_values else None,
        },
        "live_frames": live,
        "private": private,
        "rss": rss,
        "gpu_reserved": gpu,
        "traced_python": traced,
        "tracemalloc_top_growth": top_growth(snap_warm, snap_end)
        if snap_warm is not None and snap_end is not None
        else None,
        "ms_final": final_health["ms"],
        "max_pending": max((s["pending"] or 0) for s in samples) if samples else None,
        "checks_seen": checks_seen,
        "stop_s": round(stop_s, 2),
        "finish": report.as_dict() if report else None,
        "consistency": consistency,
        "db_rows": db_rows,
        "db_mb": round(args.db.stat().st_size / 2**20, 2),
        "samples": samples,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    lines = [
        f"# Service soak test ({args.camera}, {args.minutes:g} min, {result['mode']})",
        "",
        f"**{'PASSED' if result['passed'] else 'FAILED'}** — {result['generated_at']}",
        "",
        "| Criterion | Result |",
        "|---|---|",
        *(f"| {k} | {v} |" for k, v in criteria.items()),
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Frames processed / expected | {result['frames_processed']} / "
        f"{result['expected_frames'] or '-'} |",
        f"| Live pictures to the viewer per s / age p95 ms | "
        f"{result['live_pictures_per_s'] or '-'} / {result['live_picture_age_p95_ms'] or '-'} |",
        f"| Production hours of frames after warm-up | "
        f"{result['production_hours_after_warmup']} (at {production_fps:g} FPS) |",
        f"| FPS after warm-up (mean / min) | {result['fps_after_warmup']} |",
        f"| Live frames | {live} |",
        f"| Private memory after warm-up (leak criterion) | {private} |",
        f"| RSS / working set after warm-up (information only) | {rss} |",
        f"| GPU reserved after warm-up | {gpu} |",
        f"| Python allocations (tracemalloc) | {traced or '-'} |",
        f"| Final latencies (ms) | {final_health['ms']} |",
        f"| Max database backlog | {result['max_pending']} |",
        f"| Checks raised during the run | {checks_seen or 'none'} |",
        f"| Graceful stop | {result['stop_s']} s |",
        f"| Database rows / size | {db_rows} / {result['db_mb']} MB |",
        f"| History consistency | ok={consistency['ok']}, errors {consistency['errors']}, "
        f"warnings {consistency['warnings']} |",
    ]
    if result["tracemalloc_top_growth"]:
        lines += ["", "| Python allocation growth (top) | KB | Count |", "|---|---|---|"]
        lines += [
            f"| {g['where']} | {g['growth_kb']} | {g['count_diff']} |"
            for g in result["tracemalloc_top_growth"][:15]
        ]
    out_path.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(errors="replace")  # type: ignore[union-attr]
    print("\n".join(lines))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
