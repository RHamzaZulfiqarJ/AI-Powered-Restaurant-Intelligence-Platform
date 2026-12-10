"""Module 3.15 — the layout editor and the Settings page with the real server.

Opt-in (needs the .NET SDK; the page tests also need Edge):
``pytest -m integration tests/integration/test_editor_settings.py``.

* **Plan acceptance, with the real pipeline** (camera service on a synthetic clip, a fake
  detector that seats one guest on table T1, the bridge): a table moved through the
  server is used by the pipeline at once — its live output changes (the guest is no
  longer seated at T1) — an invalid layout is refused with a reason, and going back to
  the configured layout restores the live output.
* **The editor in Edge** (the 3.8 simulator as the pipeline): drag a table, save, see
  "in use"; a wrong value blocks saving with a reason; draw a table and undo; back to
  the automatic layout.
* **The Settings page in Edge:** switch an alert off, change values, a value out of range
  is explained, save, defaults, users.

Screenshots in ``reports/screenshots/3.15/`` (git-ignored).
"""

from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.integration import test_aspnet_server as server_tests
from tests.integration.test_aspnet_server import ADMIN, ADMIN_PASSWORD, KEY, PIPELINE, aspnet
from tests.integration.test_dashboard import WIDTHS, Browser, edge, feed, sign_in

from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.bridge.commands import CommandHandler
from restaurant_ai.bridge.config import BridgeConfig
from restaurant_ai.core.paths import project_root

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

built = server_tests.built
SHOTS = project_root() / "reports" / "screenshots" / "3.15"


def admin(url: str) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=60)
    r = client.post("/api/v1/auth/login", json={"user_name": ADMIN, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return client


def flat(polygon: list[list[float]]) -> list[float]:
    return [v for point in polygon for v in point]


def wait_for(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, f"not reached in {timeout} s: {what}"
        time.sleep(0.2)


# ------------------------------------------------------------------ the real pipeline


@contextmanager
def bridge_running(bridge: Bridge) -> Iterator[None]:
    """The bridge on its own event loop for the whole block (it answers commands)."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    asyncio.run_coroutine_threadsafe(bridge.start(), loop).result(30)
    try:
        yield
    finally:
        asyncio.run_coroutine_threadsafe(bridge.stop(), loop).result(30)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)


def live_camera(web: httpx.Client) -> dict[str, Any] | None:
    cameras = web.get("/api/v1/live", params={"camera_id": "cam01"}).json()["cameras"]
    return cameras[0] if cameras else None


def seated(web: httpx.Client, table: str) -> int | None:
    camera = live_camera(web)
    for t in (camera or {}).get("tables", []):
        if t["table"] == table:
            return int(t["seated_now"])
    return None


def moved(layout: dict[str, Any], table: str, dy: float) -> dict[str, Any]:
    """The layout with ``table`` and its seats moved up by ``dy`` (as the editor does)."""
    out = copy.deepcopy(layout)
    t = next(x for x in out["tables"] if x["id"] == table)
    shapes = [t["polygon"], *(s["polygon"] for s in t["seats"])]
    dy = max(dy, -min(y for shape in shapes for _, y in shape))  # stay in the picture
    for shape in shapes:
        for point in shape:
            point[1] = round(point[1] + dy, 5)
    return out


def test_a_table_moved_through_the_server_changes_the_live_output(
    built: Path, tmp_path: Path
) -> None:
    from tests.unit.test_api import make_context
    from tests.unit.test_commands import base_layout, make_service

    service = make_service(tmp_path)  # the guest sits on T1's booth seat, at (0.70, 0.33)
    ctx = make_context(tmp_path / "db.sqlite", base_layout(), {"cam01": service})
    try:
        with aspnet(tmp_path, built) as (url, _):
            cfg = BridgeConfig(
                version=1,
                enabled=True,
                server_url=url,
                pipeline_id=PIPELINE,
                poll_interval_s=0.05,
                live_interval_s=0.05,
            )
            commands = CommandHandler(ctx, overrides_dir=tmp_path / "overrides")
            bridge = Bridge(cfg, ctx, KEY, timezone="UTC", commands=commands)
            with bridge_running(bridge):
                web = admin(url)
                wait_for(lambda: seated(web, "T1") == 1, 30, "the guest seated at T1")
                # the live link can be faster than the first batch that stores the camera
                start = wait_for(
                    lambda: (
                        (r := web.get("/api/v1/cameras/cam01/layout")).status_code == 200
                        and r.json()["current"]
                        and r.json()
                    ),
                    30,
                    "the camera and its layout stored",
                )
                assert start["can_edit"]
                configured = start["current"]["layout_hash"]
                assert configured == base_layout().content_hash()

                # move T1 (with its seats) away from the guest, through the server
                layout = moved(start["current"]["layout"], "T1", -0.2)
                answer = web.post(
                    "/api/v1/cameras/cam01/commands",
                    json={"name": "set_layout_override", "args": {"layout": layout}},
                ).json()
                assert answer["status"] == "done", answer
                assert answer["result"]["applied"] is True
                edited = answer["result"]["layout_hash"]
                wait_for(
                    lambda: (live_camera(web) or {}).get("layout_hash") == edited,
                    20,
                    "the live state uses the edited layout",
                )
                wait_for(lambda: seated(web, "T1") == 0, 20, "nobody seated at the moved T1")
                current = wait_for(
                    lambda: (
                        (r := web.get("/api/v1/cameras/cam01/layout").json())["current"][
                            "layout_hash"
                        ]
                        == edited
                        and r
                    ),
                    20,
                    "the edited version stored",
                )
                t1 = next(t for t in current["current"]["layout"]["tables"] if t["id"] == "T1")
                expected = next(t for t in layout["tables"] if t["id"] == "T1")
                assert flat(t1["polygon"]) == pytest.approx(flat(expected["polygon"]))
                assert current["current"]["source"] == "hand-drawn"
                change = current["changes"][0]
                assert (change["command"], change["status"], change["user"]) == (
                    "set_layout_override",
                    "done",
                    ADMIN,
                )
                tables = web.get("/api/v1/tables", params={"camera_id": "cam01"}).json()
                shown = next(t for t in tables[0]["tables"] if t["table_id"] == "T1")
                assert flat(shown["polygon"]) == pytest.approx(
                    flat(expected["polygon"])
                )  # dashboard map

                # an invalid layout is refused with the pipeline's reason; nothing changes
                bad = copy.deepcopy(layout)
                bad["tables"][0]["polygon"][0] = [1.5, 0.2]
                refused = web.post(
                    "/api/v1/cameras/cam01/commands",
                    json={"name": "set_layout_override", "args": {"layout": bad}},
                ).json()
                assert refused["status"] == "refused" and refused["code"] == "invalid_layout"
                assert "normalised" in refused["message"], refused
                assert (live_camera(web) or {}).get("layout_hash") == edited

                # back to the configured layout: the guest is seated at T1 again
                back = web.post(
                    "/api/v1/cameras/cam01/commands", json={"name": "clear_layout_override"}
                ).json()
                assert back["status"] == "done", back
                wait_for(
                    lambda: (live_camera(web) or {}).get("layout_hash") == configured,
                    20,
                    "the configured layout in use again",
                )
                wait_for(lambda: seated(web, "T1") == 1, 20, "the guest seated at T1 again")
                after = web.get("/api/v1/cameras/cam01/layout").json()
                assert after["current"]["layout_hash"] == configured  # not the newer edit
                assert [c["status"] for c in after["changes"][:3]] == ["done", "refused", "done"]
    finally:
        service.stop()


# ------------------------------------------------------------------ the editor in Edge


def drag(browser: Browser, start: tuple[float, float], end: tuple[float, float]) -> None:
    """Press, move in steps, release (real mouse events, so the page sees pointer events)."""
    (x0, y0), (x1, y1) = start, end
    browser.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
    browser.call(
        "Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", clickCount=1
    )
    for i in range(1, 9):
        browser.call(
            "Input.dispatchMouseEvent",
            type="mouseMoved",
            x=x0 + (x1 - x0) * i / 8,
            y=y0 + (y1 - y0) * i / 8,
            button="left",
            buttons=1,
        )
    browser.call(
        "Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", clickCount=1
    )


def center(browser: Browser, selector: str) -> tuple[float, float]:
    box = browser.js(
        f"(() => {{ const r = document.querySelector({json.dumps(selector)})"
        ".getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()"
    )
    return float(box[0]), float(box[1])


def set_field(browser: Browser, label: str, value: str) -> None:
    browser.js(
        "(() => { const f = [...document.querySelectorAll('#panel label.field')]"
        f".find(l => l.firstChild.textContent === {json.dumps(label)}).querySelector('input');"
        f" f.value = {json.dumps(value)}; f.dispatchEvent(new Event('change')); }})()"
    )


def no_overflow(browser: Browser, name: str, page: str) -> None:
    for size, (width, height) in WIDTHS.items():
        browser.screenshot(SHOTS / f"{page}-{size}.png", width, height)
        overflow = browser.js(
            "document.documentElement.scrollWidth > document.documentElement.clientWidth"
        )
        assert not overflow, f"{name}: horizontal scrolling at {size} width"
    browser.call(
        "Emulation.setDeviceMetricsOverride",
        width=1440,
        height=1000,
        deviceScaleFactor=1,
        mobile=False,
    )


def test_the_editor_moves_a_table_and_the_pipeline_uses_it(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        stop = threading.Event()
        feeder = feed(url, stop)
        try:
            web = admin(url)
            wait_for(lambda: web.get("/api/v1/cameras").json(), 30, "the camera known")
            automatic = wait_for(
                lambda: web.get("/api/v1/cameras/cam01/layout").json()["current"], 30, "a layout"
            )["layout_hash"]
            with edge(tmp_path) as browser:
                browser.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=1440,
                    height=1000,
                    deviceScaleFactor=1,
                    mobile=False,
                )
                sign_in(browser, url, "/layout")
                browser.wait(
                    "document.querySelectorAll('#canvas polygon.shape-table').length > 0", 30
                )
                browser.wait("!!E.picture", 30)  # the simulator answers reference_picture
                browser.errors.clear()  # the video snapshot answers 503 on purpose (no camera)

                # drag table A1: the first click on its seats takes the whole table
                before = browser.js("E.layout.tables.find(t => t.id === 'A1')")
                x, y = center(browser, '#canvas polygon.shape-table[data-id="A1"]')
                drag(browser, (x, y), (x + 60, y + 30))
                after = browser.js("E.layout.tables.find(t => t.id === 'A1')")
                dx = after["polygon"][0][0] - before["polygon"][0][0]
                dy = after["polygon"][0][1] - before["polygon"][0][1]
                assert dx > 0.01 and dy > 0.01, (dx, dy)
                for b, a in zip(before["seats"], after["seats"], strict=True):  # seats came along
                    assert a["polygon"][0][0] - b["polygon"][0][0] == pytest.approx(dx, abs=1e-4)
                assert browser.js("E.selection.kind") == "table"
                assert "Unsaved" in browser.js("document.getElementById('status').textContent")
                browser.screenshot(SHOTS / "editor-moved.png", 1440, 1000)

                # save: checked by the pipeline, then in use
                browser.js("document.getElementById('save').click()")
                browser.wait("document.getElementById('status').textContent.includes('in use')", 45)
                tables = web.get("/api/v1/tables", params={"camera_id": "cam01"}).json()
                shown = next(t for t in tables[0]["tables"] if t["table_id"] == "A1")
                assert flat(shown["polygon"]) == pytest.approx(flat(after["polygon"]))
                live_hash = web.get("/api/v1/live").json()["cameras"][0]["layout_hash"]
                assert live_hash == tables[0]["layout_hash"] != automatic
                assert browser.js("E.server.current.source") == "hand-drawn"
                assert "Saved by admin" in browser.js(
                    "document.getElementById('panel').textContent"
                )

                # a wrong value: explained next to the table, Save blocked; undo
                x, y = center(browser, '#canvas polygon.shape-table[data-id="A2"]')
                drag(browser, (x, y), (x, y))  # a click
                browser.wait("E.selection && E.selection.id === 'A2'")
                set_field(browser, "Capacity", "0")
                problems = browser.wait("document.querySelector('#panel .problems')?.textContent")
                assert "Capacity of A2" in problems
                assert browser.js("document.getElementById('save').disabled")
                browser.js("document.getElementById('undo').click()")
                browser.wait("!document.querySelector('#panel .problems')")

                # a click on a seat of the selected table selects the seat
                x, y = center(browser, '#canvas polygon.seat[data-id^="A2"]')
                drag(browser, (x, y), (x, y))
                assert browser.js("E.selection.kind") == "seat"

                # draw a new table, then undo it
                browser.js("document.querySelector('.tool[data-tool=table]').click()")
                box = browser.js(
                    "(() => { const r = document.getElementById('canvas').getBoundingClientRect();"
                    " return [r.x, r.y, r.width, r.height]; })()"
                )
                drag(
                    browser,
                    (box[0] + box[2] * 0.03, box[1] + box[3] * 0.05),
                    (box[0] + box[2] * 0.15, box[1] + box[3] * 0.2),
                )
                added = browser.wait("E.layout.tables.find(t => t.id === 'T1')")
                assert len(added["seats"]) == 4
                assert "Table T1" in browser.js("document.getElementById('panel').textContent")
                browser.screenshot(SHOTS / "editor-new-table.png", 1440, 1000)
                browser.js("document.getElementById('undo').click()")
                assert not browser.js("E.layout.tables.some(t => t.id === 'T1')")

                # back to the automatic layout (asks once more, in place)
                browser.js("document.querySelector('details.more').open = true")
                browser.js("document.getElementById('to-auto').click()")
                browser.js("document.getElementById('to-auto').click()")
                browser.wait("document.getElementById('status').textContent.includes('in use')", 45)
                current = web.get("/api/v1/cameras/cam01/layout").json()["current"]
                live_hash = web.get("/api/v1/live").json()["cameras"][0]["layout_hash"]
                # automatic discovery goes on refining while the recording plays: the newest
                # automatic version, the one the live state names
                assert (current["layout_hash"], current["source"]) == (live_hash, "automatic")

                no_overflow(browser, "editor", "editor")
                browser.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "light"}],
                )
                browser.screenshot(SHOTS / "editor-desktop-light.png", 1440, 1000)
                assert browser.errors == [], browser.errors
        finally:
            stop.set()
            feeder.join(30)


# ------------------------------------------------------------------ the Settings page in Edge


def test_the_settings_page(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built) as (url, _):
        web = admin(url)
        with edge(tmp_path) as browser:
            browser.call(
                "Emulation.setDeviceMetricsOverride",
                width=1440,
                height=1000,
                deviceScaleFactor=1,
                mobile=False,
            )
            sign_in(browser, url, "/settings")
            browser.wait("document.querySelectorAll('#alert-settings .setting').length === 6")
            assert browser.js("document.getElementById('save-bar').classList.contains('hidden')")

            def change(key: str, value: str) -> None:
                browser.js(
                    f"(() => {{ const i = document.getElementById('set-{key}');"
                    f" i.value = {json.dumps(value)}; i.dispatchEvent(new Event('change')); }})()"
                )

            def count() -> str:
                return str(browser.js("document.getElementById('save-count').textContent"))

            browser.js("document.querySelector('label[for=set-long_occupancy_enabled]').click()")
            browser.wait("document.getElementById('save-count').textContent === '1 unsaved change'")
            assert browser.js(
                "document.getElementById('set-long_occupancy_minutes').closest('.setting')"
                ".classList.contains('off')"
            )
            change("needs_cleaning_minutes", "15")
            assert count() == "2 unsaved changes"
            change("link_lost_seconds", "2")  # out of range: explained, not taken
            error = browser.wait("document.querySelector('#alert-settings .alert')?.textContent")
            assert error == "Between 5 and 3600 s"
            assert count() == "2 unsaved changes"
            change("link_lost_seconds", "20")
            assert count() == "3 unsaved changes"
            assert not browser.js("document.querySelector('#alert-settings .alert')")
            browser.screenshot(SHOTS / "settings-unsaved.png", 1440, 1000)

            browser.js("document.getElementById('settings-save').click()")
            browser.wait(
                "document.getElementById('alerts-updated').textContent.startsWith('Saved')"
            )
            saved = web.get("/api/v1/settings/alerts").json()
            assert saved["values"]["long_occupancy_enabled"] is False
            assert saved["values"]["needs_cleaning_minutes"] == 15
            assert saved["values"]["link_lost_seconds"] == 20
            assert sorted(saved["changed"]) == [
                "link_lost_seconds",
                "long_occupancy_enabled",
                "needs_cleaning_minutes",
            ]
            assert browser.js("document.getElementById('save-bar').classList.contains('hidden')")

            # a changed value offers its default; discard drops unsaved edits
            browser.js(
                "document.getElementById('set-needs_cleaning_minutes').closest('.control')"
                ".querySelector('button.link').click()"
            )
            assert count() == "1 unsaved change"
            assert browser.js("document.getElementById('set-needs_cleaning_minutes').value") == "10"
            browser.js("document.getElementById('settings-discard').click()")
            assert browser.js("document.getElementById('save-bar').classList.contains('hidden')")

            # users (admin) live here now
            browser.wait("document.querySelectorAll('#users-list tr').length >= 1")
            assert ADMIN in browser.js("document.getElementById('users-list').textContent")

            no_overflow(browser, "settings", "settings")

            browser.js("document.getElementById('alerts-reset').click()")
            browser.js("document.getElementById('alerts-reset').click()")
            wait_for(
                lambda: web.get("/api/v1/settings/alerts").json()["changed"] == [], 10, "defaults"
            )
            browser.call(
                "Emulation.setEmulatedMedia",
                features=[{"name": "prefers-color-scheme", "value": "light"}],
            )
            browser.screenshot(SHOTS / "settings-desktop-light.png", 1440, 1000)
            assert browser.errors == [], browser.errors
