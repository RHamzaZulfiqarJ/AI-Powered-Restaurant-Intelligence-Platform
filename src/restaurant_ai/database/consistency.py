"""Automatic consistency checks on stored history (Module 3.1).

Decision 2026-12-07: production acceptance uses automatic consistency checks, not
manual labelling. These are the storage-level checks: they need no ground truth,
only the rules the history must obey whatever the scene. The runtime service (3.2)
adds live checks (frame rate, camera health) and reports both through the API.

Errors mean the history is wrong: a broken file, an impossible state sequence, a
session that ends before it starts. Warnings deserve a look: a run that stopped
without ending (crash), a camera whose state was not saved recently.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import Any

from restaurant_ai.database.connection import parse
from restaurant_ai.database.repository import Repository

TOLERANCE_S = 1.0  # rounding of stored seconds


@dataclass(frozen=True, slots=True)
class Finding:
    check: str
    severity: str  # "error" | "warning"
    detail: str


@dataclass
class ConsistencyReport:
    findings: list[Finding] = field(default_factory=list)
    checked: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(f.severity == "error" for f in self.findings)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": sum(f.severity == "error" for f in self.findings),
            "warnings": sum(f.severity == "warning" for f in self.findings),
            "checked": self.checked,
            "findings": [
                {"check": f.check, "severity": f.severity, "detail": f.detail}
                for f in self.findings
            ],
        }


def check_consistency(
    repo: Repository,
    *,
    now: datetime | None = None,
    stale_after_s: float = 120.0,
) -> ConsistencyReport:
    """Run every check over the whole database. ``now`` enables the staleness checks
    (a running camera must have saved its state within ``stale_after_s``)."""
    report = ConsistencyReport()
    _storage(repo, report)
    cameras = [r["id"] for r in repo.conn.execute("SELECT id FROM cameras ORDER BY id")]
    for camera_id in cameras:
        _event_chains(repo, camera_id, report)
        _sessions(repo, camera_id, report)
        _counts(repo, camera_id, report)
        if now is not None:
            _liveness(repo, camera_id, now, stale_after_s, report)
    report.checked["cameras"] = len(cameras)
    return report


def _storage(repo: Repository, report: ConsistencyReport) -> None:
    result = repo.conn.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        report.findings.append(Finding("storage", "error", f"integrity check: {result}"))
    broken = repo.conn.execute("PRAGMA foreign_key_check").fetchall()
    if broken:
        report.findings.append(
            Finding("storage", "error", f"{len(broken)} rows reference missing parents")
        )


def _event_chains(repo: Repository, camera_id: str, report: ConsistencyReport) -> None:
    """Within a run, each table's displayed changes and dining-cycle (base) changes
    must each form an unbroken chain (from = previous to) in time order."""
    rows = repo.event_rows(camera_id)
    last_shown: dict[tuple[Any, str], dict[str, Any]] = {}
    last_base: dict[tuple[Any, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["run_id"], row["table_id"])
        for kind, last, applies in (
            ("displayed", last_shown, bool(row["shown"])),
            ("dining cycle", last_base, bool(row["base"])),
        ):
            if not applies:
                continue
            prev = last.get(key)
            if prev is not None:
                if row["ts"] < prev["ts"]:
                    report.findings.append(Finding(
                        "event order", "error",
                        f"{camera_id}/{row['table_id']}: event at {row['ts']} stored after "
                        f"one at {prev['ts']}",
                    ))  # fmt: skip
                if row["from_state"] != prev["to_state"]:
                    report.findings.append(Finding(
                        "state chain", "error",
                        f"{camera_id}/{row['table_id']} ({kind}): {prev['to_state']} at "
                        f"{prev['ts']} followed by a change from {row['from_state']} at "
                        f"{row['ts']}",
                    ))  # fmt: skip
            last[key] = row
    report.checked["transitions"] = report.checked.get("transitions", 0) + len(rows)


def _sessions(repo: Repository, camera_id: str, report: ConsistencyReport) -> None:
    sessions = repo.sessions(camera_id)
    by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in sessions:
        by_table[s["table_id"]].append(s)
        where = f"{camera_id}/{s['table_id']} session from {s['started_at']}"
        start = parse(s["started_at"])
        if s["ended_at"] is not None:
            duration = (parse(s["ended_at"]) - start).total_seconds()
            if duration < 0:
                report.findings.append(
                    Finding("session", "error", f"{where} ends before it starts")
                )
            else:  # away and unobserved may overlap (an outage during a break)
                for part in ("away_seconds", "unobserved_seconds"):
                    if s[part] > duration + TOLERANCE_S:
                        report.findings.append(Finding(
                            "session", "error",
                            f"{where}: {part} {s[part]} exceeds its duration {duration:.1f} s",
                        ))  # fmt: skip
            if s["cleared_at"] is not None and s["cleared_at"] < s["ended_at"]:
                report.findings.append(Finding("session", "error", f"{where}: cleared before left"))
        elif s["status"] == "completed" and s["cleared_at"] is None:
            report.findings.append(Finding("session", "error", f"{where}: completed without end"))
        if s["avg_count"] is not None and s["avg_count"] > s["peak_count"] + 1e-6:
            report.findings.append(Finding(
                "session", "error", f"{where}: average guests {s['avg_count']} above peak "
                f"{s['peak_count']}",
            ))  # fmt: skip
    for table_id, items in by_table.items():
        open_sessions = [s for s in items if s["status"] == "open"]
        if len(open_sessions) > 1:
            report.findings.append(Finding(
                "session", "error", f"{camera_id}/{table_id}: {len(open_sessions)} open sessions",
            ))  # fmt: skip
        timed = [s for s in items if s["status"] != "abandoned"]
        for a, b in pairwise(timed):
            if a["ended_at"] is None or b["started_at"] < a["ended_at"]:
                report.findings.append(Finding(
                    "session", "error",
                    f"{camera_id}/{table_id}: session from {b['started_at']} overlaps the one "
                    f"from {a['started_at']}",
                ))  # fmt: skip
    report.checked["sessions"] = report.checked.get("sessions", 0) + len(sessions)


def _counts(repo: Repository, camera_id: str, report: ConsistencyReport) -> None:
    changes = repo.count_changes(camera_id)
    for c in changes:
        if c.new is not None and c.new < 0:
            report.findings.append(Finding(
                "count", "error", f"{camera_id}/{c.table_id}: negative count at {c.timestamp}",
            ))  # fmt: skip
    report.checked["count_changes"] = report.checked.get("count_changes", 0) + len(changes)


def _liveness(
    repo: Repository, camera_id: str, now: datetime, stale_after_s: float, report: ConsistencyReport
) -> None:
    runs = repo.runs(camera_id)
    for run in runs[:-1]:
        if run["ended_at"] is None:
            report.findings.append(Finding(
                "run", "warning",
                f"{camera_id}: run {run['id']} stopped without ending (last seen "
                f"{run['last_seen_at']}); its open time after that counts as unobserved",
            ))  # fmt: skip
    if runs and runs[-1]["ended_at"] is None:
        silent = (now - parse(runs[-1]["last_seen_at"])).total_seconds()
        if silent > stale_after_s:
            report.findings.append(Finding(
                "run", "warning",
                f"{camera_id}: running, but no heartbeat for {silent:.0f} s (stopped or hung?)",
            ))  # fmt: skip
