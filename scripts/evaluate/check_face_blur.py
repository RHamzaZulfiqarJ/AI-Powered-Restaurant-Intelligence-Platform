"""Module 1.4 — verify face anonymisation.

For sampled frames of each clip, every anonymisation configuration is checked by
a YuNet face detector at two thresholds (full resolution):

* checker @ 0.6 — normal sensitivity
* checker @ 0.3 — high sensitivity (also counts low-confidence / false faces)

Both checkers are also run on the *original* frames, giving the baseline.
Configurations: pose head regions of counted people, plus low-confidence person
candidates (``+cand``, threshold from ``config/privacy.json``), plus YuNet faces
(``+face``). The last row per clip is the configured production setting.

Note: ``pose`` configurations are checked by an independent model family; ``+face``
configurations use YuNet for blurring too, so their check is not independent —
sample sheets are saved for visual inspection.

``--display-width W`` (Module 4.1) adds three rows checked on the published picture
(W wide, scaled back to full size so the checker sees faces as large as in the
baseline): the original at that size, the configured filter applied at full size and
then shrunk (before 4.1), and the filter applied after shrinking (4.1).

Usage:
    python scripts/evaluate/check_face_blur.py --clips data/raw/public_mixkit/*.mp4 --frames 30
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from restaurant_ai.annotation import BlurMethod, PrivacyFilter, YuNetFaceDetector, annotate
from restaurant_ai.annotation.config import load_privacy_config
from restaurant_ai.core.bootstrap import init_process
from restaurant_ai.core.paths import data_dir
from restaurant_ai.detection.config import load_models_config
from restaurant_ai.detection.types import DetectionResult
from restaurant_ai.detection.yolo import YoloDetector
from restaurant_ai.evaluation.frames import SampledFrame, sample_frames
from restaurant_ai.pipeline.render import scale_detection

logger = logging.getLogger("check_face_blur")
CHECKER_THRESHOLDS = (0.6, 0.3)


def build_filters(candidate_conf: float) -> dict[str, tuple[PrivacyFilter, bool]]:
    """name -> (filter, include low-confidence candidates)."""
    pose = PrivacyFilter(BlurMethod.PIXELATE)
    face = PrivacyFilter(BlurMethod.PIXELATE, YuNetFaceDetector(score_threshold=0.6))
    return {
        "pose": (pose, False),
        f"pose+cand>={candidate_conf}": (pose, True),
        "pose+face": (face, False),
        f"pose+cand>={candidate_conf}+face (configured)": (face, True),
    }


def shrink(image: np.ndarray, width: int) -> np.ndarray:
    scale = width / image.shape[1]
    return np.asarray(
        cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
    )


def as_published(image: np.ndarray, full: tuple[int, int]) -> np.ndarray:
    """A display-size picture scaled back to the camera size for the checker."""
    return np.asarray(cv2.resize(image, full, interpolation=cv2.INTER_LINEAR), np.uint8)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify face anonymisation")
    parser.add_argument("--clips", nargs="+", type=Path, required=True)
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--out", type=Path, default=Path("reports/benchmarks/face_blur_check"))
    parser.add_argument(
        "--display-width", type=int, default=None, help="Also check the published size (4.1)"
    )
    args = parser.parse_args()

    init_process(log_file_name="check_face_blur.log")
    candidate_conf = load_privacy_config().candidate_conf or 0.05
    detector = YoloDetector(load_models_config().people, candidate_conf=candidate_conf)
    checkers = {t: YuNetFaceDetector(score_threshold=t) for t in CHECKER_THRESHOLDS}
    filters = build_filters(candidate_conf)
    sample_dir = data_dir() / "processed" / "privacy_check"  # git-ignored
    sample_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, object]] = []
    for clip in args.clips:
        sampled = sample_frames(clip, args.frames)
        results = [detector.predict(f.image) for f in sampled]
        people = sum(len(r.people) for r in results)
        baseline = {t: sum(c.count(f.image) for f in sampled) for t, c in checkers.items()}
        rows.append(
            {"clip": clip.stem, "config": "original (no blur)", "people": people,
             **{f"faces@{t}": baseline[t] for t in CHECKER_THRESHOLDS}, "ms": 0.0}
        )  # fmt: skip
        for name, (privacy, with_candidates) in filters.items():
            found = dict.fromkeys(CHECKER_THRESHOLDS, 0)
            elapsed: list[float] = []
            sheet = []
            for i, (frame, result) in enumerate(zip(sampled, results, strict=True)):
                start = time.perf_counter()
                targets = result.people_to_anonymise if with_candidates else result.people
                out = annotate(frame.image, result.people, privacy=privacy, anonymise=targets)
                elapsed.append((time.perf_counter() - start) * 1000)
                for t, checker in checkers.items():
                    found[t] += checker.count(out)
                if name.endswith("(configured)") and i % max(1, len(sampled) // 4) == 0:
                    sheet.append(cv2.resize(out, (960, 540)))
            row = {
                "clip": clip.stem,
                "config": name,
                "people": people,
                **{f"faces@{t}": found[t] for t in CHECKER_THRESHOLDS},
                "ms": round(float(np.mean(elapsed)), 1),
            }
            rows.append(row)
            logger.info("%s", row)
            if sheet:
                grid = np.vstack([np.hstack(sheet[j : j + 2]) for j in range(0, len(sheet) - 1, 2)])
                cv2.imwrite(str(sample_dir / f"{clip.stem}_configured.jpg"), grid)
        if args.display_width is not None:
            rows += display_rows(args.display_width, clip.stem, sampled, results, people,
                                 filters, checkers)  # fmt: skip

    report: dict[str, object] = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "frames_per_clip": args.frames,
        "checker": "YuNet 2023mar at full resolution, thresholds 0.6 and 0.3",
        "sample_sheets": str(sample_dir),
        "results": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Face anonymisation check\n",
        f"- {args.frames} sampled frames per clip; checker: {report['checker']}",
        "- Values = faces the checker still finds (sum over frames). 'original' = baseline.\n",
        "| Clip | Configuration | People detected | Faces @0.6 | Faces @0.3 | Anonymise ms/frame |",
        "|---|---|---|---|---|---|",
        *(
            f"| {r['clip']} | {r['config']} | {r['people']} | {r['faces@0.6']} | {r['faces@0.3']} "
            f"| {r['ms']} |"
            for r in rows
        ),
    ]
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


def display_rows(
    width: int,
    clip: str,
    sampled: Sequence[SampledFrame],
    results: Sequence[DetectionResult],
    people: int,
    filters: dict[str, tuple[PrivacyFilter, bool]],
    checkers: dict[float, YuNetFaceDetector],
) -> list[dict[str, object]]:
    """The three published-size rows (see the module docstring)."""
    privacy = next(p for name, (p, _) in filters.items() if name.endswith("(configured)"))
    variants = ("original", "configured, blurred then shrunk", "configured, shrunk then blurred")
    found = {v: dict.fromkeys(CHECKER_THRESHOLDS, 0) for v in variants}
    elapsed: dict[str, list[float]] = {v: [] for v in variants}
    for frame, result in zip(sampled, results, strict=True):
        full = (frame.image.shape[1], frame.image.shape[0])
        scale = width / full[0]
        targets = result.people_to_anonymise
        start = time.perf_counter()
        before = shrink(annotate(frame.image, result.people, privacy=privacy, anonymise=targets),
                        width)  # fmt: skip
        elapsed[variants[1]].append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        small = shrink(frame.image, width)
        after = annotate(
            small, [scale_detection(p, scale) for p in result.people], privacy=privacy,
            anonymise=[scale_detection(p, scale) for p in targets],
        )  # fmt: skip
        elapsed[variants[2]].append((time.perf_counter() - start) * 1000)
        for variant, image in zip(variants, (small, before, after), strict=True):
            published = as_published(image, full)
            for t, checker in checkers.items():
                found[variant][t] += checker.count(published)
    return [
        {"clip": clip, "config": f"{v} @ {width} wide", "people": people,
         **{f"faces@{t}": found[v][t] for t in CHECKER_THRESHOLDS},
         "ms": round(float(np.mean(elapsed[v])), 1) if elapsed[v] else 0.0}
        for v in variants
    ]  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
