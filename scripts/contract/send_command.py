"""Module 3.10 — send a command to a pipeline through the reference server (testing).

    python scripts/contract/serve_reference.py --port 8100          # terminal 1
    # config/bridge.json: enabled true, server_url http://127.0.0.1:8100;
    # .env: RAI_SERVER_KEY=reference-key; then python main.py         # terminal 2
    python scripts/contract/send_command.py --name status             # terminal 3
    python scripts/contract/send_command.py --name reference_picture --camera ipcam --out ref.jpg
    python scripts/contract/send_command.py --name set_layout_override --camera ipcam \
        --layout config/layouts/cam01.json
    python scripts/contract/send_command.py --summary                 # what has arrived

Stands in for the ASP.NET Core server's editor and operations screens until those
exist. A picture is saved to ``--out`` (faces are blurred by the pipeline).
"""

from __future__ import annotations

import argparse
import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from restaurant_ai.contract.v1 import Command


def main() -> int:
    parser = argparse.ArgumentParser(description="Send a command via the reference server")
    parser.add_argument("--server", default="http://127.0.0.1:8100")
    parser.add_argument("--pipeline-id", default="restaurant-01")
    parser.add_argument(
        "--name",
        help="status, set_layout_override, clear_layout_override, "
        "reset_auto_layout, reference_picture, start_camera, stop_camera, camera_sources",
    )
    parser.add_argument("--camera")
    parser.add_argument("--layout", type=Path, help="layout file for set_layout_override")
    parser.add_argument("--out", type=Path, help="where to save a reference picture")
    parser.add_argument("--summary", action="store_true", help="show what the server received")
    args = parser.parse_args()
    base = args.server.rstrip("/")
    if args.summary:
        data = httpx.get(f"{base}/reference/{args.pipeline_id}", timeout=10).json()
        live = data.pop("live")
        print(json.dumps(data, indent=2))
        if live:
            for cam in live["cameras"]:
                tables = ", ".join(f"{t['table']}:{t['state']}" for t in cam["tables"])
                print(
                    f"{cam['camera_id']}: {cam['status']}, layout {cam['layout_source']} "
                    f"{(cam['layout_hash'] or '')[:12]}, tables: {tables or '-'}"
                )
        return 0
    if not args.name:
        parser.error("--name or --summary is required")
    command_args: dict[str, Any] = {}
    if args.layout is not None:
        command_args["layout"] = json.loads(args.layout.read_text(encoding="utf-8"))
        command_args["layout"]["camera_id"] = args.camera
    now = datetime.now(UTC)
    command = Command(
        command_id=str(uuid.uuid4()),
        name=args.name,
        camera_id=args.camera,
        args=command_args,
        issued_at=now,
        expires_at=now + timedelta(minutes=1),
    )
    r = httpx.post(
        f"{base}/reference/{args.pipeline_id}/command",
        content=command.model_dump_json(),
        timeout=90,
        headers={"Content-Type": "application/json"},
    )
    result = r.json()
    picture = (
        (result.get("result") or {}).pop("jpeg_base64", None) if isinstance(result, dict) else None
    )
    print(json.dumps(result, indent=2))
    if picture and args.out:
        args.out.write_bytes(base64.b64decode(picture))
        print(f"picture saved to {args.out} (faces blurred)")
    return 0 if r.status_code == 200 and result.get("status") == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
