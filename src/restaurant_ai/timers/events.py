"""Event log (Module 2.10, I-12): transitions, count changes and sessions as JSON Lines.

``EventStore`` is the interface; ``JsonlEventLog`` writes one JSON object per line and
flushes after every event, so a crash loses at most the event being written. Phase 3
(Module 3.1) can provide a SQLite implementation of the same interface.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

from restaurant_ai.core.times import iso as _iso
from restaurant_ai.state.locked_count import CountChange
from restaurant_ai.state.machine import Transition
from restaurant_ai.timers.sessions import Session


class EventStore(Protocol):
    def append(self, event: dict[str, Any]) -> None: ...

    def close(self) -> None: ...


def transition_event(camera_id: str, tr: Transition) -> dict[str, Any]:
    return {
        "type": "transition",
        "camera": camera_id,
        "table": tr.table_id,
        "ts": tr.timestamp.isoformat(),
        "since": _iso(tr.since),
        "from": tr.from_state.value,
        "to": tr.to_state.value,
        "reason": tr.reason,
        "session": tr.session_id,
        "base": tr.base,
        "shown": tr.shown,
    }


def count_event(camera_id: str, change: CountChange) -> dict[str, Any]:
    return {
        "type": "count",
        "camera": camera_id,
        "table": change.table_id,
        "ts": change.timestamp.isoformat(),
        "from": change.old,
        "to": change.new,
        "reason": change.reason,
        "session": change.session_id,
    }


def session_event(camera_id: str, session: Session, at: datetime) -> dict[str, Any]:
    return {"type": "session", "camera": camera_id, "ts": at.isoformat(), **session.as_dict()}


class JsonlEventLog:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._handle = path.open("a", encoding="utf-8")  # append: survives restarts

    def append(self, event: dict[str, Any]) -> None:
        self._handle.write(json.dumps(event, separators=(",", ":")) + "\n")
        self._handle.flush()

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> JsonlEventLog:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def read_events(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
