"""Module 3.17 — the refreshed pages in a real browser (headless Microsoft Edge).

Opt-in (needs the .NET SDK and Edge):
``pytest -m integration tests/integration/test_dashboard_refresh.py``.

The real server runs with a fresh database; the simulator plays the stock-clip recording
and a network camera whose address can change. Checked:

* the theme: Light, Dark and System from the header's menu, remembered, following the
  system's setting; the Geist typeface is used; every page in both themes without a script
  error or sideways scrolling (screenshots in ``reports/screenshots/3.17/``, git-ignored);
* the Live page shows only the four figures, the cameras, the video, the map and the tables;
* the camera address dialog, end to end (browser, server, link, pipeline): the current
  ``host:port``, a refusal in plain words with "Save without testing", then a change;
* Settings lists the cameras with their state, details folded away.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from tests.integration import test_aspnet_server as server_tests
from tests.integration.test_aspnet_server import aspnet
from tests.integration.test_dashboard import NO_VALUE, WIDTHS, Browser, edge, feed, sign_in

from restaurant_ai.core.paths import project_root

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

built = server_tests.built  # the server, built once for the module
SHOTS = project_root() / "reports" / "screenshots" / "3.17"
PAGES = {"live": "/", "analytics": "/analytics", "layout": "/layout", "settings": "/settings"}
BACKGROUND = {"light": "rgb(255, 255, 255)", "dark": "rgb(10, 10, 10)"}


def system(browser: Browser, scheme: str) -> None:
    browser.call(
        "Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}]
    )


def choose_theme(browser: Browser, mode: str) -> None:
    browser.js("document.querySelector('#theme-menu summary').click()")
    browser.js(f"document.querySelector('#theme-menu [data-theme={mode}]').click()")
    browser.wait("!document.getElementById('theme-menu').open")


def background(browser: Browser) -> str:
    return str(browser.js("getComputedStyle(document.body).backgroundColor"))


def no_sideways_scrolling(browser: Browser, where: str) -> None:
    overflow = browser.js(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )
    assert not overflow, f"horizontal scrolling: {where}"


def test_theme_pages_and_the_camera_address(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        stop = threading.Event()
        feeder = feed(url, stop, network_camera=True)
        try:
            with edge(tmp_path) as browser:
                system(browser, "light")
                browser.call("Page.navigate", url=f"{url}/")
                browser.wait("document.readyState === 'complete'")
                browser.screenshot(SHOTS / "login-light.png", *WIDTHS["desktop"])
                sign_in(browser, url)
                browser.wait("document.getElementById('connection').textContent === 'Live'", 30)
                browser.wait("document.querySelectorAll('#tables .tcard').length > 0", 30)
                browser.wait(f"document.getElementById('s-people').textContent !== '{NO_VALUE}'")

                # the typeface and the theme
                assert browser.js(
                    "document.fonts.ready.then(() => document.fonts.check('14px Geist'))"
                )
                assert "Geist" in browser.js("getComputedStyle(document.body).fontFamily")
                assert browser.js("document.documentElement.dataset.theme") == "system"
                assert background(browser) == BACKGROUND["light"]
                system(browser, "dark")  # "System" follows the computer's setting
                browser.wait("document.documentElement.classList.contains('dark')")
                assert background(browser) == BACKGROUND["dark"]
                choose_theme(browser, "light")  # a choice wins over the system
                assert background(browser) == BACKGROUND["light"]
                assert browser.js("localStorage.getItem('theme')") == "light"
                checked = browser.js(
                    "[...document.querySelectorAll('#theme-menu [data-theme]')]"
                    ".map(b => b.dataset.theme + ':' + b.getAttribute('aria-checked'))"
                )
                assert checked == ["light:true", "dark:false", "system:false"], checked
                choose_theme(browser, "dark")
                assert background(browser) == BACKGROUND["dark"]
                browser.call("Page.reload")  # remembered, and applied before the page is drawn
                browser.wait("document.readyState === 'complete'")
                assert browser.js("document.documentElement.classList.contains('dark')")

                # the Live page: four figures, cameras, video, map, tables; nothing technical
                browser.wait("document.querySelectorAll('#tables .tcard').length > 0", 30)
                labels = browser.js(
                    "[...document.querySelectorAll('.summary .label')].map(l => l.textContent)"
                )
                assert labels == ["People now", "Free tables", "Tables in use", "How full"]
                page = str(browser.js("document.querySelector('main').innerText"))
                for word in ("pipeline", "Pipeline", "faces blurred", "frames/s", "layout_hash"):
                    assert word not in page, word

                # the camera address, end to end
                browser.wait(
                    "!document.getElementById('address-open').classList.contains('hidden')", 30
                )
                browser.js("document.getElementById('address-open').click()")
                browser.wait("document.getElementById('address-dialog').open")
                browser.wait("document.querySelectorAll('#address-cameras button').length === 1")
                assert browser.js(
                    "document.getElementById('address-cameras').classList.contains('hidden')"
                )  # one network camera: no list to choose from
                assert browser.js("document.getElementById('address-input').value") == (
                    "192.168.1.23:554"
                )
                assert "not-a-password" not in browser.js("document.body.innerHTML")
                assert browser.js(
                    "!document.getElementById('address-start-row').classList.contains('hidden')"
                )  # the camera is off: it can be turned on
                for mode in ("dark", "light"):
                    choose_theme(browser, mode)
                    browser.screenshot(SHOTS / f"address-dialog-{mode}.png", *WIDTHS["desktop"])

                def submit(typed: str) -> str:
                    browser.js(
                        f"document.getElementById('address-input').value = {json.dumps(typed)}"
                    )
                    browser.js("document.getElementById('address-form').requestSubmit()")
                    browser.wait(
                        "['ok','bad'].some(k => "
                        "document.getElementById('address-result').classList.contains(k))",
                        30,
                    )
                    return str(browser.js("document.getElementById('address-result').textContent"))

                refused = submit("192.0.2.5")
                assert refused == "No picture from 192.0.2.5:554.", refused
                assert browser.js("!document.getElementById('address-anyway').hidden")
                assert len(browser.errors) == 1 and "422" in browser.errors[0], browser.errors
                browser.errors.clear()  # the refusal (422) was the point
                browser.screenshot(SHOTS / "address-refused-light.png", *WIDTHS["desktop"])
                changed = submit("192.168.1.40")
                assert changed.startswith("Saved: 192.168.1.40:554"), changed
                browser.wait(
                    "document.querySelector('#address-cameras .addr').textContent"
                    " === '192.168.1.40:554'"
                )
                browser.screenshot(SHOTS / "address-saved-light.png", *WIDTHS["desktop"])
                browser.js("document.getElementById('address-cancel').click()")
                browser.wait("!document.getElementById('address-dialog').open")

                # every page, both themes, desktop; Live also on a phone
                for mode in ("light", "dark"):
                    choose_theme(browser, mode)
                    for name, path in PAGES.items():
                        browser.call("Page.navigate", url=f"{url}{path}")
                        browser.wait("document.readyState === 'complete'")
                        if name == "live":
                            browser.wait(
                                "document.querySelectorAll('#tables .tcard').length > 0", 30
                            )
                        if name == "settings":
                            browser.wait(
                                "document.querySelectorAll('#camera-health .pill').length > 0", 30
                            )
                        assert background(browser) == BACKGROUND[mode], (name, mode)
                        browser.screenshot(SHOTS / f"{name}-{mode}.png", *WIDTHS["desktop"])
                        no_sideways_scrolling(browser, f"{name} {mode}")
                    browser.call("Page.navigate", url=f"{url}/")
                    browser.wait("document.querySelectorAll('#tables .tcard').length > 0", 30)
                    browser.screenshot(SHOTS / f"live-phone-{mode}.png", *WIDTHS["phone"])
                    no_sideways_scrolling(browser, f"live phone {mode}")
                    browser.screenshot(SHOTS / f"live-tablet-{mode}.png", *WIDTHS["tablet"])

                # Settings: each camera with its state in words; details folded away
                browser.call("Page.navigate", url=f"{url}/settings")
                browser.wait("document.querySelectorAll('#camera-health .pill').length > 0", 30)
                assert browser.js(
                    "[...document.querySelectorAll('#camera-health details')].every(d => !d.open)"
                )
                assert browser.js(
                    "document.getElementById('camera-health').innerText.includes('On')"
                )
                assert browser.errors == [], browser.errors
        finally:
            stop.set()
            feeder.join(30)
    assert (SHOTS / "live-dark.png").stat().st_size > 10_000
