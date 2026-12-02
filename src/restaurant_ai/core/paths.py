"""Project path resolution.

No module in the code base may hardcode absolute paths. Everything is resolved
relative to the project root, which is found in this order:

1. The ``RAI_PROJECT_ROOT`` environment variable, if set.
2. The nearest parent directory of this package that contains ``pyproject.toml``
   (development / editable install).
3. The current working directory (fallback for packaged deployments, where the
   service is started from its deployment directory).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

_MARKER = "pyproject.toml"


@lru_cache(maxsize=1)
def project_root() -> Path:
    """Return the absolute project root directory."""
    env_root = os.environ.get("RAI_PROJECT_ROOT")
    if env_root:
        root = Path(env_root).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"RAI_PROJECT_ROOT does not exist: {root}")
        return root

    for parent in Path(__file__).resolve().parents:
        if (parent / _MARKER).is_file():
            return parent

    return Path.cwd().resolve()


def config_dir() -> Path:
    """Directory holding JSON configuration (overridable with ``RAI_CONFIG_DIR``)."""
    override = os.environ.get("RAI_CONFIG_DIR")
    return Path(override).expanduser().resolve() if override else project_root() / "config"


def data_dir() -> Path:
    return project_root() / "data"


def models_dir() -> Path:
    return project_root() / "models"


def logs_dir() -> Path:
    return project_root() / "logs"


def reports_dir() -> Path:
    return project_root() / "reports"
