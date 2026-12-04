"""Scoring of table-state predictions against labels (used from Phase 2).

Predictions use the same CSV format as labels (``labeler`` = system/version). For
each label at time *t* the prediction in force is the **latest one at or before t**
(causal, as a live system would show it).

Metrics
    * exact state accuracy and confusion matrix
    * session accuracy: {occupied, away} vs {empty, needs_cleaning} vs undecided
    * false occupied: label has no session, prediction has one (table shown as taken)
    * false empty: label has a session, prediction has none (guests "disappear")
    * seated-count MAE
    * transition delay: for each labelled session start/end, time from the first label
      showing the new situation to the first prediction showing it. Resolution is the
      labelling step; negative values mean the system changed between the two labels.
"""

from __future__ import annotations

import bisect
import itertools
import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from restaurant_ai.evaluation.ground_truth import TableStateLabel
from restaurant_ai.occupancy.states import NO_SESSION_STATES, SESSION_STATES, TableState


class SessionGroup(StrEnum):
    SESSION = "session"
    NO_SESSION = "no_session"
    UNDECIDED = "undecided"


def session_group(state: TableState | None) -> SessionGroup:
    if state in SESSION_STATES:
        return SessionGroup.SESSION
    if state in NO_SESSION_STATES:
        return SessionGroup.NO_SESSION
    return SessionGroup.UNDECIDED


@dataclass(frozen=True, slots=True)
class Transition:
    clip: str
    table_id: str
    to_group: SessionGroup
    labelled_at_s: float
    delay_s: float | None  # None = missed (no matching prediction within the limit)


@dataclass(frozen=True)
class TableScore:
    samples: int
    exact_correct: int
    session_correct: int
    false_occupied: int
    no_session_labels: int
    false_empty: int
    session_labels: int
    undecided_or_missing: int
    seated_abs_error_sum: int
    confusion: dict[tuple[str, str], int] = field(default_factory=dict)
    transitions: tuple[Transition, ...] = ()

    @property
    def accuracy(self) -> float:
        return self.exact_correct / self.samples if self.samples else 0.0

    @property
    def session_accuracy(self) -> float:
        return self.session_correct / self.samples if self.samples else 0.0

    @property
    def false_occupied_rate(self) -> float:
        return self.false_occupied / self.no_session_labels if self.no_session_labels else 0.0

    @property
    def false_empty_rate(self) -> float:
        return self.false_empty / self.session_labels if self.session_labels else 0.0

    @property
    def seated_mae(self) -> float:
        return self.seated_abs_error_sum / self.samples if self.samples else 0.0

    @property
    def missed_transitions(self) -> int:
        return sum(t.delay_s is None for t in self.transitions)

    def delay_stats(self) -> dict[str, float | None]:
        delays = sorted(t.delay_s for t in self.transitions if t.delay_s is not None)
        if not delays:
            return {"median_s": None, "p90_s": None, "max_s": None}
        p90 = delays[min(len(delays) - 1, round(0.9 * (len(delays) - 1)))]
        return {"median_s": statistics.median(delays), "p90_s": p90, "max_s": delays[-1]}

    def as_dict(self) -> dict[str, object]:
        return {
            "samples": self.samples,
            "accuracy": round(self.accuracy, 4),
            "session_accuracy": round(self.session_accuracy, 4),
            "false_occupied": self.false_occupied,
            "false_occupied_rate": round(self.false_occupied_rate, 4),
            "false_empty": self.false_empty,
            "false_empty_rate": round(self.false_empty_rate, 4),
            "undecided_or_missing": self.undecided_or_missing,
            "seated_mae": round(self.seated_mae, 3),
            "transitions": len(self.transitions),
            "missed_transitions": self.missed_transitions,
            "transition_delay": self.delay_stats(),
            "confusion": {f"{lab}->{pred}": n for (lab, pred), n in sorted(self.confusion.items())},
        }


def score_table_states(
    labels: Sequence[TableStateLabel],
    predictions: Sequence[TableStateLabel],
    *,
    max_transition_delay_s: float = 300.0,
) -> TableScore:
    """Score predictions against labels (see module docstring)."""
    if max_transition_delay_s < 0:
        raise ValueError("max_transition_delay_s must be >= 0")
    preds: dict[tuple[str, str], list[TableStateLabel]] = defaultdict(list)
    for p in predictions:
        preds[(p.clip, p.table_id)].append(p)
    for series in preds.values():
        series.sort(key=lambda p: p.time_s)
    times = {key: [p.time_s for p in series] for key, series in preds.items()}

    def in_force(key: tuple[str, str], t: float) -> TableStateLabel | None:
        i = bisect.bisect_right(times.get(key, []), t) - 1
        return preds[key][i] if i >= 0 else None

    confusion: Counter[tuple[str, str]] = Counter()
    n = exact = session_ok = false_occ = no_sess = false_empty = sess = undecided = 0
    seated_err = 0
    by_table: dict[tuple[str, str], list[TableStateLabel]] = defaultdict(list)
    for label in labels:
        key = (label.clip, label.table_id)
        by_table[key].append(label)
        pred = in_force(key, label.time_s)
        pred_state = pred.state if pred else None
        n += 1
        confusion[(label.state.value, pred_state.value if pred_state else "missing")] += 1
        exact += pred_state is label.state
        lab_group, pred_group = session_group(label.state), session_group(pred_state)
        session_ok += lab_group is pred_group
        undecided += pred_group is SessionGroup.UNDECIDED
        if lab_group is SessionGroup.NO_SESSION:
            no_sess += 1
            false_occ += pred_group is SessionGroup.SESSION
        elif lab_group is SessionGroup.SESSION:
            sess += 1
            false_empty += pred_group is SessionGroup.NO_SESSION
        seated_err += abs((pred.seated_count if pred else 0) - label.seated_count)

    transitions: list[Transition] = []
    for key, series in by_table.items():
        series.sort(key=lambda lab: lab.time_s)
        for prev, nxt in itertools.pairwise(series):
            g_prev, g_next = session_group(prev.state), session_group(nxt.state)
            if g_prev is g_next or SessionGroup.UNDECIDED in (g_prev, g_next):
                continue
            delay: float | None = None
            early = in_force(key, prev.time_s)
            if early is not None and session_group(early.state) is g_next:
                # Predictions may be change events only: the system was already in the new
                # situation at the previous label (changed early, or never left it).
                transitions.append(
                    Transition(key[0], key[1], g_next, nxt.time_s, early.time_s - nxt.time_s)
                )
                continue
            for p in preds.get(key, []):
                if p.time_s <= prev.time_s:
                    continue
                if p.time_s > nxt.time_s + max_transition_delay_s:
                    break
                if session_group(p.state) is g_next:
                    delay = p.time_s - nxt.time_s
                    break
            transitions.append(Transition(key[0], key[1], g_next, nxt.time_s, delay))

    return TableScore(
        samples=n,
        exact_correct=exact,
        session_correct=session_ok,
        false_occupied=false_occ,
        no_session_labels=no_sess,
        false_empty=false_empty,
        session_labels=sess,
        undecided_or_missing=undecided,
        seated_abs_error_sum=seated_err,
        confusion=dict(confusion),
        transitions=tuple(transitions),
    )
