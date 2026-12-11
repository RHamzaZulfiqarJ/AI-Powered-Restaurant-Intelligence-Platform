"""Module 3.16 — benchmark of the whole system while it runs (run by you: it measures a GPU run).

    # terminal 1: the server            terminal 2: the pipeline (e.g. a stock clip)
    cd server; dotnet run --project RestaurantServer
    & $py main.py --camera cam01
    # terminal 3: this, for 15 minutes
    & $py scripts/measure/benchmark_system.py --minutes 15

Every ``--interval`` seconds it samples:

* the pipeline's local API (``/api/metrics/performance``): processing rate, detection time,
  cycle time, frame age, process and GPU memory per camera; the bridge's backlog and link;
* the server (``/api/v1/live``, signed in as an admin): how old the live state it holds is;
* both processes (CPU, memory) and the GPU (``nvidia-smi``: load, memory).

At the end it compares the server's data with the pipeline's history
(``restaurant_ai.contract.reconcile``) and writes ``reports/benchmarks/system_benchmark.json``
and ``.md``. Password: ``RAI_SERVER_PASSWORD`` (``.env``) or asked for.
"""

from __future__ import annotations

import argparse
import getpass
import json
import platform
import shutil
import statistics
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psutil

from restaurant_ai.bridge.config import load_bridge_config
from restaurant_ai.contract.reconcile import (
    Comparison,
    compare,
    expected_messages,
    pending_changes,
    report,
    stored_messages,
)
from restaurant_ai.core.paths import project_root
from restaurant_ai.core.secrets import MissingSecretError, get_secret
from restaurant_ai.pipeline.config import load_service_config

Sample = dict[str, float]


# ------------------------------------------------------------------ sampling


def pipeline_metrics(client: httpx.Client) -> Sample:
    out: Sample = {}
    try:
        data = client.get("/api/metrics/performance", timeout=5).json()
    except (httpx.HTTPError, ValueError):
        return {"pipeline.api_ok": 0.0}
    out["pipeline.api_ok"] = 1.0
    for cam, h in (data.get("cameras") or {}).items():
        ms = h.get("ms") or {}
        memory = h.get("memory_mb") or {}
        for name, value in {
            "processing_fps": h.get("processing_fps"),
            "detect_p50_ms": ms.get("detect_p50"),
            "cycle_p95_ms": ms.get("cycle_p95"),
            "frame_age_p95_ms": ms.get("frame_age_p95"),
            "rss_mb": memory.get("rss"),
            "gpu_reserved_mb": memory.get("gpu_reserved"),
        }.items():
            if isinstance(value, int | float):
                out[f"pipeline.{cam}.{name}"] = float(value)
    bridge = data.get("bridge") or {}
    if isinstance(bridge.get("backlog"), int):
        out["bridge.backlog"] = float(bridge["backlog"])
    if "link" in bridge:
        out["bridge.link_up"] = 1.0 if bridge["link"] == "connected" else 0.0
    return out


def server_metrics(client: httpx.Client) -> Sample:
    try:
        live = client.get("/api/v1/live", timeout=5).json()
    except (httpx.HTTPError, ValueError):
        return {"server.api_ok": 0.0}
    out: Sample = {"server.api_ok": 1.0}
    now = datetime.now(UTC)
    for cam in live.get("cameras", []):
        received = datetime.fromisoformat(cam["received_at"])
        out[f"server.{cam['camera_id']}.live_age_s"] = (now - received).total_seconds()
    return out


def process_metrics(processes: dict[str, psutil.Process | None]) -> Sample:
    out: Sample = {}
    for name, proc in processes.items():
        if proc is None:
            continue
        try:
            with proc.oneshot():
                out[f"{name}.process.cpu_percent"] = proc.cpu_percent(interval=None)
                out[f"{name}.process.rss_mb"] = proc.memory_info().rss / 2**20
        except psutil.Error:
            continue
    return out


def gpu_metrics() -> Sample:
    smi = shutil.which("nvidia-smi")
    if smi is None:
        return {}
    done = subprocess.run(  # noqa: S603  (a fixed command)
        [smi, "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    try:
        util, used = (float(v) for v in done.stdout.splitlines()[0].split(","))
    except (ValueError, IndexError):
        return {}
    return {"gpu.util_percent": util, "gpu.memory_used_mb": used}


def find_processes() -> dict[str, psutil.Process | None]:
    """The pipeline (python main.py) and the server (RestaurantServer)."""
    found: dict[str, psutil.Process | None] = {"pipeline": None, "server": None}
    for proc in psutil.process_iter(["cmdline", "name"]):
        line = " ".join(proc.info.get("cmdline") or [])
        if found["pipeline"] is None and "main.py" in line and "python" in line.lower():
            found["pipeline"] = proc
        elif found["server"] is None and "RestaurantServer" in line and "dotnet run" not in line:
            found["server"] = proc
    for proc in found.values():
        if proc is not None:
            proc.cpu_percent(interval=None)  # the first reading starts the measurement
    return found


# ------------------------------------------------------------------ summary


def summarise(samples: list[Sample]) -> dict[str, dict[str, float]]:
    """Per metric: count, median, 95th percentile, maximum, mean."""
    names = sorted({k for s in samples for k in s})
    out: dict[str, dict[str, float]] = {}
    for name in names:
        values = sorted(s[name] for s in samples if name in s)
        p95 = values[min(len(values) - 1, round(0.95 * (len(values) - 1)))]
        out[name] = {
            "count": float(len(values)),
            "median": statistics.median(values),
            "p95": p95,
            "max": values[-1],
            "mean": statistics.fmean(values),
        }
    return out


def markdown(result: dict[str, Any]) -> str:
    lines = [
        "# System benchmark (Module 3.16)",
        "",
        f"- **When:** {result['started']} for {result['minutes']} min, a sample every "
        f"{result['interval_s']} s ({result['samples']} samples)",
        f"- **Machine:** {result['machine']}",
        f"- **Server:** {result['server']} · **pipeline:** {result['pipeline_api']}",
        "",
        "| Metric | Median | 95th pct | Max | Samples |",
        "|---|---|---|---|---|",
    ]
    for name, s in result["metrics"].items():
        lines.append(
            f"| `{name}` | {s['median']:.2f} | {s['p95']:.2f} | {s['max']:.2f} | {s['count']:.0f} |"
        )
    lines += [
        "",
        "## Server and pipeline compared at the end",
        "",
        "```",
        result["comparison"],
        "```",
    ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ main


def password() -> str:
    try:
        return get_secret("RAI_SERVER_PASSWORD")
    except MissingSecretError:
        return getpass.getpass("Server password: ")


def main() -> int:
    bridge = load_bridge_config()
    parser = argparse.ArgumentParser(description="Benchmark the running system")
    parser.add_argument("--server", default=bridge.server_url or "http://localhost:5100")
    parser.add_argument("--pipeline-api", default="http://localhost:8000")
    parser.add_argument("--pipeline-id", default=bridge.pipeline_id)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--minutes", type=float, default=15)
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--out", type=Path, default=project_root() / "reports" / "benchmarks")
    args = parser.parse_args()

    server = httpx.Client(base_url=args.server.rstrip("/"), timeout=30)
    signed_in = server.post(
        "/api/v1/auth/login", json={"user_name": args.user, "password": password()}
    )
    if signed_in.status_code != 200:
        print(f"Sign-in failed ({signed_in.status_code})")
        return 2
    pipeline = httpx.Client(base_url=args.pipeline_api.rstrip("/"))
    processes = find_processes()
    print(
        f"Measuring for {args.minutes} min (pipeline process: "
        f"{'found' if processes['pipeline'] else 'not found'}, server process: "
        f"{'found' if processes['server'] else 'not found'})"
    )
    started = datetime.now(UTC)
    samples: list[Sample] = []
    deadline = time.monotonic() + args.minutes * 60
    while time.monotonic() < deadline:
        tick = time.monotonic()
        sample = pipeline_metrics(pipeline) | server_metrics(server)
        sample |= process_metrics(processes) | gpu_metrics()
        samples.append(sample)
        if len(samples) % 30 == 0:
            left = (deadline - time.monotonic()) / 60
            print(f"  {len(samples)} samples, {left:.1f} min left")
        time.sleep(max(0.0, args.interval - (time.monotonic() - tick)))

    database = load_service_config().database_path
    pending = pending_changes(database)  # the pipeline's side first (see reconcile)
    expected = expected_messages(database)

    def fetch(path: str, params: dict[str, Any]) -> dict[str, Any]:
        r = server.get(path, params=params)
        r.raise_for_status()
        page: dict[str, Any] = r.json()
        return page

    comparison: Comparison = compare(expected, stored_messages(fetch, args.pipeline_id), pending)
    result = {
        "started": started.isoformat(timespec="seconds"),
        "minutes": args.minutes,
        "interval_s": args.interval,
        "samples": len(samples),
        "machine": f"{platform.processor() or platform.machine()}, "
        f"{psutil.cpu_count()} logical CPUs, {psutil.virtual_memory().total / 2**30:.0f} GB",
        "server": args.server,
        "pipeline_api": args.pipeline_api,
        "metrics": summarise(samples),
        "comparison_ok": comparison.ok,
        "comparison": report(comparison),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "system_benchmark.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (args.out / "system_benchmark.md").write_text(markdown(result), encoding="utf-8")
    print(markdown(result))
    return 0 if comparison.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
