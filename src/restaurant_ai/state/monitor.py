"""All tables of one camera: per-frame association in, transitions out (Module 2.7)."""

from __future__ import annotations

from datetime import datetime

from restaurant_ai.occupancy.association import AssociationResult
from restaurant_ai.occupancy.states import TableState
from restaurant_ai.state.config import StateTimers
from restaurant_ai.state.machine import (
    TableObservation,
    TableStateMachine,
    TabletopObservation,
    Transition,
)
from restaurant_ai.table_mapping.model import CameraLayout


class TableMonitor:
    def __init__(self, layout: CameraLayout, timers: StateTimers, start: datetime | None = None):
        self.machines = {
            t.id: TableStateMachine(t.id, timers, capacity=t.effective_capacity, start=start)
            for t in layout.tables
        }

    def update(
        self, timestamp: datetime, association: AssociationResult | None
    ) -> list[Transition]:
        """One processed frame. ``None`` = no usable frame (time passes unobserved)."""
        out: list[Transition] = []
        for table_id, machine in self.machines.items():
            if association is None:
                out += machine.tick(timestamp)
                continue
            count = association.tables[table_id]
            out += machine.observe(TableObservation(timestamp, count.seated, count.ambiguous))
        return out

    def update_tabletops(self, observations: dict[str, TabletopObservation]) -> list[Transition]:
        out: list[Transition] = []
        for table_id, obs in observations.items():
            out += self.machines[table_id].observe_tabletop(obs)
        return out

    def states(self) -> dict[str, TableState]:
        return {k: m.state for k, m in self.machines.items()}
