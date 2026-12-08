"""Shared request dependencies: context, read-only repository, time range, limit."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Query, Request

from restaurant_ai.api.context import ApiContext
from restaurant_ai.api.errors import invalid
from restaurant_ai.database import Repository


def get_context(request: Request) -> ApiContext:
    context: ApiContext = request.app.state.context
    return context


Context = Annotated[ApiContext, Depends(get_context)]


def get_repository(context: Context) -> Iterator[Repository]:
    yield from context.open_repository()


Repo = Annotated[Repository, Depends(get_repository)]


@dataclass(frozen=True)
class TimeRange:
    start: datetime | None
    end: datetime | None


def time_range(
    start: Annotated[
        datetime | None,
        Query(alias="from", description="Inclusive start, ISO 8601 with a timezone"),
    ] = None,
    end: Annotated[
        datetime | None,
        Query(alias="to", description="Exclusive end, ISO 8601 with a timezone"),
    ] = None,
) -> TimeRange:
    for name, value in (("from", start), ("to", end)):
        if value is not None and value.utcoffset() is None:
            raise invalid(
                f"'{name}' needs a timezone, e.g. 2026-12-08T18:00:00Z or +05:00",
                [{"location": f"query.{name}", "message": "timezone missing"}],
            )
    if start is not None and end is not None and start >= end:
        raise invalid("'from' must be before 'to'")
    return TimeRange(start, end)


Range = Annotated[TimeRange, Depends(time_range)]


def page_limit(
    context: Context,
    limit: Annotated[
        int | None, Query(ge=1, description="Rows to return (oldest first); default 500")
    ] = None,
) -> int:
    value = context.config.default_limit if limit is None else limit
    if value > context.config.max_limit:
        raise invalid(f"'limit' must be at most {context.config.max_limit}")
    return value


Limit = Annotated[int, Depends(page_limit)]
