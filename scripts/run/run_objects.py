"""Module 2.9 — run the COCO object detector on a video and log every detection.

The log (``data/processed/objects/<clip>/objects.jsonl``) holds all classes at the
model's low confidence (``config/models.json`` → ``objects``), so tabletop analysis
can be tuned offline on CPU. A summary of detections per class is printed and saved.

Usage (GPU):
    python scripts/run/run_objects.py --video data/raw/public_mixkit/mixkit_4385-1080.mp4 --stride 8
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from pathlib import Path

from restaurant_ai.camera.offline import iter_video_frames
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.objects_log import ObjectLogWriter, ObjectRecord
from restaurant_ai.detection.yolo import YoloDetector

logger = logging.getLogger("run_objects")


def main() -> int:
    parser = argparse.ArgumentParser(description="Object detection log for tabletop analysis")
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--stride", type=int, default=1, help="Process every N-th frame")
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args()
    init_process(log_file_name="run_objects.log")
    spec = load_models_config().objects
    if spec is None:
        parser.error("config/models.json has no 'objects' model")
    out_dir: Path = args.out_dir or data_dir() / "processed" / "objects" / args.video.stem
    detector = YoloDetector(spec)
    detector.warmup()
    per_class: Counter[str] = Counter()
    frames = iter_video_frames(args.video, stride=args.stride)
    processed = 0
    try:
        with ObjectLogWriter(out_dir / "objects.jsonl") as log:
            for frame in frames:
                result = detector.predict(frame.image)
                log.write(ObjectRecord.from_result(frame.sequence, frame.timestamp, result))
                per_class.update(d.class_name for d in result.detections)
                processed += 1
    finally:
        close = getattr(frames, "close", None)
        if close is not None:
            close()
        detector.close()
    summary = {
        "source": str(args.video),
        "model": spec.name,
        "frames": processed,
        "stride": args.stride,
        "detections_per_class": dict(per_class.most_common()),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    logger.info("Summary: %s", json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
