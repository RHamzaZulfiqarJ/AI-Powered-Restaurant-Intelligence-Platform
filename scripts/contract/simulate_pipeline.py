"""Module 3.8 — play a recording against a server as a simulated pipeline.

    $env:RAI_SERVER_KEY = "<the pipeline key>"
    python scripts/contract/simulate_pipeline.py --server https://localhost:5001 \
        --pipeline-id restaurant-01 [--scenario duplicates] [--speed 10]

Sends the recording's events and live state as a pipeline would (contract §4, §7),
answers commands, and prints a report: what was sent, what the server stored, and
whether the server answered each scenario as the contract requires. Scenarios:
normal, duplicates, reverse, outage, offline, invalid. The key comes from
``RAI_SERVER_KEY`` (or ``.env``), never from the command line history.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from restaurant_ai.contract.recording import Recording, summary
from restaurant_ai.contract.simulator import SCENARIOS, Simulator, SimulatorConfig
from restaurant_ai.core.paths import project_root
from restaurant_ai.core.secrets import get_secret

DEFAULT = project_root() / "contracts" / "recordings" / "stock_4385.jsonl"


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulated pipeline (contract v1)")
    parser.add_argument(
        "--server", required=True, help="Server base URL, e.g. https://localhost:5001"
    )
    parser.add_argument("--pipeline-id", required=True)
    parser.add_argument("--recording", type=Path, default=DEFAULT)
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="normal")
    parser.add_argument("--speed", type=float, default=1.0, help="recording seconds per second")
    parser.add_argument("--batch-size", type=int, default=100)
    parser.add_argument(
        "--linger",
        type=float,
        default=0.0,
        help="keep the link open this many seconds after the end (to try commands)",
    )
    parser.add_argument("--json", type=Path, help="also write the report here")
    args = parser.parse_args()

    recording = Recording.load(args.recording)
    print(f"recording: {json.dumps(summary(recording))}")
    print(f"scenario {args.scenario}: {SCENARIOS[args.scenario]}")
    config = SimulatorConfig(
        base_url=args.server,
        key=get_secret("RAI_SERVER_KEY"),
        pipeline_id=args.pipeline_id,
        speed=args.speed,
        scenario=args.scenario,
        batch_size=args.batch_size,
        linger_s=args.linger,
    )
    report = asyncio.run(Simulator(recording, config, progress=print).run())
    data = asdict(report) | {"ok": report.ok}
    print(json.dumps(data, indent=2))
    if args.json:
        args.json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("PASS" if report.ok else "FAIL")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
