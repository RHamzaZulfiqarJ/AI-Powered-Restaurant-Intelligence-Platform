"""Start the restaurant system: camera pipeline + REST API (plan §15, Module 3.3).

    python main.py                       # the cameras enabled in config/cameras.json
    python main.py --camera webcam       # choose cameras by id (repeatable)
    python main.py --list-cameras        # what is configured
    python main.py --find-webcams        # which webcam device numbers work
    python main.py --port 8080 --no-pipeline

Open http://127.0.0.1:8000/docs for the interactive API documentation. Ctrl+C stops
the API and then each camera service gracefully (final history writes first).
"""

from __future__ import annotations

import argparse
import sys

import uvicorn

from restaurant_ai.api import create_app
from restaurant_ai.api.config import load_api_config
from restaurant_ai.camera.catalog import (
    CameraSelectionError,
    describe_cameras,
    probe_webcams,
    select_cameras,
)
from restaurant_ai.camera.config import load_cameras_config
from restaurant_ai.core.bootstrap import init_process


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
    config = config.model_copy(update=update)
    if config.start_pipeline:
        try:
            select_cameras(load_cameras_config(), config.cameras)
        except CameraSelectionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    uvicorn.run(create_app(config=config), host=config.host, port=config.port, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
