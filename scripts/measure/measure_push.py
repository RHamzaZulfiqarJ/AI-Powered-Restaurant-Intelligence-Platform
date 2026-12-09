"""Module 3.6 — measure the live push of a running system (network client only).

Start the system first (``python main.py``), then:

    python scripts/measure/measure_push.py --clients 3 --seconds 60

Opens ``--clients`` WebSocket connections to ``/ws/live`` and reports per client:
messages by type, the gap between messages, and two delays:

* **send to receive**: the message's ``time`` to its arrival (same machine clock);
* **frame to send**: a live camera's frame capture time to the message's ``time``,
  i.e. how old the state is when it is pushed. Meaningful for real-time sources
  (RTSP, phone, webcam) only: a file source's frame times are its own clock.

It also checks that the push agrees with the REST endpoint: after each heartbeat
(nothing changed for 5 s) it fetches ``GET /api/occupancy/current`` and compares the
shown values. Writes ``reports/benchmarks/push_latency.{md,json}``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from restaurant_ai.api.models import LiveMessage, OccupancyResponse
from restaurant_ai.api.push import change_key
from restaurant_ai.core.paths import reports_dir


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q / 100 * len(ordered)))], 1)


def listen(base: str, camera: str | None, seconds: float, out: dict[str, Any]) -> None:
    query = f"?camera_id={camera}" if camera else ""
    ws_url = base.replace("http", "ws", 1) + "/ws/live" + query
    kinds: dict[str, int] = {"snapshot": 0, "update": 0, "heartbeat": 0}
    gaps: list[float] = []
    send_to_receive: list[float] = []
    frame_to_send: list[float] = []
    agree = disagree = 0
    error, last = None, None
    deadline = time.monotonic() + seconds
    try:
        with connect(ws_url, open_timeout=10) as ws, httpx.Client(base_url=base) as http:
            while (left := deadline - time.monotonic()) > 0:
                try:
                    raw = ws.recv(timeout=left)
                except TimeoutError:
                    break
                arrived = datetime.now(UTC)
                body = json.loads(raw)
                if body.get("type") == "error":
                    error = body["error"]["code"]
                    break
                msg = LiveMessage.model_validate(body)
                kinds[msg.type] += 1
                now = time.monotonic()
                if last is not None:
                    gaps.append((now - last) * 1000)
                last = now
                send_to_receive.append((arrived - msg.time).total_seconds() * 1000)
                for cam in msg.cameras:
                    if cam.timestamp is not None:
                        frame_to_send.append((msg.time - cam.timestamp).total_seconds() * 1000)
                if msg.type == "heartbeat":
                    params = {"camera_id": camera} if camera else {}
                    rest = OccupancyResponse.model_validate(
                        http.get("/api/occupancy/current", params=params).json()
                    )
                    if change_key(rest) == change_key(msg):
                        agree += 1
                    else:
                        disagree += 1  # a change between the two reads, or a real mismatch
    except (OSError, ConnectionClosed) as exc:
        error = f"{type(exc).__name__}: {exc}"
    out.update(
        messages=kinds,
        gap_ms={"p50": pct(gaps, 50), "max": round(max(gaps), 1) if gaps else None},
        send_to_receive_ms={"p50": pct(send_to_receive, 50), "p95": pct(send_to_receive, 95)},
        frame_to_send_ms={"p50": pct(frame_to_send, 50), "p95": pct(frame_to_send, 95)},
        rest_agreement={"agree": agree, "disagree": disagree},
        error=error,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure the live push (/ws/live)")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--camera", help="Limit to one camera (default: all)")
    parser.add_argument("--clients", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=60.0)
    args = parser.parse_args()

    results: list[dict[str, Any]] = [{} for _ in range(args.clients)]
    threads = [
        threading.Thread(target=listen, args=(args.base_url, args.camera, args.seconds, r))
        for r in results
    ]
    started = datetime.now(UTC)
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    perf = httpx.get(f"{args.base_url}/api/metrics/performance", timeout=10).json()
    summary = {
        "started": started.isoformat(),
        "seconds": args.seconds,
        "camera": args.camera,
        "clients": results,
        "server_push_stats": perf.get("push"),
        "cameras": {
            cid: {k: h.get(k) for k in ("camera_status", "processing_fps", "target_fps")}
            for cid, h in perf.get("cameras", {}).items()
        },
    }
    out = reports_dir() / "benchmarks" / "push_latency"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    columns = [
        "Client", "Snapshot / updates / heartbeats", "Gap p50 / max (ms)",
        "Send→receive p50 / p95 (ms)", "Frame→send p50 / p95 (ms)", "Agrees with REST", "Error",
    ]  # fmt: skip
    lines = [
        "# Live push measurement (Module 3.6)",
        "",
        f"{args.clients} clients on `/ws/live` for {args.seconds:.0f} s, "
        f"from {started:%Y-%m-%d %H:%M} UTC.",
        "",
        "| " + " | ".join(columns) + " |",
        "|" + "---|" * len(columns),
    ]
    keys = ("messages", "gap_ms", "send_to_receive_ms", "frame_to_send_ms", "rest_agreement")
    for i, r in enumerate(results, 1):
        m, g, sr, fs, ra = (r.get(k) or {} for k in keys)
        lines.append(
            f"| {i} | {m.get('snapshot')} / {m.get('update')} / {m.get('heartbeat')} "
            f"| {g.get('p50')} / {g.get('max')} | {sr.get('p50')} / {sr.get('p95')} "
            f"| {fs.get('p50')} / {fs.get('p95')} | {ra.get('agree')} of "
            f"{(ra.get('agree') or 0) + (ra.get('disagree') or 0)} heartbeats "
            f"| {r.get('error') or '-'} |"
        )
    lines += ["", f"Server: `{json.dumps(summary['server_push_stats'])}`"]
    out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    medians = [r["send_to_receive_ms"]["p50"] for r in results if r.get("send_to_receive_ms")]
    if medians and all(v is not None for v in medians):
        print(f"\nmedian send->receive over clients: {statistics.median(medians):.1f} ms")
    return 0 if all(r.get("error") is None for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
