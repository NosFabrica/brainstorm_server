"""Clock helpers for the naive timestamp columns."""

from datetime import datetime, timezone
from typing import overload


def utc_now() -> datetime:
    """Now in UTC, naive — what the naive timestamp columns hold.

    Bare `datetime.now()` is the app host's local clock, so it skews against
    the columns the database fills with `now()` and can order a `closed_at`
    before the `created_at` beside it.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


@overload
def as_naive_utc(dt: datetime) -> datetime: ...


@overload
def as_naive_utc(dt: None) -> None: ...


@overload
def as_naive_utc(dt: datetime | None) -> datetime | None: ...


def as_naive_utc(dt: datetime | None) -> datetime | None:
    """Aware -> naive UTC; naive passes through (already UTC by convention)."""
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def iso_utc_z(dt: datetime) -> str:
    """ISO-8601 in UTC with a Z, to the second: what an API answer carries, so
    a reader never takes it for local time. Naive is UTC by convention."""
    return as_naive_utc(dt).replace(microsecond=0).isoformat() + "Z"
