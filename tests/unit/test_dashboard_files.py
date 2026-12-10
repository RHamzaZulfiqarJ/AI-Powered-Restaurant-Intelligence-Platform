"""Modules 3.13 to 3.15 — static checks of the dashboard files (no server, no browser).

* the scripts are valid JavaScript (``node --check``, skipped without Node.js);
* the pages obey the server's Content-Security-Policy: no inline scripts, no inline
  styles, no resources from other sites (the restaurant network may be offline);
* data is inserted as text, never as HTML (no ``innerHTML``);
* the vendored SignalR client is the recorded file (SHA-256).
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from restaurant_ai.core.paths import project_root

WWWROOT = project_root() / "server" / "RestaurantServer" / "wwwroot"
OWN = [p for p in WWWROOT.rglob("*") if p.is_file() and "lib" not in p.relative_to(WWWROOT).parts]
SIGNALR = WWWROOT / "lib" / "signalr" / "signalr.min.js"
SIGNALR_SHA256 = "97e9b97e642a72e5a470917147a2bf79f86cad829a5c6786adb10614d248bb95"


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_dashboard_files_exist() -> None:
    names = {p.relative_to(WWWROOT).as_posix() for p in OWN}
    assert {
        "index.html",
        "login.html",
        "analytics.html",
        "editor.html",
        "settings.html",
        "css/app.css",
        "js/common.js",
        "js/dashboard.js",
        "js/analytics.js",
        "js/editor.js",
        "js/layout-model.js",
        "js/settings.js",
        "js/login.js",
    } <= names


@pytest.mark.parametrize(
    "script", sorted(p.relative_to(WWWROOT).as_posix() for p in WWWROOT.glob("js/*.js"))
)
def test_scripts_are_valid_javascript(script: str) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    done = subprocess.run([node, "--check", str(WWWROOT / script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


PAGES = ["index.html", "login.html", "analytics.html", "editor.html", "settings.html"]


@pytest.mark.parametrize("page", PAGES)
def test_pages_obey_the_content_security_policy(page: str) -> None:
    html = text(WWWROOT / page)
    for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.S):
        assert script.strip() == "", "inline script (blocked by script-src 'self')"
    assert not re.search(r"<script\b(?![^>]*\bsrc=)", html), "script without src"
    assert "<style" not in html, "inline <style> (blocked by style-src 'self')"
    assert not re.search(r"\sstyle=", html), "style attribute (blocked by style-src 'self')"
    assert not re.search(r"\son[a-z]+=", html), "inline event handler"
    for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
        assert ref.startswith("/") or ref == "data:,", f"not from this server: {ref}"


def test_no_resources_from_other_sites() -> None:
    allowed = {"http://www.w3.org/2000/svg"}  # an XML namespace, not a download
    for path in OWN:
        for url in re.findall(r"https?://[^\s\"'`)]+", text(path)):
            assert url in allowed, f"{path.name}: {url}"


def test_data_is_inserted_as_text() -> None:
    for path in WWWROOT.joinpath("js").glob("*.js"):
        source = text(path)
        assert "innerHTML" not in source and "insertAdjacentHTML" not in source, path.name
        assert 'setAttribute("style"' not in source, path.name


def test_the_vendored_signalr_client_is_the_recorded_file() -> None:
    assert hashlib.sha256(SIGNALR.read_bytes()).hexdigest() == SIGNALR_SHA256
    assert SIGNALR_SHA256 in text(SIGNALR.parent / "README.md")


OWN_SCRIPT = {
    "index.html": "/js/dashboard.js",
    "analytics.html": "/js/analytics.js",
    "editor.html": "/js/editor.js",
    "settings.html": "/js/settings.js",
}
NAV = ["/", "/analytics.html", "/editor.html", "/settings.html"]
PAGE_URL = {"index.html": "/", "analytics.html": "/analytics.html"} | {
    p: f"/{p}" for p in ("editor.html", "settings.html")
}


@pytest.mark.parametrize("page", sorted(OWN_SCRIPT))
def test_the_shared_helpers_load_before_the_page_script(page: str) -> None:
    scripts = re.findall(r'<script src="([^"]+)"', text(WWWROOT / page))
    assert scripts.index("/js/common.js") < len(scripts) - 1, scripts
    assert scripts[-1] == OWN_SCRIPT[page]
    if page == "editor.html":
        assert scripts.index("/js/layout-model.js") < scripts.index("/js/editor.js")


@pytest.mark.parametrize("page", sorted(OWN_SCRIPT))
def test_every_page_links_every_page(page: str) -> None:
    """Minimal navigation: the same four links in every header, the current one marked."""
    nav = re.search(r'<nav class="pages"[^>]*>(.*?)</nav>', text(WWWROOT / page), flags=re.S)
    assert nav, "no page navigation"
    assert re.findall(r'<a href="([^"]+)"', nav.group(1)) == NAV
    assert re.findall(r'<a href="([^"]+)" aria-current="page"', nav.group(1)) == [PAGE_URL[page]]
