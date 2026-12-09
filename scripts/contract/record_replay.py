"""Module 3.8 — make a contract recording from the stock clip. CPU only, no models.

    python scripts/contract/record_replay.py [--loops 12] [--empty-every 3]

Replays the saved detections of the stock clip (``data/processed/``) through the
engine with an automatic layout and a history database, then converts what the
engine produced into the messages a pipeline sends (``contract/recording.py``).
The clip is looped (timers x``--scale``); every ``--empty-every``-th loop has no
people, so guests leave, tables empty and sessions end. Camera health is generated.

Writes ``contracts/recordings/<name>.jsonl`` (metadata only, no pictures), for
``scripts/contract/simulate_pipeline.py``.
"""

from __future__ import annotations

import argparse
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2

from restaurant_ai.camera import offline
from restaurant_ai.camera.config import CameraConfig, FileSourceConfig
from restaurant_ai.camera.types import Frame, Image
from restaurant_ai.contract.recording import build_recording, dumps, summary
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir, project_root
from restaurant_ai.core.venue import load_venue_settings
from restaurant_ai.detection.objects_log import read_object_log
from restaurant_ai.detection.records import read_detection_log
from restaurant_ai.detection.types import DetectionResult, InferenceTiming
from restaurant_ai.layout_discovery import load_auto_layout_config
from restaurant_ai.pipeline.engine import CameraEngine

CLIP = "mixkit_4385-1080"
PEOPLE = Path("database_runs") / CLIP / "detections.jsonl"
OBJECTS = Path("objects") / CLIP / "objects.jsonl"
T0 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class Logged:
    """Replays recorded detections by frame index; ``empty`` hides all of them."""

    def __init__(self, records: dict[int, DetectionResult]) -> None:
        self.records, self.current, self.empty, self.name = records, 0, False, "logged"

    def predict(self, image: Image) -> DetectionResult:
        h, w = image.shape[:2]
        earlier = [i for i in self.records if i <= self.current]
        hit = None if self.empty or not earlier else self.records[max(earlier)]
        if hit is None:
            return DetectionResult((), w, h, InferenceTiming(0, 0, 0), "logged")
        return hit


def frames(video: Path, stride: int, loops: int) -> Iterator[tuple[int, Frame]]:
    capture = cv2.VideoCapture(str(video))
    fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    duration = timedelta(seconds=count / fps)
    for loop in range(loops):
        for f in offline.iter_video_frames(video, start_time=T0 + loop * duration, stride=stride):
            yield loop, f


def main() -> int:
    parser = argparse.ArgumentParser(description="Contract recording from the stock clip (CPU)")
    parser.add_argument("--loops", type=int, default=12)
    parser.add_argument("--empty-every", type=int, default=3, help="every n-th loop has no people")
    parser.add_argument("--scale", type=float, default=0.1, help="timer scale")
    parser.add_argument("--name", default="stock_4385")
    args = parser.parse_args()
    init_process(log_file_name="record_replay.log")

    processed = data_dir() / "processed"
    objects = read_object_log(processed / OBJECTS)
    stride = objects[1].frame_index - objects[0].frame_index
    video = data_dir() / "raw" / "public_mixkit" / f"{CLIP}.mp4"
    people, obj = Logged({}), Logged({})
    auto = load_auto_layout_config().model_copy(update={"object_interval_s": 0.0})
    camera = CameraConfig(
        camera_id="cam01",
        branch_id="b1",
        name="Stock clip (recorded)",
        source=FileSourceConfig(path=f"data/raw/public_mixkit/{CLIP}.mp4"),
        processing_fps=3.0,
    )
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "history.sqlite"
        engine = CameraEngine(
            "cam01", 3.0, None, people, obj, timer_scale=args.scale, auto_layout=auto, db_path=db
        )
        outputs = []
        for loop, f in frames(video, stride, args.loops):
            h, w = f.image.shape[:2]
            if not people.records:
                people.records = {
                    r.frame_index: DetectionResult(
                        tuple(p.to_detection() for p in r.people),
                        w,
                        h,
                        InferenceTiming(0, r.inference_ms, 0),
                        r.model,
                    )
                    for r in read_detection_log(processed / PEOPLE)
                }
                obj.records = {
                    r.frame_index: DetectionResult(
                        r.objects, w, h, InferenceTiming(0, 1, 0), r.model
                    )
                    for r in objects
                }
            people.current = obj.current = f.sequence
            people.empty = args.empty_every > 0 and loop % args.empty_every == args.empty_every - 1
            outputs.append((engine.process(f), engine.layout))
        engine.finish()
        recording = build_recording(
            args.name,
            f"{CLIP} saved detections, {args.loops} loops, every {args.empty_every}. loop "
            f"without people, timers x{args.scale:g}, automatic layout",
            camera,
            load_venue_settings().timezone,
            outputs,
            db,
            notes="Public stock footage replayed on the CPU; camera health is generated; "
            "no pictures. Times are compressed: timers run 10x faster than in service.",
        )
    out = project_root() / "contracts" / "recordings" / f"{args.name}.jsonl"
    recording.save(out)
    print(dumps(summary(recording)))
    print(f"-> {out.relative_to(project_root()).as_posix()} ({out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
