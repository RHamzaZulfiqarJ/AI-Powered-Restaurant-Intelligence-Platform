"""Save a reference picture of a camera's view for drawing its table layout.

The system must be running with that camera (``python main.py --camera ipcam``).
Takes ``--frames`` clean snapshots one second apart (faces blurred, nothing drawn,
full resolution) and keeps, for every pixel, the median: people walking through the view
disappear, furniture stays. Best taken with nobody sitting at the tables.

    python scripts/layout/capture_reference.py --camera ipcam
    python scripts/layout/map_layout.py --image <printed path> --camera-id ipcam

The picture is saved under ``data/raw/references/`` (git-ignored). If the camera
moves, capture again and redraw: the layout is tied to the camera's view.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import httpx
import numpy as np

from restaurant_ai.core.paths import data_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Reference picture for map_layout.py")
    parser.add_argument("--camera", required=True, help="Camera id, e.g. ipcam")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--frames", type=int, default=7, help="Snapshots to combine (median)")
    parser.add_argument("--out", type=Path, help="Output file (default data/raw/references/)")
    args = parser.parse_args()
    url = f"{args.base_url}/stream/{args.camera}/snapshot.jpg?clean=true"  # nothing drawn
    images = []
    last_sequence = None
    for i in range(args.frames):
        try:
            response = httpx.get(url, timeout=15)
        except httpx.HTTPError as exc:
            print(f"error: cannot reach {args.base_url} ({exc}). Is main.py running?",
                  file=sys.stderr)  # fmt: skip
            return 2
        if response.status_code != 200:
            detail = response.json().get("error", {}).get("message", response.text[:200])
            print(f"error: {detail}", file=sys.stderr)
            return 2
        sequence = response.headers.get("x-frame-sequence")
        if sequence != last_sequence:
            image = cv2.imdecode(np.frombuffer(response.content, np.uint8), cv2.IMREAD_COLOR)
            if image is not None:
                images.append(image)
            last_sequence = sequence
        print(f"snapshot {i + 1}/{args.frames}", flush=True)
        if i + 1 < args.frames:
            time.sleep(1.0)
    if not images:
        print("error: no frame received", file=sys.stderr)
        return 2
    sizes = {img.shape for img in images}
    if len(sizes) > 1:
        print(f"error: the camera changed resolution during capture {sizes}", file=sys.stderr)
        return 2
    reference = np.median(np.stack(images), axis=0).astype(np.uint8)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = args.out or data_dir() / "raw" / "references" / f"{args.camera}_{stamp}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(out), reference, [cv2.IMWRITE_JPEG_QUALITY, 95]):
        print(f"error: could not write {out}", file=sys.stderr)
        return 2
    h, w = reference.shape[:2]
    print(f"\nSaved {out} ({w}x{h}, median of {len(images)} frames)")
    print("Next, draw the tables and seats on it:")
    print(f'  python scripts/layout/map_layout.py --image "{out}" --camera-id {args.camera}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
