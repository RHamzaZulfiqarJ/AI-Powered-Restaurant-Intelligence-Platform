"""Module 3.2 — run the pipeline service for configured cameras until stopped.

Starts one service per camera (``config/cameras.json``; default: all enabled), prints
a one-line health summary every ``--report-s`` seconds and stops gracefully on
Ctrl+C (or after ``--seconds``): final snapshot, end of run, metrics and consistency
checks are written before the models are released. A later start resumes from the
database (``config/service.json``).

Usage:
    python scripts/run/run_service.py                      # all enabled cameras
    python scripts/run/run_service.py --camera cam01 --seconds 600
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
import time
from pathlib import Path
from typing import Any

from restaurant_ai.camera.catalog import CameraSelectionError, select_cameras, source_problems
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.pipeline.config import load_service_config
from restaurant_ai.pipeline.factory import build_service
from restaurant_ai.pipeline.service import CameraService

logger = logging.getLogger("run_service")


def one_line(h: dict[str, Any]) -> str:
    ms, mem, db = h["ms"], h["memory_mb"], h["database"] or {}
    return (
        f"{h['camera']} {h['status']} | camera {h['camera_status']} | "
        f"{h['processing_fps']} / {h['target_fps']:g} FPS | frames {h['frames_processed']} | "
        f"detect p50 {ms['detect_p50']} ms, cycle p95 {ms['cycle_p95']} ms | "
        f"private {mem['private']} MB, RSS {mem['rss']} MB, "
        f"GPU {mem.get('gpu_reserved', '-')} MB | "
        f"db pending {db.get('pending', '-')}, failures {db.get('failures', '-')} | "
        f"checks {[c['detail'] for c in h['checks']] or 'ok'}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Pipeline runtime service")
    parser.add_argument("--camera", action="append", help="Camera id (repeatable)")
    parser.add_argument("--seconds", type=float, help="Stop after this long (default: never)")
    parser.add_argument("--report-s", type=float, default=30.0)
    parser.add_argument("--db", type=Path, help="Override the database path")
    parser.add_argument("--fresh", action="store_true", help="Do not resume from a snapshot")
    parser.add_argument("--timer-scale", type=float, default=1.0, help="Tests and demos only")
    args = parser.parse_args()
    init_process(log_file_name="run_service.log")
    config = load_service_config()
    update: dict[str, object] = {}
    if args.db:
        update["database"] = str(args.db)
    if args.fresh:
        update["resume"] = False
    config = config.model_copy(update=update)
    try:
        ids = select_cameras(load_cameras_config(), args.camera)
    except CameraSelectionError as exc:
        parser.error(str(exc))
    problems = source_problems(load_cameras_config(), ids)
    if problems:
        parser.error("; ".join(problems))
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    if hasattr(signal, "SIGBREAK"):  # Windows Ctrl+Break / service stop
        signal.signal(signal.SIGBREAK, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    services: list[CameraService] = []
    try:
        for camera_id in ids:
            services.append(build_service(camera_id, config, timer_scale=args.timer_scale))
        for s in services:
            s.start()
        logger.info("Running %s; Ctrl+C to stop", ", ".join(ids))
        deadline = time.monotonic() + args.seconds if args.seconds else None
        next_report = time.monotonic() + args.report_s
        while not stop.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                break
            if all(s.wait(0) for s in services):
                logger.info("All sources ended")
                break
            if time.monotonic() >= next_report:
                next_report += args.report_s
                for s in services:
                    logger.info(one_line(s.health()))
            stop.wait(0.5)
    finally:
        logger.info("Stopping")
        for s in services:
            t0 = time.monotonic()
            report = s.stop()
            logger.info(
                "%s stopped in %.1f s: %s",
                s.camera_id,
                time.monotonic() - t0,
                json.dumps(report.as_dict() if report else None),
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
