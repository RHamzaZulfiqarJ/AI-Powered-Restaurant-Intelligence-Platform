"""Module 3.16 — the system benchmark's summary (scripts/measure/benchmark_system.py).

The sampling needs the running system (you run it); its summary and report are checked here.
"""

from __future__ import annotations

import importlib.util
from types import ModuleType

import pytest

from restaurant_ai.core.paths import project_root


def load() -> ModuleType:
    path = project_root() / "scripts" / "measure" / "benchmark_system.py"
    spec = importlib.util.spec_from_file_location("benchmark_system", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_each_metric_is_summarised_over_the_samples_that_have_it() -> None:
    bench = load()
    samples = [{"a": float(v)} for v in range(1, 101)] + [{"b": 7.0}]
    summary = bench.summarise(samples)
    assert summary["a"]["count"] == 100
    assert summary["a"]["median"] == pytest.approx(50.5)
    assert summary["a"]["p95"] == pytest.approx(95.0, abs=1)
    assert summary["a"]["max"] == 100 and summary["a"]["mean"] == pytest.approx(50.5)
    assert summary["b"] == {"count": 1.0, "median": 7.0, "p95": 7.0, "max": 7.0, "mean": 7.0}


def test_the_report_lists_every_metric_and_the_comparison() -> None:
    bench = load()
    result = {
        "started": "2026-12-11T10:00:00+00:00", "minutes": 15, "interval_s": 2.0, "samples": 450,
        "machine": "test", "server": "http://localhost:5100", "pipeline_api": "http://localhost:8000",
        "metrics": bench.summarise([{"pipeline.cam01.processing_fps": 3.0}]),
        "comparison": "Everything in the pipeline's history is on the server, in its latest form.",
    }  # fmt: skip
    text = bench.markdown(result)
    assert "| `pipeline.cam01.processing_fps` | 3.00 | 3.00 | 3.00 | 1 |" in text
    assert "Everything in the pipeline's history is on the server" in text
