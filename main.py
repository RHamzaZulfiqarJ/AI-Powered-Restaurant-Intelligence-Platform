"""Start the restaurant system: camera pipeline + REST API (plan §15, Module 3.3).

    python main.py                       # the cameras enabled in config/cameras.json
    python main.py --camera webcam       # choose cameras by id (repeatable)
    python main.py --list-cameras        # what is configured
    python main.py --find-webcams        # which webcam device numbers work
    python main.py --port 8080 --no-pipeline
    python main.py --auto-layout         # discover tables even where a layout is drawn

Open http://127.0.0.1:8000/live to watch the cameras (faces blurred) and
http://127.0.0.1:8000/docs for the interactive API documentation. Ctrl+C stops
the API and then each camera service gracefully (final history writes first).
"""

from __future__ import annotations

import argparse
import sys
from types import FrameType

import uvicorn
from fastapi import FastAPI

from restaurant_ai.api import create_app
from restaurant_ai.api.app import end_live_streams
from restaurant_ai.api.config import load_api_config
from restaurant_ai.camera.catalog import (
    CameraSelectionError,
    describe_cameras,
    probe_webcams,
    select_cameras,
    source_problems,
    source_warnings,
)
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.core.bootstrap import init_process


class Server(uvicorn.Server):
    """Ends the live video streams as soon as shutdown begins, so Ctrl+C with a viewer
    open stops cleanly instead of waiting for (and then cancelling) the stream."""

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self.app = app

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        end_live_streams(self.app)
        super().handle_exit(sig, frame)


def main() -> int:
    parser = argparse.ArgumentParser(description="Restaurant pipeline and API")
    parser.add_argument("--host", help="Bind address (default from config/api.json)")
    parser.add_argument("--port", type=int, help="Port (default from config/api.json)")
    parser.add_argument(
        "--camera", action="append", help="Camera id to run (repeatable; see --list-cameras)"
    )
    parser.add_argument("--list-cameras", action="store_true", help="Show cameras and exit")
    parser.add_argument(
        "--find-webcams", action="store_true", help="Test webcam device numbers 0-5 and exit"
    )
    parser.add_argument(
        "--no-pipeline", action="store_true", help="Serve existing history only (no cameras)"
    )
    parser.add_argument(
        "--auto-layout",
        action="store_true",
        help="Ignore hand-drawn layouts: discover every camera's tables automatically",
    )
    args = parser.parse_args()
    if args.list_cameras:
        print(describe_cameras(load_cameras_config()))
        return 0
    if args.find_webcams:
        found = probe_webcams()
        for w in found:
            print(f"webcam device #{w.index}: {w.width}x{w.height}")
        if not found:
            print(
                "No webcam delivered a frame "
                "(in use by another app, or blocked in Windows privacy settings?)"
            )
        print('Set the device in config/cameras.json, camera "webcam": "source": {"index": N}')
        return 0
    init_process(log_file_name="main.log")
    config = load_api_config()
    update: dict[str, object] = {}
    if args.host:
        update["host"] = args.host
    if args.port:
        update["port"] = args.port
    if args.camera:
        update["cameras"] = tuple(args.camera)
    if args.no_pipeline:
        update["start_pipeline"] = False
    if args.auto_layout:
        update["auto_layout_only"] = True
    config = config.model_copy(update=update)
    if config.start_pipeline:
        cameras = load_cameras_config()
        try:
            chosen = select_cameras(cameras, config.cameras)
            problems = source_problems(cameras, chosen)
            for warning in source_warnings(cameras, chosen):
                print(f"warning: {warning}", file=sys.stderr)
        except CameraSelectionError as exc:
            problems = [str(exc)]
        if problems:
            for problem in problems:
                print(f"error: {problem}", file=sys.stderr)
            return 2
    app = create_app(config=config)
    # Streams are ended at Ctrl+C (Server.handle_exit); the grace period is a backstop.
    # The cameras then stop (final history writes) in the application shutdown.
    server_config = uvicorn.Config(
        app, host=config.host, port=config.port, log_config=None, timeout_graceful_shutdown=5
    )
    Server(server_config, app).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
