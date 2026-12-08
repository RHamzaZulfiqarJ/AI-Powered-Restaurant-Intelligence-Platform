"""History from the database: sessions, state changes, party-size changes, hourly
metrics. Read-only connections; results oldest first, at most ``limit`` rows (page on
with ``from`` = the last row's time)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from restaurant_ai.api.deps import Context, Limit, Range, Repo
from restaurant_ai.api.models import (
    ERRORS,
    CountOut,
    CountPage,
    EventOut,
    EventPage,
    HourMetricOut,
    MetricPage,
    SessionOut,
    SessionPage,
)

router = APIRouter(prefix="/api/history", tags=["history"], responses=ERRORS)

CameraQuery = Annotated[str | None, Query(description="Limit to one camera")]
TableQuery = Annotated[str | None, Query(description="Limit to one table")]


def _page(rows: list[Any], limit: int, key: str) -> tuple[list[Any], bool]:
    """Merge per-camera results in time order; ``truncated`` if more rows exist."""
    rows.sort(key=lambda r: (r[key], r["camera_id"], r["table_id"]))
    return rows[:limit], len(rows) > limit


@router.get("/sessions", response_model=SessionPage, summary="Dining sessions")
def sessions(
    context: Context,
    repo: Repo,
    period: Range,
    limit: Limit,
    camera_id: CameraQuery = None,
    table_id: TableQuery = None,
    status: Annotated[
        Literal["open", "completed", "abandoned"] | None, Query(description="Session status")
    ] = None,
) -> SessionPage:
    """Sessions that **started** in [from, to): start, end, duration, away and
    unobserved time, peak and average party size. ``abandoned`` = still open when a
    previous run ended (closed at restart)."""
    rows: list[dict[str, Any]] = []
    for cid in context.camera_ids(camera_id):
        rows += repo.sessions(
            cid, table_id, start=period.start, end=period.end, status=status, limit=limit + 1
        )
    items, truncated = _page(rows, limit, "started_at")
    return SessionPage(
        items=[SessionOut.model_validate(r) for r in items],
        count=len(items),
        limit=limit,
        truncated=truncated,
    )


@router.get("/events", response_model=EventPage, summary="Table state changes")
def events(
    context: Context,
    repo: Repo,
    period: Range,
    limit: Limit,
    camera_id: CameraQuery = None,
    table_id: TableQuery = None,
    shown_only: Annotated[
        bool, Query(description="Only changes of the displayed state (default)")
    ] = True,
) -> EventPage:
    """State transitions in [from, to). ``since`` is when the condition behind a
    change began (changes are confirmed after a delay); ``base = false`` marks the
    Unknown overlay (camera outage) rather than the dining cycle."""
    rows: list[dict[str, Any]] = []
    for cid in context.camera_ids(camera_id):
        for t in repo.transitions(
            cid, table_id, start=period.start, end=period.end, shown_only=shown_only,
            limit=limit + 1,
        ):  # fmt: skip
            rows.append({
                "camera_id": cid, "table_id": t.table_id, "ts": t.timestamp,
                "from_state": t.from_state.value, "to_state": t.to_state.value,
                "reason": t.reason, "session_no": t.session_id, "since": t.since,
                "base": t.base, "shown": t.shown,
            })  # fmt: skip
    items, truncated = _page(rows, limit, "ts")
    return EventPage(
        items=[EventOut(**r) for r in items], count=len(items), limit=limit, truncated=truncated
    )


@router.get("/counts", response_model=CountPage, summary="Party-size changes")
def counts(
    context: Context,
    repo: Repo,
    period: Range,
    limit: Limit,
    camera_id: CameraQuery = None,
    table_id: TableQuery = None,
) -> CountPage:
    """Changes of the locked party size (Module 2.8) in [from, to)."""
    rows: list[dict[str, Any]] = []
    for cid in context.camera_ids(camera_id):
        for c in repo.count_changes(
            cid, table_id, start=period.start, end=period.end, limit=limit + 1
        ):
            rows.append({
                "camera_id": cid, "table_id": c.table_id, "ts": c.timestamp,
                "from_count": c.old, "to_count": c.new, "reason": c.reason,
                "session_no": c.session_id,
            })  # fmt: skip
    items, truncated = _page(rows, limit, "ts")
    return CountPage(
        items=[CountOut(**r) for r in items], count=len(items), limit=limit, truncated=truncated
    )


@router.get("/metrics", response_model=MetricPage, summary="Hourly metrics per table")
def metrics(
    context: Context,
    repo: Repo,
    period: Range,
    limit: Limit,
    camera_id: CameraQuery = None,
    table_id: TableQuery = None,
) -> MetricPage:
    """Per table and UTC hour: in-use and unobserved seconds, sessions started,
    guest-seconds and seat utilisation, as refreshed by the service every 5 minutes.
    Hours are selected by their start in [from, to)."""
    rows: list[dict[str, Any]] = []
    for cid in context.camera_ids(camera_id):
        rows += repo.stored_hourly_metrics(
            cid, table_id, start=period.start, end=period.end, limit=limit + 1
        )
    items, truncated = _page(rows, limit, "hour")
    return MetricPage(
        items=[HourMetricOut.model_validate(r) for r in items],
        count=len(items),
        limit=limit,
        truncated=truncated,
    )
