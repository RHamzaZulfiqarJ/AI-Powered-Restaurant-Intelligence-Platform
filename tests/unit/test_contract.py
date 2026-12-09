"""Module 3.7 — the pipeline contract (Python ↔ ASP.NET Core).

* The files in ``contracts/v1/`` are exactly what the code generates (no drift).
* Every example validates against its JSON Schema and parses back to the same value.
* A real history database (engine run of the 3.3 fixture) converts into messages
  that validate against the schemas: every row, stable and unique ids.
* The live state the API serves validates as a ``live`` link message.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import TypeAdapter, ValidationError

from restaurant_ai.api.models import LiveMessage
from restaurant_ai.api.routes.occupancy import occupancy_now
from restaurant_ai.camera.config import CameraConfig, RtspSourceConfig
from restaurant_ai.camera.types import CameraStatus
from restaurant_ai.contract import convert
from restaurant_ai.contract.export import EXAMPLE_SCHEMA, T0, examples, files, schemas
from restaurant_ai.contract.v1 import (
    APPEND_ONLY,
    CONTRACT_VERSION,
    UPSERT,
    BatchResult,
    Command,
    EventBatch,
    LinkDown,
    LinkUp,
    Live,
)
from restaurant_ai.core.paths import project_root
from restaurant_ai.database import Repository, refresh_hourly_metrics
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.pipeline.service import LiveState
from tests.unit import test_api
from tests.unit.test_api import FakeService, make_context

history = test_api.history  # the 3.3 fixtures: a real history database, the cam01 layout
layout = test_api.layout

CONTRACT_DIR = project_root() / "contracts" / "v1"
PARSERS: dict[str, Callable[[Any], Any]] = {
    "event-batch.schema.json": EventBatch.model_validate,
    "batch-result.schema.json": BatchResult.model_validate,
    "link-up.schema.json": TypeAdapter(LinkUp).validate_python,
    "link-down.schema.json": TypeAdapter(LinkDown).validate_python,
}


def validator(schema_file: str) -> jsonschema.Draft202012Validator:
    schema = schemas()[schema_file]
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


class TestFiles:
    def test_contract_files_are_current(self) -> None:
        """``scripts/export/export_contract.py`` was run after the last model change."""
        expected = files()
        for name, text in expected.items():
            path = CONTRACT_DIR / name
            assert path.exists(), f"missing {name}: run scripts/export/export_contract.py"
            assert path.read_text(encoding="utf-8") == text, f"{name} is out of date"
        on_disk = {p.relative_to(CONTRACT_DIR).as_posix() for p in CONTRACT_DIR.rglob("*.json")}
        assert on_disk == set(expected), "stale files in contracts/v1"

    def test_schemas_are_valid_json_schema(self) -> None:
        for name in schemas():
            validator(name)

    def test_examples_validate_and_round_trip(self) -> None:
        for name, model in examples().items():
            schema_file = EXAMPLE_SCHEMA[name]
            data = json.loads(json.dumps(model.model_dump(mode="json")))
            validator(schema_file).validate(data)
            parsed = PARSERS[schema_file](data)
            assert parsed == model, name

    def test_every_example_type_is_covered(self) -> None:
        batch = examples()["event-batch.json"]
        assert isinstance(batch, EventBatch)
        assert {m.type for m in batch.messages} == set(APPEND_ONLY) | set(UPSERT)
        assert batch.contract == CONTRACT_VERSION


class TestRules:
    def test_state_and_status_names_match_the_code(self) -> None:
        schema = schemas()["event-batch.schema.json"]["$defs"]
        states = set(schema["StateChangeMessage"]["properties"]["to_state"]["enum"])
        assert states == {s.value for s in TableState}
        statuses = set(schema["CameraHealthMessage"]["properties"]["status"]["enum"])
        assert statuses == {s.value for s in CameraStatus}

    def test_sent_messages_have_every_field_and_received_ones_need_only_the_essentials(
        self,
    ) -> None:
        up = schemas()["event-batch.schema.json"]["$defs"]
        for name, definition in up.items():
            if name.endswith("Message"):
                assert set(definition["required"]) == set(definition["properties"]), name
        down = schemas()["link-down.schema.json"]["$defs"]
        assert down["Command"]["required"] == ["type", "command_id", "name", "issued_at"]

    def test_type_is_the_first_field_of_every_message(self) -> None:
        """System.Text.Json (.NET 8) needs the discriminator as the first property."""
        for name, model in examples().items():
            data = json.loads(model.model_dump_json())
            items = data["messages"] if name == "event-batch.json" else [data]
            for item in items:
                if "type" in item:
                    assert next(iter(item)) == "type", (name, list(item)[:3])

    def test_ids_are_stable_and_distinct(self) -> None:
        a = convert.message_id("state_change", "cam01", "T1", "2026-12-09T13:00:00+00:00")
        assert a == convert.message_id("state_change", "cam01", "T1", "2026-12-09T13:00:00+00:00")
        assert a != convert.message_id("state_change", "cam01", "T2", "2026-12-09T13:00:00+00:00")
        assert a != convert.message_id("party_size_change", "cam01", "T1",
                                       "2026-12-09T13:00:00+00:00")  # fmt: skip
        assert convert.message_id("x", None) != convert.message_id("x", "None")

    def test_receivers_ignore_unknown_fields(self) -> None:
        """Minor versions add fields: an older pipeline must still read a newer server."""
        data = {"type": "command", "command_id": "c1", "name": "status",
                "issued_at": T0.isoformat(), "priority": "high"}  # fmt: skip
        command = TypeAdapter(LinkDown).validate_python(data)
        assert isinstance(command, Command) and command.args == {}
        with pytest.raises(ValidationError):  # but not an unknown command
            TypeAdapter(LinkDown).validate_python(data | {"name": "format_disk"})

    def test_camera_message_never_carries_the_address(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = "rtsp://admin:hunter2@10.0.0.9/stream"
        monkeypatch.setenv("CAM01_URL", secret)
        cam = CameraConfig(camera_id="cam01", branch_id="b1", name="Main room",
                           source=RtspSourceConfig(url_env="CAM01_URL"))  # fmt: skip
        text = convert.camera_message(cam, "Asia/Karachi", T0).model_dump_json()
        assert "hunter2" not in text and "10.0.0.9" not in text and "CAM01_URL" not in text
        assert json.loads(text)["source_type"] == "rtsp"


def all_rows(db: Path) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return {
            table: [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
            for table in ("config_versions", "runs", "occupancy_events", "count_events",
                          "occupancy_sessions", "hourly_metrics", "camera_health")
        }  # fmt: skip
    finally:
        conn.close()


class TestRealHistory:
    @pytest.fixture
    def db(self, history: tuple[Path, LiveState], tmp_path: Path) -> Path:
        """A copy of the 3.3 run's database, with hourly figures and camera health
        added as the service would."""
        copy = tmp_path / "history.sqlite"
        shutil.copy(history[0], copy)
        repo = Repository.open(copy)
        try:
            refresh_hourly_metrics(
                repo, "cam01", T0 - timedelta(days=400), T0 + timedelta(days=400)
            )
            for i, status in enumerate(("connected", "reconnecting", "connected")):
                repo.record_health("cam01", T0 + timedelta(seconds=10 * i), status, fps=3.0,
                                   latency_ms=100.0)  # fmt: skip
        finally:
            repo.close()
        return copy

    def messages(self, rows: dict[str, list[dict[str, Any]]]) -> list[Any]:
        hashes = {r["id"]: r["hash"] for r in rows["config_versions"]}
        return [
            *(convert.layout_version_message(r) for r in rows["config_versions"]),
            *(convert.run_message(r, hashes) for r in rows["runs"]),
            *(convert.state_change_message(r, hashes) for r in rows["occupancy_events"]),
            *(convert.party_size_change_message(r, hashes) for r in rows["count_events"]),
            *(convert.session_message(r) for r in rows["occupancy_sessions"]),
            *(convert.hourly_metrics_message(r, T0) for r in rows["hourly_metrics"]),
            *(convert.camera_health_message(r) for r in rows["camera_health"]),
        ]

    def test_every_row_becomes_a_valid_message(self, db: Path) -> None:
        rows = all_rows(db)
        assert all(rows.values()), {k: len(v) for k, v in rows.items()}  # every kind present
        messages = self.messages(rows)
        assert len(messages) == sum(len(v) for v in rows.values())
        check = validator("event-batch.schema.json")
        for start in range(0, len(messages), 500):
            chunk = messages[start : start + 500]
            batch = EventBatch(pipeline_id="test", batch_id=f"b{start}", sent_at=T0,
                               messages=chunk)  # fmt: skip
            data = json.loads(batch.model_dump_json())
            check.validate(data)
            assert EventBatch.model_validate(data) == batch
        hashes = {r["hash"] for r in rows["config_versions"]}
        for m in messages:
            if getattr(m, "layout_hash", None) is not None:
                assert m.layout_hash in hashes  # local version numbers never leak

    def test_ids_are_unique_and_the_same_on_every_conversion(self, db: Path) -> None:
        rows = all_rows(db)
        first = [m.id for m in self.messages(rows)]
        assert len(set(first)) == len(first)
        assert [m.id for m in self.messages(all_rows(db))] == first

    def test_a_changed_session_gets_a_new_id(self, db: Path) -> None:
        row = all_rows(db)["occupancy_sessions"][0]
        before = convert.session_message(row)
        after = convert.session_message(row | {"updated_at": "2027-01-01T00:00:00.000000+00:00"})
        assert before.id != after.id and after.revision > before.revision


class TestLive:
    def test_the_api_live_state_is_a_valid_live_message(
        self, history: tuple[Path, LiveState], layout: Any
    ) -> None:
        ctx = make_context(history[0], layout, {"cam01": FakeService("cam01", history[1])})
        state = occupancy_now(ctx)
        message = Live(state=LiveMessage(type="snapshot", seq=1, time=state.time,
                                         totals=state.totals, cameras=state.cameras))  # fmt: skip
        data = json.loads(message.model_dump_json())
        validator("link-up.schema.json").validate(data)
        assert TypeAdapter(LinkUp).validate_python(data) == message
        cams = {c["camera_id"]: c["status"] for c in data["state"]["cameras"]}
        assert cams == {"cam01": "live", "cam09": "not_running"}
