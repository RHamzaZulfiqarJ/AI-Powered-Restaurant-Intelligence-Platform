"""Module 3.7 — write the pipeline contract's JSON Schemas and example messages.

    python scripts/export/export_contract.py

Writes ``contracts/v1/*.schema.json`` and ``contracts/v1/examples/*.json`` from the
models in ``src/restaurant_ai/contract/``. Run it after changing a message; the tests
fail while the files are out of date.
"""

from __future__ import annotations

from restaurant_ai.contract.export import write
from restaurant_ai.core.paths import project_root


def main() -> int:
    out = project_root() / "contracts" / "v1"
    written = write(out)
    for path in written:
        print(path.relative_to(project_root()).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
