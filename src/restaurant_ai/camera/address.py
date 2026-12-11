"""A network camera's address, changed while the pipeline runs (Module 3.17).

The address (a URL, possibly with a user name and password) stays where it always
was: in ``.env``, under the camera's ``url_env``. This module

* reads what may be shown of it: scheme, host and port, never the login, path or query;
* turns what a person typed into a full address: just ``192.168.1.40`` or
  ``192.168.1.40:8080`` keeps the scheme, login, path and query of the current
  address; a full ``rtsp://`` / ``http://`` address replaces it;
* tries an address by reading one frame before it is kept;
* writes it to ``.env`` (only that one line changes) and makes the running process
  use it.

Nothing here logs or returns a full address.
"""

from __future__ import annotations

import ipaddress
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, urlsplit, urlunsplit

import cv2

from restaurant_ai.core import secrets
from restaurant_ai.core.paths import project_root
from restaurant_ai.core.secrets import MissingSecretError, get_secret

SCHEMES = ("rtsp", "rtsps", "http", "https")
DEFAULT_PORTS = {"rtsp": 554, "rtsps": 322, "http": 80, "https": 443}
MAX_LENGTH = 2048
_LABEL = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(\.{_LABEL})*$")
_FORBIDDEN = re.compile(r"[\s'\"\\]")  # nothing that could break the .env line


class AddressError(ValueError):
    """The address cannot be used; the message is safe to show (no login, no path)."""


@dataclass(frozen=True)
class Shown:
    """What may be shown of an address."""

    scheme: str
    host: str
    port: int

    @property
    def text(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


def shown(url: str) -> Shown:
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        port = parts.port or DEFAULT_PORTS.get(parts.scheme, 0)
    except ValueError:
        port = 0
    return Shown(parts.scheme, host, port)


def current(url_env: str) -> str | None:
    try:
        return get_secret(url_env)
    except MissingSecretError:
        return None


def _check_host(host: str) -> str:
    host = host.strip("[]")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        if _HOSTNAME.match(host):
            return host
    raise AddressError(f"{host or 'The address'} is not a valid IP address or host name")


def _split_host_port(text: str) -> tuple[str, int | None]:
    """``host``, ``host:port``, ``[v6]`` or ``[v6]:port``."""
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise AddressError("Missing ] after the IPv6 address")
        host, rest = text[1:end], text[end + 1 :]
        if rest and not rest.startswith(":"):
            raise AddressError("Write the port after the IPv6 address as [address]:port")
        port_text = rest[1:] if rest else None
    elif text.count(":") == 1:
        host, port_text = text.split(":")
    elif ":" in text:  # a bare IPv6 address
        host, port_text = text, None
    else:
        host, port_text = text, None
    port = None
    if port_text is not None:
        if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
            raise AddressError("The port must be a number from 1 to 65535")
        port = int(port_text)
    return _check_host(host), port


def _netloc(parts: SplitResult, host: str, port: int | None) -> str:
    login = parts.netloc.rpartition("@")[0] if "@" in parts.netloc else ""
    where = f"[{host}]" if ":" in host else host
    if port is not None:
        where = f"{where}:{port}"
    return f"{login}@{where}" if login else where


def resolve(typed: str, existing: str | None) -> str:
    """The full address for what was typed (see the module notes)."""
    text = typed.strip()
    if not text:
        raise AddressError("Enter the camera's address")
    if len(text) > MAX_LENGTH:
        raise AddressError("The address is too long")
    if _FORBIDDEN.search(text):
        raise AddressError("The address cannot contain spaces, quotes or backslashes")
    if "#" in text:  # would end the address there; a password with # is written %23
        raise AddressError("The address cannot contain #: in a password, write it as %23")
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme.lower() not in SCHEMES:
            raise AddressError("The address must start with rtsp://, rtsps://, http:// or https://")
        try:
            port = parts.port
        except ValueError:
            raise AddressError("The port must be a number from 1 to 65535") from None
        host = _check_host(parts.hostname or "")
        return urlunsplit(
            (parts.scheme.lower(), _netloc(parts, host, port), parts.path, parts.query, "")
        )
    if "/" in text or "@" in text or "?" in text:
        raise AddressError(
            "Enter only the IP address (and port), or a full address starting with rtsp:// or http://"
        )
    host, port = _split_host_port(text)
    if existing is None:
        raise AddressError(
            "This camera has no address yet: enter the full address, e.g. "
            "rtsp://192.168.1.40:554/stream or http://192.168.1.40:8080/video"
        )
    parts = urlsplit(existing)
    if port is None:
        try:
            port = parts.port
        except ValueError:
            port = None
    return urlunsplit((parts.scheme, _netloc(parts, host, port), parts.path, parts.query, ""))


# ---------------------------------------------------------------------- trying it

Probe = Callable[[str, float], bool]


def probe(url: str, timeout_s: float) -> bool:
    """True if a frame can be read from ``url`` within about ``timeout_s``. Never raises:
    an error's text could contain the address (and its password), so it only says no."""
    deadline = time.monotonic() + timeout_s
    ms = int(timeout_s * 1000)
    params = (cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, ms)
    capture = None
    try:
        capture = cv2.VideoCapture(url, cv2.CAP_FFMPEG, params)
        while capture.isOpened() and time.monotonic() < deadline:
            ok, frame = capture.read()
            if ok and frame is not None:
                return True
        return False
    except Exception:  # see above: no text, only the answer
        return False
    finally:
        if capture is not None:
            capture.release()


# ---------------------------------------------------------------------- keeping it


def env_path() -> Path:
    return project_root() / ".env"


def store(url_env: str, url: str, path: Path | None = None) -> None:
    """Write ``url_env=url`` to ``.env`` (replacing its line, or appending one) and make
    this process use it. The file is replaced in one step; other lines are unchanged."""
    if _FORBIDDEN.search(url) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", url_env):
        raise AddressError("The address cannot be stored")
    path = path or env_path()
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    line = f"{url_env}='{url}'"
    pattern = re.compile(rf"^\s*(export\s+)?{re.escape(url_env)}\s*=")
    found = False
    for i, old in enumerate(lines):
        if pattern.match(old):
            if not found:
                lines[i] = line
            else:
                lines[i] = ""  # a repeated entry would win when read; keep only ours
            found = True
    if not found:
        lines.append(line)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    os.environ[url_env] = url  # the environment wins over .env when read
    secrets._dotenv.cache_clear()
