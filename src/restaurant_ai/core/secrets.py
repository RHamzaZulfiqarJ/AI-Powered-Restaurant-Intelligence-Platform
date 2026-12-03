"""Secret lookup and redaction.

Secrets (camera URLs with credentials) are read from the process environment,
falling back to the project ``.env`` file. They are never written to config
files or logs — use :func:`redact_url` before logging any URL.
"""

from __future__ import annotations

import os
import re
from functools import lru_cache

from dotenv import dotenv_values

from restaurant_ai.core.paths import project_root

# Userinfo runs to the LAST '@' before the host: passwords may themselves contain '@'.
_CREDENTIALS = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s]*@")


class MissingSecretError(KeyError):
    """Raised when a required secret is not configured."""


@lru_cache(maxsize=1)
def _dotenv() -> dict[str, str]:
    path = project_root() / ".env"
    if not path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def get_secret(name: str) -> str:
    """Return the secret ``name`` from the environment or ``.env``; raise if missing/empty."""
    value = os.environ.get(name) or _dotenv().get(name)
    if not value:
        raise MissingSecretError(f"Secret '{name}' is not set (environment variable or .env)")
    return value


def redact_url(url: str) -> str:
    """Replace ``user:password@`` in a URL with ``***@`` so it is safe to log."""
    return _CREDENTIALS.sub(r"\g<scheme>***@", url)
