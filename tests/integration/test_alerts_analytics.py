"""Module 3.14 — alerts and analytics with the real server.

Opt-in (needs the .NET SDK; the page test also needs Edge):
``pytest -m integration tests/integration/test_alerts_analytics.py``.

* **Outage:** the 3.8 simulator's ``outage`` scenario drops the pipeline's connection
  from 30 % to 50 % of the recording. With the alert thresholds shortened by
  configuration, a ``link_lost`` alert must be raised during the outage and cleared when
  the pipeline reconnects — once, not repeatedly.
* **Analytics:** after the whole recording is stored, the summary must agree with
  figures worked out independently here, straight from the server's database.
* **Pages:** the dashboard shows the alert while it lasts (and it can be acknowledged);
  the analytics page shows the same figures as the API, without script errors or
  sideways scrolling (screenshots in ``reports/screenshots/3.14/``, git-ignored).
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.integration import test_aspnet_server as server_tests
from tests.integration.test_aspnet_server import (
    ADMIN,
    ADMIN_PASSWORD,
    PIPELINE,
    RECORDING,
    ServerDb,
    aspnet,
    expected,
    stored,
)
from tests.integration.test_dashboard import WIDTHS, edge, feed, sign_in

from restaurant_ai.contract.recording import Recording
from restaurant_ai.core.paths import project_root

pytestmark = [pytest.mark.integration, pytest.mark.dotnet]

built = server_tests.built
SHOTS = project_root() / "reports" / "screenshots" / "3.14"
FAST_ALERTS = {"Alerts__LinkLostSeconds": "2", "Alerts__CheckIntervalSeconds": "0.5"}
SPEED = 3  # the 179 s recording in 60 s: the outage lasts about 12 s
DAY = {"from": "2026-12-09T00:00:00Z", "to": "2026-12-10T00:00:00Z"}  # the recording's day


def admin(url: str) -> httpx.Client:
    client = httpx.Client(base_url=url, timeout=10)
    r = client.post("/api/v1/auth/login", json={"user_name": ADMIN, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, r.text
    return client


def link_lost(client: httpx.Client) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = client.get("/api/v1/alerts?active=false").json()
    return [a for a in alerts if a["type"] == "link_lost"]


def wait_for(check: Any, timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        assert time.monotonic() < deadline, f"not reached in {timeout} s: {what}"
        time.sleep(0.25)


def all_stored(db: ServerDb) -> bool:
    return stored(db) == expected(Recording.load(RECORDING))


def test_an_outage_raises_link_lost_and_reconnecting_clears_it(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built, **FAST_ALERTS) as (url, db):
        stop = threading.Event()
        feeder = feed(url, stop, scenario="outage", speed=SPEED)
        try:
            client = admin(url)
            raised = wait_for(lambda: link_lost(client), 60, "link_lost raised")
            assert len(raised) == 1 and raised[0]["active"], raised
            assert raised[0]["severity"] == "critical" and raised[0]["pipeline_id"] == PIPELINE
            cleared = wait_for(
                lambda: [a for a in link_lost(client) if not a["active"]], 60, "link_lost cleared"
            )
            assert len(cleared) == 1, cleared
            assert [a for a in link_lost(client) if a["active"]] == []
            wait_for(lambda: all_stored(db), 90, "the whole recording stored")
            assert len(link_lost(client)) == 1  # one outage, one alert
            summary = client.get("/api/v1/analytics/summary", params=DAY).json()
        finally:
            stop.set()
            feeder.join(30)
        log = (tmp_path / "server.log").read_text(encoding="utf-8")
        assert "Alert raised: Camera system restaurant-01: no connection" in log
        assert "Alert cleared" in log
        assert_matches_the_database(summary, db)


def assert_matches_the_database(summary: dict[str, Any], db: ServerDb) -> None:
    """The summary against figures worked out here from the stored rows."""
    sessions = db.rows("Sessions")
    statuses: dict[str, int] = {}
    for row in sessions:
        statuses[row["Status"]] = statuses.get(row["Status"], 0) + 1
    hours = [
        (r["TableId"], r["InUseSeconds"], r["UnobservedSeconds"], r["GuestSeconds"])
        for r in db.rows("HourlyMetrics")
    ]
    newest = max(
        db.rows("LayoutVersions"),
        key=lambda r: (datetime.fromisoformat(r["CreatedAt"]), r["Id"]),
    )
    layout = json.loads(newest["LayoutJson"])
    s = summary["sessions"]
    assert s["open"] == statuses.get("open", 0)
    assert s["completed"] + s["short_excluded"] == statuses.get("completed", 0)
    assert s["abandoned"] == statuses.get("abandoned", 0)

    observed = sum(max(0.0, 3600 - u) for _, _, u, _ in hours)
    in_use = sum(i for _, i, _, _ in hours)
    assert hours and observed > 0
    assert summary["turnover"]["table_hours_observed"] == pytest.approx(observed / 3600, abs=0.01)
    assert summary["utilisation"]["time"] == pytest.approx(in_use / observed, abs=1e-4)

    # seat use from tables of the newest layout (the recording's tables keep their names)
    seats = {t["id"]: len(t.get("seats") or []) for t in layout["tables"]}
    known = [(t, u, g) for t, _, u, g in hours if seats.get(t)]
    if known:
        guest = sum(g for _, _, g in known)
        capacity = sum(seats[t] * max(0.0, 3600 - u) for t, u, _ in known)
        assert summary["utilisation"]["seats"] == pytest.approx(guest / capacity, abs=1e-3)
    assert summary["timezone"] and summary["heatmap"], summary


def test_the_pages_show_the_alert_and_the_analytics(built: Path, tmp_path: Path) -> None:
    with aspnet(tmp_path, built, **FAST_ALERTS) as (url, db):
        stop = threading.Event()
        feeder = feed(url, stop, scenario="outage", speed=SPEED)
        try:
            with edge(tmp_path) as browser:
                sign_in(browser, url)
                browser.wait("document.getElementById('connection').textContent === 'Live'", 30)

                # the outage: the alert bar appears, can be acknowledged, then goes away
                browser.wait("!!document.querySelector('#alerts .alert-item.sev-critical')", 60)
                text = browser.js("document.getElementById('alerts').textContent")
                # 3.17: a coloured dot, and a word for screen readers
                assert "Urgent" in text and "no connection" in text, text
                browser.screenshot(SHOTS / "alert-desktop.png", *WIDTHS["desktop"])
                browser.js("document.querySelector('#alerts .alert-item button').click()")
                browser.wait("document.getElementById('alerts').textContent.includes('seen by')")
                browser.wait("document.getElementById('alerts').classList.contains('hidden')", 60)

                # the analytics page, once the whole recording is stored
                wait_for(lambda: all_stored(db), 90, "the whole recording stored")
                browser.call("Page.navigate", url=f"{url}/analytics")
                browser.wait(
                    "document.getElementById('f-status').textContent.startsWith('Updated')"
                )
                shown, from_api = browser.js(
                    """(async () => {
                        const p = period();
                        const r = await api(`/api/v1/analytics/summary?from=${
                            encodeURIComponent(p.from)}&to=${encodeURIComponent(p.to)}`);
                        return [
                          ['a-sessions', 'a-average', 'a-time']
                            .map(id => document.getElementById(id).textContent),
                          [String(r.sessions.completed), duration(r.sessions.average_seconds),
                           percent(r.utilisation.time)],
                        ];
                    })()"""
                )
                assert shown == from_api
                rows = browser.js("document.querySelectorAll('#heatmap rect').length")
                assert rows % 7 == 0 and rows > 0, rows
                history = browser.js("document.getElementById('alert-history').textContent")
                assert "no connection" in history and ADMIN in history, history

                for name, (width, height) in WIDTHS.items():
                    browser.screenshot(SHOTS / f"analytics-{name}.png", width, height)
                    overflow = browser.js(
                        "document.documentElement.scrollWidth"
                        " > document.documentElement.clientWidth"
                    )
                    assert not overflow, f"horizontal scrolling at {name} width"
                browser.call(
                    "Emulation.setEmulatedMedia",
                    features=[{"name": "prefers-color-scheme", "value": "light"}],
                )
                browser.screenshot(SHOTS / "analytics-desktop-light.png", *WIDTHS["desktop"])
                assert browser.errors == [], browser.errors
        finally:
            stop.set()
            feeder.join(30)
