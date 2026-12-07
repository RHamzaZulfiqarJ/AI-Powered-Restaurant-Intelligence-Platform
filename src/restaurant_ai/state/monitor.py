"""All tables of one camera: per-frame association in, state transitions and locked
counts out (Modules 2.7, 2.8)."""

from __future__ import annotations

from datetime import datetime

from restaurant_ai.occupancy.association import AssociationResult
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.config import StateTimers
from restaurant_ai.state.locked_count import CountChange, LockedCount, LockedCountConfig
from restaurant_ai.state.machine import (
    TableObservation,
    TableStateMachine,
    TabletopObservation,
    Transition,
)
from restaurant_ai.table_mapping.model import CameraLayout


class TableMonitor:
    def __init__(
        self,
        layout: CameraLayout,
        timers: StateTimers,
        start: datetime | None = None,
        counts: LockedCountConfig | None = None,
    ):
        self.machines = {
            t.id: TableStateMachine(t.id, timers, capacity=t.effective_capacity, start=start)
            for t in layout.tables
        }
        count_config = counts or LockedCountConfig()
        self.locked = {
            t.id: LockedCount(t.id, count_config, capacity=t.effective_capacity)
            for t in layout.tables
        }
        self.count_changes: list[CountChange] = []  # from the last update

    def update(
        self, timestamp: datetime, association: AssociationResult | None
    ) -> list[Transition]:
        """One processed frame. ``None`` = no usable frame (time passes unobserved)."""
        out: list[Transition] = []
        self.count_changes = []
        for table_id, machine in self.machines.items():
            seated: int | None = None
            if association is None:
                out += machine.tick(timestamp)
            else:
                count = association.tables[table_id]
                seated = count.seated
                out += machine.observe(TableObservation(timestamp, count.seated, count.ambiguous))
            change = self.locked[table_id].update(
                timestamp, seated, machine.base, machine.session_id
            )
            if change is not None:
                self.count_changes.append(change)
        return out

    def update_tabletops(self, observations: dict[str, TabletopObservation]) -> list[Transition]:
        out: list[Transition] = []
        for table_id, obs in observations.items():
            out += self.machines[table_id].observe_tabletop(obs)
        return out

    def states(self) -> dict[str, TableState]:
        return {k: m.state for k, m in self.machines.items()}

    def snapshot(self) -> dict[str, object]:
        """Per table: state machine and locked count (Module 2.10)."""
        return {
            tid: {"machine": m.snapshot(), "count": self.locked[tid].snapshot()}
            for tid, m in self.machines.items()
        }

    def restore(self, tables: dict[str, object]) -> list[str]:
        """Resume the tables found in ``tables``; returns their ids."""
        restored = []
        for tid, raw in tables.items():
            if tid not in self.machines or not isinstance(raw, dict):
                continue
            old = self.machines[tid]
            self.machines[tid] = TableStateMachine.restore(
                raw["machine"], old.timers, capacity=old.capacity
            )
            lc = self.locked[tid]
            self.locked[tid] = LockedCount.restore(raw["count"], lc.config, capacity=lc.capacity)
            restored.append(tid)
        return restored

    def counts(self) -> dict[str, int | None]:
        """Locked customer count per table (None = unknown)."""
        return {k: c.locked for k, c in self.locked.items()}
