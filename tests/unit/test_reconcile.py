"""Module 3.16 — comparing the server with the pipeline's history (contract/reconcile.py).

The history is the 3.3 engine run (a guest sits at T1, leaves, comes back); the real bridge
delivers it to the contract's reference server, whose stored messages stand in for the
ASP.NET Core server's rows. Checked: a complete delivery matches, undelivered changes make
the comparison inconclusive, and a missing, changed or extra row is reported as such.
"""

from __future__ import annotations

import copy
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from restaurant_ai.bridge.bridge import Bridge
from restaurant_ai.contract.reconcile import (
    APPEND_ONLY,
    TYPES,
    compare,
    expected_messages,
    key_of,
    pending_changes,
    report,
    stored_messages,
)
from restaurant_ai.contract.reference_server import ReferenceServer
from tests.unit import test_bridge
from tests.unit.test_bridge import KEY, PIPELINE, config, run_bridge

history = test_bridge.history
layout = test_bridge.layout
db = test_bridge.db
context = test_bridge.context
server = test_bridge.server
url = test_bridge.url


def as_rows(server: ReferenceServer) -> dict[str, list[dict[str, Any]]]:
    """The reference server's messages shaped like the ASP.NET Core server's stored rows:
    snake_case fields, its own numeric id, and the message's id as message_id."""
    store = server.stores[PIPELINE]
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in TYPES}
    messages = [*store.appended.values(), *store.upserts.values()]
    for number, m in enumerate(messages, start=1):
        row = m.model_dump(mode="json")
        row["message_id"], row["id"] = row["id"], number
        out[m.type].append(row)
    return out


@pytest.fixture
def delivered(db: Path, context: Any, server: ReferenceServer, url: str) -> dict[str, Any]:
    run_bridge(Bridge(config(url), context, KEY, timezone="UTC"))
    return as_rows(server)


def test_a_complete_delivery_matches(db: Path, delivered: dict[str, Any]) -> None:
    expected = expected_messages(db)
    result = compare(expected, delivered, pending_changes(db))
    assert result.ok and result.settled, report(result)
    counts = {r.type: (r.expected, r.stored) for r in result.results}
    assert counts["state_change"][0] > 0 and counts["session"][0] > 0  # a real history
    for kind in (*APPEND_ONLY, "run", "session", "hourly_metrics"):
        assert counts[kind][0] == counts[kind][1], (kind, counts[kind])
    assert "Everything in the pipeline's history is on the server" in report(result)


def test_changes_not_yet_confirmed_are_left_out_not_missing(db: Path) -> None:
    pending = pending_changes(db)
    assert pending > 0  # nothing was ever delivered from this copy
    expected = expected_messages(db)
    assert all(not rows for rows in expected.values())  # nothing confirmed: nothing to compare
    result = compare(expected, {}, pending)
    assert result.ok and not result.settled
    assert f"{pending} change(s) after the last confirmation are still on their way" in report(
        result
    )


def test_a_row_changed_after_delivery_waits_for_its_next_confirmation(
    db: Path, delivered: dict[str, Any]
) -> None:
    from restaurant_ai.database import Repository

    repo = Repository.open(db)  # one more health report after everything was delivered
    try:
        repo.record_health("cam01", datetime(2027, 1, 1, tzinfo=UTC), "connected", fps=3.0)
    finally:
        repo.close()
    result = compare(expected_messages(db), delivered, pending_changes(db))
    assert result.ok and result.pending == 1  # not "missing": still on its way


def test_missing_changed_and_extra_rows_are_told_apart(db: Path, delivered: dict[str, Any]) -> None:
    stored = copy.deepcopy(delivered)
    lost = stored["state_change"].pop()  # never arrived
    completed = next(s for s in stored["session"] if s["status"] == "completed")
    completed["status"], completed["ended_at"] = "open", None  # an outdated revision
    stored["layout_version"].append(stored["layout_version"][0] | {"message_id": "only-on-server"})

    result = compare(expected_messages(db), stored, 0)
    by_type = {r.type: r for r in result.results}
    assert not result.ok
    assert by_type["state_change"].missing == [lost["message_id"]]
    assert {d.split(": ")[1].split(" ")[0] for d in by_type["session"].different} == {
        "status",
        "ended_at",
    }
    assert by_type["layout_version"].extra == 1 and by_type["layout_version"].ok  # pruned here
    text = report(result)
    assert f"missing state_change: {lost['message_id']}" in text
    assert "only on the server" in text


def test_a_server_rows_own_id_is_not_the_message_id() -> None:
    row = {"id": 17, "message_id": "abc", "camera_id": "20261210"}
    assert key_of("state_change", row) == ("abc",)
    assert key_of("camera", row) == ("20261210",)  # an id that looks like a date stays text


def test_stored_rows_are_read_page_by_page() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fetch(path: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((path, params))
        if path.endswith("/state_change") and "after_id" not in params:
            return {"items": [{"n": 1}], "truncated": True, "next_after_id": 5}
        if path.endswith("/state_change"):
            return {"items": [{"n": 2}], "truncated": False, "next_after_id": None}
        return {"items": [], "truncated": False, "next_after_id": None}

    rows = stored_messages(fetch, "restaurant-01")
    assert rows["state_change"] == [{"n": 1}, {"n": 2}]
    assert Counter(p.rsplit("/", 1)[1] for p, _ in calls)["state_change"] == 2
    assert (
        "/api/v1/pipelines/restaurant-01/stored/state_change",
        {"limit": 5000, "after_id": 5},
    ) in calls
    assert set(rows) == set(TYPES)
