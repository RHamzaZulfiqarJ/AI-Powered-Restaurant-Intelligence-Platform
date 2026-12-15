"""Module 4.1 — stage timings for the processing-rate work.

A real ``CameraService`` on a synthetic looping video with a fake detector (no GPU):
each processed frame reports its stages, the service reports p50 / p95 / max per stage
(frame loop and live pictures, with a viewer), the camera reader its read time, and
``reset_timings`` forgets them. The profile script's report is checked on a sample row.
"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from typing import Any

from tests.unit.test_commands import make_service, wait_for

ROOT = Path(__file__).parents[2]


def test_the_service_reports_every_stage(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    token = service.frames.open_viewer(5)  # a viewer: live pictures are drawn
    try:
        after = -1
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            frame = service.frames.latest(after, 1.0, viewer=token)
            if frame is not None:
                after = frame.sequence
            stages = service.health()["stages"]
            if {"detect", "track", "tables", "render.privacy", "render.encode"} <= set(stages):
                break
        h = service.health()
    finally:
        service.stop()
    stages = h["stages"]
    for name in ("detect", "dedup", "track", "view", "discovery", "tables", "record", "count"):
        assert name in stages, name
        assert stages[name]["n"] >= 1 and stages[name]["p50"] >= 0
        assert stages[name]["p50"] <= stages[name]["p95"] <= stages[name]["max"]
    for name in ("render.privacy", "render.draw", "render.resize", "render.encode"):
        assert name in stages, name
    assert stages["view"]["n"] <= stages["detect"]["n"]  # the view is checked once a second
    assert h["camera_read_ms"]["p50"] is not None and h["camera_read_ms"]["p50"] >= 0


def test_reset_forgets_the_timings(tmp_path: Path) -> None:
    service = make_service(tmp_path)
    try:
        wait_for(lambda: "detect" in service.health()["stages"])
        service.reset_timings()
        h = service.health()
        assert h["ms"]["cycle_p95"] is None or h["stages"].get("detect", {"n": 0})["n"] <= 2
    finally:
        service.stop()


def test_the_profile_report() -> None:
    spec = importlib.util.spec_from_file_location(
        "profile_fps", ROOT / "scripts" / "measure" / "profile_fps.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.parse_rates("3, 10,max") == [3.0, 10.0, 60.0]
    row: dict[str, Any] = {
        "target_fps": 60.0, "reached_fps": 14.2, "frames": 852, "camera_fps": 24.0,
        "camera_read_ms": {"p50": 4.1, "p95": 7.9}, "cycle_p95": 80.0, "frame_age_p95": 95.0,
        "stages": {"detect": {"p50": 30.0, "p95": 40.0, "max": 55.0, "n": 600}},
        "video_fps": 9.5, "video_age_p50": 120.0, "video_age_p95": 160.0, "render_skipped": 3,
        "cpu_machine_pct": 21.5, "cpu_cores_busy": 3.4, "gpu_busy_mean": 55.0,
        "gpu_busy_max": 80.0, "gpu_mem_mb_max": 2100.0, "gpu_error": None,
        "private_mb": 4000.0, "errors": 0,
    }  # fmt: skip
    meta = {"label": "t", "camera": "cam01", "auto_layout": True, "seconds": 60, "warmup": 15,
            "started": "now", "cpu": 16, "gpu": "RTX"}  # fmt: skip
    text = module.report(meta, [row])
    assert "| max | 14.2 | 80.0 |" in text
    assert "30 / 40 (n 600)" in text and "| - |" not in text.split("## Frame")[0]
    assert "automatic layout" in text
