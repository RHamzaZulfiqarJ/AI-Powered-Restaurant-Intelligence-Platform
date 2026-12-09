"""Module 3.3 — export the API description: ``docs/openapi.json`` and a Postman
collection (``docs/postman/restaurant_ai.postman_collection.json``).

Both are generated from the application itself, so they cannot drift from the code.
Re-run after changing a route:

    python scripts/export/export_api_docs.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from restaurant_ai.api import ApiContext, create_app
from restaurant_ai.api.config import ApiConfig
from restaurant_ai.camera.config import CamerasConfig
from restaurant_ai.core.paths import project_root

EXAMPLES: dict[str, dict[str, str]] = {
    "camera_id": {"value": "cam01"},
    "table_id": {"value": "T1"},
    "from": {"value": "2026-12-07T00:00:00Z"},
    "to": {"value": "2026-12-08T00:00:00Z"},
    "limit": {"value": "100"},
    "verify": {"value": "true"},
}


def postman(openapi: dict[str, Any]) -> dict[str, Any]:
    folders: dict[str, list[dict[str, Any]]] = {}
    for path, methods in openapi["paths"].items():
        for method, op in methods.items():
            query = [
                {
                    "key": p["name"],
                    "value": EXAMPLES.get(p["name"], {}).get("value", ""),
                    "description": p.get("description", ""),
                    "disabled": not p.get("required", False),
                }
                for p in op.get("parameters", [])
                if p["in"] == "query"
            ]
            raw_path = path.replace("{camera_id}", "cam01").replace("{table_id}", "T1")
            segments = [s for s in raw_path.split("/") if s]
            item = {
                "name": op.get("summary", f"{method.upper()} {path}"),
                "request": {
                    "method": method.upper(),
                    "description": op.get("description", ""),
                    "url": {
                        "raw": "{{baseUrl}}" + raw_path,
                        "host": ["{{baseUrl}}"],
                        "path": segments,
                        "query": query,
                    },
                },
            }
            folders.setdefault(op.get("tags", ["other"])[0], []).append(item)
    return {
        "info": {
            "name": openapi["info"]["title"],
            "description": "Generated from the OpenAPI document by "
            "scripts/export/export_api_docs.py",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "variable": [{"key": "baseUrl", "value": "http://127.0.0.1:8000"}],
        "item": [{"name": name, "item": items} for name, items in folders.items()],
    }


def main() -> int:
    context = ApiContext(
        config=ApiConfig(version=1),
        cameras=CamerasConfig(version=1, cameras=()),
        layouts={},
        db_path=Path("unused"),
    )
    openapi = create_app(context).openapi()
    docs = project_root() / "docs"
    (docs / "postman").mkdir(parents=True, exist_ok=True)
    (docs / "openapi.json").write_text(json.dumps(openapi, indent=2) + "\n", encoding="utf-8")
    collection = docs / "postman" / "restaurant_ai.postman_collection.json"
    collection.write_text(json.dumps(postman(openapi), indent=2) + "\n", encoding="utf-8")
    print(f"{len(openapi['paths'])} paths -> docs/openapi.json, {collection.relative_to(docs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
