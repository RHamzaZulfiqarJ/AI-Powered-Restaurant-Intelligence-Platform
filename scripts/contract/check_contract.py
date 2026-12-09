"""Module 3.8 — check a server against the pipeline contract.

    $env:RAI_SERVER_KEY = "<the pipeline key>"
    python scripts/contract/check_contract.py --server https://localhost:5001 \
        --pipeline-id restaurant-01 [--wait-command 30] [--json result.json]

Runs the checks of ``restaurant_ai.contract.checker``: authentication, storing,
duplicates, revisions, rejections, version and size errors, the link handshake and
close codes. ``--wait-command N`` also waits N seconds for the server to send a
command (send one from your server while it waits). Each run uses a new camera id
``check-…``, so it adds a few test rows to the server's database.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from restaurant_ai.contract.checker import CheckResult, ContractChecker, as_json, passed
from restaurant_ai.core.secrets import get_secret


def show(r: CheckResult) -> None:
    mark = {True: "PASS", False: "FAIL", None: "skip"}[r.ok]
    print(f"{mark}  {r.id}  {r.name}: {r.detail}" + ("" if r.required else "  (optional)"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Check a server against the contract")
    parser.add_argument("--server", required=True)
    parser.add_argument("--pipeline-id", required=True)
    parser.add_argument("--wait-command", type=float, default=0.0)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    checker = ContractChecker(
        args.server,
        get_secret("RAI_SERVER_KEY"),
        args.pipeline_id,
        wait_command_s=args.wait_command,
    )
    print(f"camera id for this run: {checker.camera}")
    results = checker.run(progress=show)
    ok = passed(results)
    if args.json:
        args.json.write_text(json.dumps(as_json(results, args.server), indent=2) + "\n", "utf-8")
    print(
        f"\n{sum(r.ok is True for r in results)} passed, {sum(r.ok is False for r in results)} "
        f"failed, {sum(r.ok is None for r in results)} skipped: {'PASS' if ok else 'FAIL'}"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
