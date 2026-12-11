"""Module 3.13 — the dashboard in a real browser (headless Microsoft Edge).

Opt-in (needs the .NET SDK and Edge): ``pytest -m integration tests/integration/test_dashboard.py``.

The real server runs with a fresh database; the 3.8 simulator feeds it the stock-clip
recording. Edge is driven through its DevTools protocol (no extra packages): sign in
through the form, wait for the dashboard to fill, check that it follows live updates,
that no script error occurs, and save screenshots at desktop, tablet and phone widths
(``reports/screenshots/3.13/``, git-ignored).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.integration import test_aspnet_server as server_tests
from tests.integration.test_aspnet_server import ADMIN, ADMIN_PASSWORD, KEY, PIPELINE, aspnet
from websockets.sync.client import ClientConnection, connect

from restaurant_ai.contract.recording import Recording
from restaurant_ai.contract.simulator import Simulator, SimulatorConfig
from restaurant_ai.core.paths import project_root

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

built = server_tests.built  # the server, built once for the module
EDGE = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
SHOTS = project_root() / "reports" / "screenshots" / "3.13"
NO_VALUE = chr(0x2013)  # en dash  # the dashboard shows an en dash for "no value"
WIDTHS = {"desktop": (1440, 1000), "tablet": (820, 1180), "phone": (390, 844)}


class Browser:
    """A minimal DevTools-protocol client for one page."""

    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.ids = itertools.count(1)
        self.errors: list[str] = []

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        mid = next(self.ids)
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv(timeout=30))
            if message.get("id") == mid:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                result: dict[str, Any] = message.get("result", {})
                return result
            self._event(message)

    def _event(self, message: dict[str, Any]) -> None:
        method, params = message.get("method"), message.get("params", {})
        if method == "Runtime.exceptionThrown":
            self.errors.append(json.dumps(params.get("exceptionDetails", {}))[:300])
        elif method == "Log.entryAdded":
            entry = params.get("entry", {})
            # the simulator has no camera: the video requests answer 503 on purpose
            if entry.get("level") == "error" and "/video/" not in (entry.get("url") or ""):
                self.errors.append(f"{entry.get('source')}: {entry.get('text')}"[:300])

    def js(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True
        )
        if "exceptionDetails" in result:
            raise RuntimeError(json.dumps(result["exceptionDetails"])[:300])
        return result["result"].get("value")

    def wait(self, expression: str, timeout: float = 20.0) -> Any:
        deadline = time.monotonic() + timeout
        while True:
            try:
                value = self.js(expression)
            except RuntimeError:  # the page is changing (a form was posted): try again
                value = None
            if value:
                return value
            assert time.monotonic() < deadline, f"not reached: {expression}"
            time.sleep(0.2)

    def screenshot(self, path: Path, width: int, height: int) -> None:
        self.call(
            "Emulation.setDeviceMetricsOverride",
            width=width,
            height=height,
            deviceScaleFactor=1,
            mobile=width < 500,
        )
        time.sleep(0.8)  # layout and a live update or two
        shot = self.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(shot["data"]))


@contextlib.contextmanager
def edge(tmp: Path) -> Iterator[Browser]:
    if not EDGE.exists() and shutil.which("msedge") is None:
        pytest.skip("Microsoft Edge is not installed")
    profile = tmp / "edge-profile"
    proc = subprocess.Popen(
        [
            str(EDGE),
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--disable-extensions",
            "--disable-gpu",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        port_file = profile / "DevToolsActivePort"
        deadline = time.monotonic() + 30
        while not port_file.exists():
            assert time.monotonic() < deadline, "Edge did not start"
            time.sleep(0.1)
        port = int(port_file.read_text().splitlines()[0])
        pages: list[dict[str, Any]] = []
        while not pages:
            pages = [
                t
                for t in httpx.get(f"http://127.0.0.1:{port}/json/list").json()
                if t["type"] == "page"
            ]
            time.sleep(0.1)
        with connect(pages[0]["webSocketDebuggerUrl"], max_size=None) as ws:
            browser = Browser(ws)
            for domain in ("Page", "Runtime", "Log"):
                browser.call(f"{domain}.enable")
            yield browser
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def feed(
    url: str,
    stop: threading.Event,
    scenario: str = "normal",
    speed: float = 10,
    *,
    network_camera: bool = False,
) -> threading.Thread:
    """The simulator plays the recording (default at 10x) until ``stop``; with
    ``network_camera``, it also has a network camera whose address can change (3.17)."""
    recording = Recording.load(project_root() / "contracts" / "recordings" / "stock_4385.jsonl")

    def run() -> None:
        config = SimulatorConfig(
            url,
            KEY,
            PIPELINE,
            speed=speed,
            linger_s=120,
            scenario=scenario,
            network_camera=network_camera,
        )
        simulator = Simulator(recording, config, progress=lambda _: None)

        async def main() -> None:
            task = asyncio.create_task(simulator.run())
            while not stop.is_set() and not task.done():
                await asyncio.sleep(0.2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        asyncio.run(main())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


LOGIN = "/account/login"  # 3.15b: the sign-in page (a form posted to the server)


def sign_in(browser: Browser, url: str, page: str = "/") -> None:
    """Sign in as the admin through the form and land on ``page``."""
    if browser.js("location.pathname") != LOGIN:
        browser.call("Page.navigate", url=f"{url}{page}")
        browser.wait(f"location.pathname === '{LOGIN}'")
    browser.wait("document.readyState === 'complete'")
    browser.js(f"document.getElementById('user_name').value = {json.dumps(ADMIN)}")
    browser.js(f"document.getElementById('password').value = {json.dumps(ADMIN_PASSWORD)}")
    browser.js("document.getElementById('login').requestSubmit()")
    browser.wait(f"location.pathname === {json.dumps(page)}")
    browser.errors.clear()  # the sign-in steps answered 401 on purpose


def test_dashboard_signs_in_fills_and_follows_live_updates(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        stop = threading.Event()
        feeder = feed(url, stop)
        try:
            with edge(tmp_path) as browser:
                # signed out: the dashboard sends us to the sign-in page
                browser.call("Page.navigate", url=f"{url}/")
                browser.wait(f"location.pathname === '{LOGIN}'")
                browser.wait("document.readyState === 'complete'")
                browser.js("document.getElementById('user_name').value = 'admin'")
                browser.js("document.getElementById('password').value = 'wrong-password'")
                browser.js("document.getElementById('login').requestSubmit()")
                assert "Wrong user name or password" in browser.wait(
                    "document.getElementById('error')?.textContent"
                )
                browser.screenshot(SHOTS / "login-error.png", *WIDTHS["desktop"])
                sign_in(browser, url)

                # the dashboard fills from the API and the live hub
                browser.wait("document.getElementById('connection').textContent === 'Live'", 30)
                browser.wait("document.querySelectorAll('#tables .tcard').length > 0", 30)
                browser.wait(f"document.getElementById('s-people').textContent !== '{NO_VALUE}'")
                browser.wait("document.querySelectorAll('#map polygon').length > 0")
                summary = browser.js(
                    "['s-people','s-capacity','s-inuse','s-free']"
                    ".map(id => document.getElementById(id).textContent)"
                )
                assert all(v and v != NO_VALUE for v in summary), summary

                # live updates arrive: the table cards change while the recording plays
                def cards() -> str:
                    return str(
                        browser.js(
                            "[...document.querySelectorAll('#tables .tcard')]"
                            ".map(c => c.dataset.table + ':'"
                            " + c.querySelector('.state').textContent)"
                            ".join('|')"
                        )
                    )

                first, changed = cards(), False
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and not changed:
                    time.sleep(0.5)
                    changed = cards() != first
                assert changed, "the dashboard did not follow live updates"
                timers = browser.js(
                    "[...document.querySelectorAll('#tables .when')].map(w => w.textContent)"
                )
                assert any(t.endswith(("s", "min")) for t in timers), timers

                # 3.17: only what a restaurant needs; camera details are on Settings
                for gone in ("health", "chart", "h-sessions", "s-guests", "map-source"):
                    assert browser.js(f"document.getElementById('{gone}') === null"), gone

                # accessibility basics: every state has a word, images have text
                states = browser.js(
                    "[...document.querySelectorAll('#tables .state b')].map(s => s.textContent)"
                )
                assert all(len(s.split(" ", 1)) == 2 for s in states), states
                assert browser.js("[...document.images].every(i => i.alt)")

                for name, (width, height) in WIDTHS.items():
                    browser.screenshot(SHOTS / f"dashboard-{name}.png", width, height)
                    overflow = browser.js(
                        "document.documentElement.scrollWidth"
                        " > document.documentElement.clientWidth"
                    )
                    assert not overflow, f"horizontal scrolling at {name} width"

                # the light theme
                browser.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "light"}],
                )
                browser.screenshot(SHOTS / "dashboard-desktop-light.png", *WIDTHS["desktop"])
                assert browser.errors == [], browser.errors
        finally:
            stop.set()
            feeder.join(30)
    for name in WIDTHS:
        assert (SHOTS / f"dashboard-{name}.png").stat().st_size > 10_000


def test_pages_have_strict_security_headers(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        for path in ("/", LOGIN, "/js/dashboard.js", "/lib/signalr/signalr.min.js"):
            r = httpx.get(url + path, timeout=10)
            # pages need a sign-in first (3.15b): "/" sends you to the sign-in page
            assert r.status_code == (302 if path == "/" else 200), path
            csp = r.headers["content-security-policy"]
            assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
            assert r.headers["x-content-type-options"] == "nosniff"
