"""Module 3.8 — simulator, checker, recording and reference server.

Everything runs over real sockets (uvicorn in a thread, httpx and websockets clients):

* the checker passes against the reference server, and finds each planted fault;
* the simulator plays the committed recording in every scenario, and the server ends
  up with exactly the recording's data (newest revisions, nothing lost or doubled);
* the simulator answers commands like a pipeline;
* the committed recording validates against the contract's schemas.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import jsonschema
import numpy as np
import pytest

from restaurant_ai.contract.checker import ContractChecker, passed
from restaurant_ai.contract.export import schemas
from restaurant_ai.contract.recording import Recording, build_recording, summary
from restaurant_ai.contract.reference_server import FAULTS, ReferenceServer, running
from restaurant_ai.contract.simulator import SCENARIOS, Report, Simulator, SimulatorConfig
from restaurant_ai.contract.v1 import APPEND_ONLY, Command, CommandResult, EventBatch
from restaurant_ai.core.paths import project_root
from restaurant_ai.pipeline.engine import CameraEngine
from restaurant_ai.table_mapping import load_layout
from restaurant_ai.table_mapping.io import layout_path
from tests.unit.service_fakes import SeatedGuest, camera, frames

KEY, PIPELINE = "test-key", "restaurant-01"
RECORDING = project_root() / "contracts" / "recordings" / "stock_4385.jsonl"
SPEED = 60.0  # the 3-minute recording in 3 s


@pytest.fixture(scope="module")
def recording() -> Recording:
    return Recording.load(RECORDING)


@pytest.fixture
def server() -> ReferenceServer:
    return ReferenceServer({KEY: PIPELINE})


@pytest.fixture
def url(server: ReferenceServer) -> Iterator[str]:
    with running(server.app) as base:
        yield base


def simulate(recording: Recording, url: str, scenario: str = "normal", **kw: Any) -> Report:
    config = SimulatorConfig(url, KEY, PIPELINE, speed=SPEED, scenario=scenario, **kw)
    return asyncio.run(Simulator(recording, config, progress=lambda _: None).run())


def expected_store(recording: Recording) -> tuple[set[str], dict[tuple[Any, ...], str]]:
    """Append-only ids, and the newest revision per upsert key, in the recording."""
    keys = {
        "camera": ("camera_id",),
        "run": ("run_id",),
        "session": ("camera_id", "table_id", "started_at"),
        "hourly_metrics": ("camera_id", "table_id", "hour"),
    }
    appended: set[str] = set()
    newest: dict[tuple[Any, ...], Any] = {}
    for e in recording.events:
        m = e.event
        assert m is not None
        if m.type in APPEND_ONLY:
            appended.add(m.id)
        else:
            key = (m.type, *(str(getattr(m, k)) for k in keys[m.type]))
            if key not in newest or m.revision > newest[key].revision:  # type: ignore[union-attr]
                newest[key] = m
    return appended, {k: v.id for k, v in newest.items()}


# ------------------------------------------------------------------ recording


class TestRecording:
    def test_committed_recording_is_valid(self, recording: Recording) -> None:
        info = summary(recording)
        assert info["duration_s"] > 120 and info["live_states"] > 50
        assert set(info["events"]) == set(APPEND_ONLY) | {
            "camera",
            "run",
            "session",
            "hourly_metrics",
        }
        ts = [e.t for e in recording.entries]
        assert ts == sorted(ts)
        check = jsonschema.Draft202012Validator(schemas()["event-batch.schema.json"])
        events = [e.event for e in recording.events if e.event is not None]
        for i in range(0, len(events), 500):
            batch = EventBatch(
                pipeline_id="p",
                batch_id="b",
                sent_at=datetime.now(UTC),
                messages=events[i : i + 500],
            )
            check.validate(json.loads(batch.model_dump_json()))
        text = RECORDING.read_text(encoding="utf-8")
        assert "jpeg" not in text and "rtsp" not in text.lower()  # metadata only

    def test_references_come_after_what_they_refer_to(self, recording: Recording) -> None:
        seen_layouts: set[str] = set()
        seen_runs: set[str] = set()
        for e in recording.events:
            m = e.event
            assert m is not None
            layout_hash: str | None = getattr(m, "layout_hash", None)
            run_id: str | None = getattr(m, "run_id", None)
            if m.type == "layout_version":
                assert layout_hash is not None
                seen_layouts.add(layout_hash)
            elif m.type == "run":
                assert run_id is not None
                seen_runs.add(run_id)
            elif layout_hash is not None:
                assert layout_hash in seen_layouts, m.type
            if run_id is not None and m.type != "run":
                assert run_id in seen_runs, m.type
        first = recording.events[0].event
        assert first is not None and first.type == "camera"

    def test_build_from_an_engine_run(self, tmp_path: Path) -> None:
        db = tmp_path / "h.sqlite"
        detector = SeatedGuest()
        engine = CameraEngine(
            "cam01", 3.0, load_layout(layout_path("cam01")), detector, timer_scale=0.1, db_path=db
        )
        outputs = []
        for i, f in enumerate(frames(270)):
            detector.present = i < 30 or i >= 180
            outputs.append((engine.process(f), engine.layout))
        engine.finish()
        cam = camera(tmp_path / "x.avi")
        rec = build_recording("t", "test", cam, "Asia/Karachi", outputs, db)
        kinds = summary(rec)["events"]
        assert kinds["session"] >= 1 and kinds["state_change"] >= 2 and kinds["camera"] == 1
        out = tmp_path / "r.jsonl"
        rec.save(out)
        assert Recording.load(out) == rec


# ------------------------------------------------------------------ checker


class TestChecker:
    def test_the_reference_server_passes(self, url: str) -> None:
        results = ContractChecker(url, KEY, PIPELINE).run()
        assert passed(results), [(r.id, r.detail) for r in results if r.ok is False]
        assert [r.ok for r in results].count(None) == 1  # L05 needs --wait-command

    @pytest.mark.parametrize(
        ("fault", "failing"),
        [
            ("no_auth", {"E01", "E02", "L01"}),
            ("no_dedup", {"E03"}),
            ("accept_stale", {"E03", "E04"}),  # an equal revision resent is stored too
            ("reject_batch_on_unknown_type", {"E05"}),
            ("ignore_contract_version", {"E07"}),
            ("no_size_limit", {"E09"}),
            ("keep_old_link", {"L04"}),
            ("accept_bad_hello", {"L03"}),
        ],
    )
    def test_each_planted_fault_is_found(self, fault: str, failing: set[str]) -> None:
        server = ReferenceServer({KEY: PIPELINE}, faults={fault})
        with running(server.app) as base:
            results = ContractChecker(base, KEY, PIPELINE).run()
        assert {r.id for r in results if r.ok is False} == failing
        assert not passed(results)

    def test_every_fault_has_a_test(self) -> None:
        tested = {
            "no_auth",
            "no_dedup",
            "accept_stale",
            "reject_batch_on_unknown_type",
            "ignore_contract_version",
            "no_size_limit",
            "keep_old_link",
            "accept_bad_hello",
        }
        assert tested == FAULTS

    def test_command_check(self, server: ReferenceServer, url: str) -> None:
        checker = ContractChecker(url, KEY, PIPELINE, wait_command_s=10)
        out: dict[str, Any] = {}
        thread = threading.Thread(target=lambda: out.update(r=checker.check_command()))
        thread.start()
        deadline = time.monotonic() + 10
        while PIPELINE not in server.links:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        command = Command(command_id="c1", name="status", issued_at=datetime.now(UTC))
        result = server.command(PIPELINE, command, timeout=10)
        thread.join(15)
        assert result.status == "refused" and result.code == "check"
        assert "'status'" in out["r"]


# ------------------------------------------------------------------ simulator


class TestSimulator:
    @pytest.mark.parametrize("scenario", sorted(SCENARIOS))
    def test_scenarios(
        self, scenario: str, recording: Recording, server: ReferenceServer, url: str
    ) -> None:
        report = simulate(recording, url, scenario)
        assert report.ok, (report.fatal, report.expectations)
        store = server.store(PIPELINE)
        appended, newest = expected_store(recording)
        assert set(store.appended) == appended  # nothing lost, nothing extra
        assert {k: m.id for k, m in store.upserts.items()} == newest  # newest revisions kept
        assert store.live is not None and store.live_count >= 10
        if scenario == "outage":
            assert report.links == 2 and store.hellos == 2
        if scenario == "offline":
            statuses = {m.status for m in store.appended.values() if m.type == "camera_health"}
            assert statuses == {"connected", "reconnecting"}
        if scenario == "invalid":
            assert [r["code"] for r in report.rejected] == ["unknown_type"]
        if scenario in ("duplicates", "reverse"):
            assert report.resent == report.resent_duplicates == len(recording.events)

    def test_retries_until_the_server_is_back(
        self, recording: Recording, server: ReferenceServer, url: str
    ) -> None:
        server.unavailable = 3
        report = simulate(recording, url)
        assert report.ok and report.retries == 3
        assert set(server.store(PIPELINE).appended) == expected_store(recording)[0]

    def test_wrong_key_stops_at_once(self, recording: Recording, url: str) -> None:
        config = SimulatorConfig(url, "wrong", PIPELINE, speed=SPEED)
        report = asyncio.run(Simulator(recording, config, progress=lambda _: None).run())
        assert report.fatal is not None and "401" in report.fatal and not report.ok


class TestCommands:
    def run_with_commands(
        self, recording: Recording, server: ReferenceServer, url: str, commands: list[Command]
    ) -> list[CommandResult]:
        results: list[CommandResult] = []

        def send() -> None:
            deadline = time.monotonic() + 10
            while PIPELINE not in server.links:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            time.sleep(0.5)
            results.extend(server.command(PIPELINE, c, timeout=10) for c in commands)

        thread = threading.Thread(target=send)
        thread.start()
        report = simulate(recording, url, linger_s=3.0)
        thread.join(30)
        assert report.ok, report.expectations
        return results

    def test_commands_are_answered_like_a_pipeline(
        self, recording: Recording, server: ReferenceServer, url: str
    ) -> None:
        now = datetime.now(UTC)
        layout = load_layout(layout_path("cam01"))
        bad = json.loads(layout.model_dump_json())
        bad["tables"][0]["polygon"] = [[0.1, 0.1], [0.2, 0.2]]  # 2 points: invalid

        def cmd(cid: str, name: str, **kw: Any) -> Command:
            return Command(command_id=cid, name=name, issued_at=now, **kw)  # type: ignore[arg-type]

        commands = [
            cmd("c1", "status"),
            cmd(
                "c2",
                "set_layout_override",
                camera_id="cam01",
                args={"layout": json.loads(layout.model_dump_json())},
            ),
            cmd("c3", "set_layout_override", camera_id="cam01", args={"layout": bad}),
            cmd("c4", "reference_picture", camera_id="cam01"),
            cmd("c5", "stop_camera", camera_id="cam01"),
            cmd("c2", "set_layout_override", camera_id="cam01", args={"layout": bad}),  # repeat id
            cmd("c6", "status", expires_at=now - timedelta(seconds=1)),
            cmd("c7", "start_camera", camera_id="nope"),
        ]
        r = {
            x.command_id + str(i): x
            for i, x in enumerate(self.run_with_commands(recording, server, url, commands))
        }
        status, override, invalid, picture, stop, again, expired, unknown = r.values()
        assert status.status == "done" and status.result is not None
        assert status.result["cameras"][0]["camera_id"] == "cam01"
        assert override.status == "done" and override.result == {
            "layout_hash": layout.content_hash()
        }
        assert invalid.status == "refused" and invalid.code == "invalid_layout"
        assert picture.status == "done" and picture.result is not None
        jpeg = base64.b64decode(picture.result["jpeg_base64"])
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        assert image is not None and image.shape[:2] == (360, 640)
        assert stop.result == {"camera_status": "stopped"}
        assert again == override  # at most once per command_id
        assert expired.code == "expired" and unknown.code == "unknown_camera"
        store = server.store(PIPELINE)
        assert store.live is not None
        cam = store.live.cameras[0]
        assert cam.camera_status == "stopped" and cam.layout_source == "hand-drawn"
        assert cam.layout_hash == layout.content_hash()
        layouts = [m for m in store.appended.values() if m.type == "layout_version"]
        assert any(
            m.layout_hash == layout.content_hash() and m.source == "hand-drawn" for m in layouts
        )
