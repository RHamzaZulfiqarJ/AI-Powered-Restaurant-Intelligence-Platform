"""Module 3.16 — compare the server's data with the pipeline's own history.

    python scripts/integration/compare_history.py [--server http://localhost:5100]
        [--pipeline-id restaurant-01] [--database data/db/history.sqlite]
        [--user admin] [--json result.json]

Signs in to the server as an admin (password from ``RAI_SERVER_PASSWORD`` in ``.env`` or
the environment, else asked for), reads what the server stored for this pipeline and
compares it with the pipeline's history database (``restaurant_ai.contract.reconcile``).
Defaults come from ``config/bridge.json`` and ``config/service.json``.

It can run while the pipeline runs: changes after the last position the server confirmed
are still on their way and are left out (their number is shown).

Exit code: 0 everything the server confirmed is there, in its latest form; 1 something is
missing or different.
"""

from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
from typing import Any

import httpx

from restaurant_ai.bridge.config import load_bridge_config
from restaurant_ai.contract.reconcile import (
    compare,
    expected_messages,
    pending_changes,
    report,
    stored_messages,
)
from restaurant_ai.core.secrets import MissingSecretError, get_secret
from restaurant_ai.pipeline.config import load_service_config


def password() -> str:
    try:
        return get_secret("RAI_SERVER_PASSWORD")
    except MissingSecretError:
        return getpass.getpass("Server password: ")


def main() -> int:
    bridge = load_bridge_config()
    parser = argparse.ArgumentParser(description="Compare the server with the pipeline's history")
    parser.add_argument("--server", default=bridge.server_url)
    parser.add_argument("--pipeline-id", default=bridge.pipeline_id)
    parser.add_argument("--database", type=Path, default=load_service_config().database_path)
    parser.add_argument("--user", default="admin")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    if not args.server:
        parser.error("no --server (and none in config/bridge.json)")

    with httpx.Client(base_url=args.server.rstrip("/"), timeout=60) as client:
        r = client.post("/api/v1/auth/login", json={"user_name": args.user, "password": password()})
        if r.status_code != 200:
            print(f"Sign-in failed ({r.status_code}): {r.text[:200]}")
            return 2

        def fetch(path: str, params: dict[str, Any]) -> dict[str, Any]:
            response = client.get(path, params=params)
            response.raise_for_status()
            page: dict[str, Any] = response.json()
            return page

        # the pipeline's side first: what it has confirmed is then already on the server
        pending = pending_changes(args.database)
        expected = expected_messages(args.database)
        stored = stored_messages(fetch, args.pipeline_id)
    result = compare(expected, stored, pending)
    print(report(result))
    if args.json:
        args.json.write_text(
            json.dumps(
                {
                    "ok": result.ok,
                    "pending": result.pending,
                    "types": [r.__dict__ for r in result.results],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
