"""Live push (Module 3.6): what ``/ws/live`` connections share.

Every message carries the complete live state (``LiveMessage``), built by the same
function as ``GET /api/occupancy/current``, so the browser never has to merge deltas
and the two routes cannot disagree.

**When a message is sent.** Each connection checks the state every
``push_interval_s`` (0.2 s) and sends an ``update`` when a *shown* value changed:
a table's state, party size, capacity or session, the totals, the people count, the
camera's status, the layout. Values that move with every frame are left out of that
comparison (``state_seconds``, the raw people count, ``seated_now``, the frame time),
otherwise every frame (~3 per second) would be a message. They are still in each
message; durations are counted up by the browser and corrected by the ``heartbeat``,
which is sent after ``push_heartbeat_s`` (5 s) without a change.

**Load.** The state is built at most once per half interval for each camera filter
and shared by all connections; reading it only takes the services' snapshots (the
pipeline is never waited for). ``push_max_clients`` limits the connections.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from restaurant_ai.api.config import ApiConfig
from restaurant_ai.api.context import ApiContext
from restaurant_ai.api.models import CameraOccupancy, OccupancyResponse
from restaurant_ai.api.routes.occupancy import occupancy_now

# fields that change with every frame: in each message, but not a reason to send one
_VOLATILE: dict[str, Any] = {
    "timestamp": True,
    "tables": {"__all__": {"state_seconds", "seated_now"}},
}


def shown(camera: CameraOccupancy) -> str:
    """The camera's shown values; when they change, an update is sent."""
    d = camera.model_dump(mode="json", exclude=_VOLATILE)
    if d.get("people"):
        d["people"] = {k: v for k, v in d["people"].items() if k != "raw"}
    return json.dumps(d, sort_keys=True)


def change_key(state: OccupancyResponse) -> dict[str, str]:
    return {c.camera_id: shown(c) for c in state.cameras}


@dataclass
class PushStats:
    clients: int = 0
    peak_clients: int = 0
    connections: int = 0
    refused: int = 0  # over the client limit, or while shutting down
    slow_dropped: int = 0  # did not take a message within push_send_timeout_s
    messages: dict[str, int] = field(
        default_factory=lambda: {"snapshot": 0, "update": 0, "heartbeat": 0}
    )


class LivePush:
    """Shared by every ``/ws/live`` connection of one application."""

    def __init__(self, config: ApiConfig, clock: Callable[[], float] = time.monotonic) -> None:
        self.interval_s = config.push_interval_s
        self.heartbeat_s = config.push_heartbeat_s
        self.max_clients = config.push_max_clients
        self.send_timeout_s = config.push_send_timeout_s
        self.clock = clock
        self._lock = threading.Lock()  # close() may come from a signal handler
        self._closed = False
        self._stats = PushStats()
        self._cache: dict[str | None, tuple[float, OccupancyResponse]] = {}

    # ------------------------------------------------------------------ connections

    @property
    def closed(self) -> bool:
        return self._closed

    def join(self) -> bool:
        """Take a client place; False when the server is full or shutting down."""
        with self._lock:
            s = self._stats
            if self._closed or s.clients >= self.max_clients:
                s.refused += 1
                return False
            s.clients += 1
            s.connections += 1
            s.peak_clients = max(s.peak_clients, s.clients)
            return True

    def leave(self) -> None:
        with self._lock:
            self._stats.clients = max(0, self._stats.clients - 1)

    def close(self) -> None:
        """Shutdown: every connection closes (1001 going away) within one interval."""
        self._closed = True

    def sent(self, kind: str) -> None:
        with self._lock:
            self._stats.messages[kind] += 1

    def dropped_slow(self) -> None:
        with self._lock:
            self._stats.slow_dropped += 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            s = self._stats
            return {
                "clients": s.clients,
                "max_clients": self.max_clients,
                "peak_clients": s.peak_clients,
                "connections": s.connections,
                "refused": s.refused,
                "slow_dropped": s.slow_dropped,
                "messages": dict(s.messages),
                "interval_s": self.interval_s,
                "heartbeat_s": self.heartbeat_s,
                "closed": self._closed,
            }

    # ------------------------------------------------------------------ state

    def current(self, context: ApiContext, camera_id: str | None) -> OccupancyResponse:
        """The live state, shared by connections asking within half an interval."""
        now = self.clock()
        cached = self._cache.get(camera_id)
        if cached is not None and now - cached[0] < self.interval_s / 2:
            return cached[1]
        state = occupancy_now(context, camera_id)
        self._cache[camera_id] = (now, state)
        return state
