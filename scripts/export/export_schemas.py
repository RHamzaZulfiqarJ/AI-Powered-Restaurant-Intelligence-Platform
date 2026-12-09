"""Write JSON Schemas of the configuration files to ``config/schemas/``.

The schemas are generated from the Pydantic models (single source of truth) so other
tools (the future browser editor, I-17; editors with JSON Schema support) can validate
configuration without Python. A unit test fails if a committed schema is out of date.

Usage:
    python scripts/export/export_schemas.py
"""

from __future__ import annotations

import json

from restaurant_ai.core.files import atomic_write_text
from restaurant_ai.core.paths import config_dir
from restaurant_ai.table_mapping.io import layout_json_schema


def schemas() -> dict[str, dict[str, object]]:
    return {"layout.schema.json": layout_json_schema()}


def main() -> int:
    for name, schema in schemas().items():
        path = config_dir() / "schemas" / name
        atomic_write_text(path, json.dumps(schema, indent=2, sort_keys=True) + "\n")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
