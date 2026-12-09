"""Module 3.8 — run the in-memory reference server (server side of the contract).

    python scripts/contract/serve_reference.py [--port 8100] [--fault no_dedup]

For trying the simulator and the checker without the ASP.NET Core server, and as an
executable example of the server rules. Pipeline ``restaurant-01`` with key
``reference-key``; nothing is stored on disk. Not for production.
"""

from __future__ import annotations

import argparse

import uvicorn

from restaurant_ai.contract.reference_server import FAULTS, ReferenceServer


def main() -> int:
    parser = argparse.ArgumentParser(description="Reference server for the pipeline contract")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument(
        "--fault",
        action="append",
        choices=sorted(FAULTS),
        default=[],
        help="plant a mistake (to see the checker find it)",
    )
    args = parser.parse_args()
    server = ReferenceServer({"reference-key": "restaurant-01"}, faults=args.fault)
    print(
        "pipeline restaurant-01, key reference-key"
        + (f"; faults: {', '.join(args.fault)}" if args.fault else "")
    )
    uvicorn.run(server.app, host="127.0.0.1", port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
