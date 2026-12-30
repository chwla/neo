"""When a scheduled workflow is next due."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.workflows.types import Schedule


def next_run(schedule: Schedule, after: datetime) -> datetime:
    """The first time after ``after``, on the person's own clock.

    Worked out from the local day each time, so nine in the morning stays nine in the
    morning when the clocks change. A time the clock skips is run as much later as it skips.
    """

    zone = ZoneInfo(schedule.timezone)
    local = after.astimezone(zone)
    hour, minute = (int(part) for part in schedule.time.split(":"))
    for ahead in range(8):
        day = (local + timedelta(days=ahead)).date()
        if day.weekday() not in schedule.days:
            continue
        due = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).astimezone(UTC)
        if due > after:
            return due
    raise ValueError("schedule_never_due")  # pragma: no cover - a week always holds a day


__all__ = ["next_run"]
