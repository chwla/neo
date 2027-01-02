"""A trusted calendar date for model prompts, in the user's timezone when known."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

#: Questions whose answer depends on what the clock shows at this moment.
_NEEDS_THE_CLOCK = re.compile(
    r"\b(?:what time|what's the time|what is the time|the time is|time is it|current time|time now|"
    r"time in [a-z]|time (?:zone|difference)|o'clock|"
    r"how (?:long|many (?:hours|minutes)) (?:until|till|before|is it (?:until|till))|"
    r"(?:hours?|minutes?) from now|"
    r"is it (?:already )?(?:night|day|dark|morning|evening|late|early)|"
    r"(?:too|so) (?:late|early) (?:for|to))\b",
    re.IGNORECASE,
)


def _here(timezone: str | None) -> ZoneInfo | type(UTC):
    try:
        return ZoneInfo(timezone) if timezone else UTC
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return UTC


def now_here(timezone: str | None = None) -> datetime:
    return datetime.now(_here(timezone))


def today_here(timezone: str | None = None) -> date:
    return now_here(timezone).date()


def today_for_prompt(timezone: str | None = None) -> str:
    return today_here(timezone).isoformat()


def weekday_for_prompt(timezone: str | None = None) -> str:
    return f"{datetime.now(_here(timezone)):%A}"


_OTHER_CLOCKS = re.compile(
    r"\btime (?:in|at|for) [a-z]|\btime (?:zones?|differences?)|\b(?:UTC|GMT|there|abroad)\b",
    re.IGNORECASE,
)


def clock_for_prompt(message: str, timezone: str | None = None) -> str | None:
    """What the clock shows, for a message that cannot be answered without it."""

    if _NEEDS_THE_CLOCK.search(message) is None:
        return None
    now = datetime.now(_here(timezone))
    here = f", {timezone}" if timezone else ""
    # Only for a question about other clocks: small models take it for the person's own time.
    other = (
        f" In UTC it is {now.astimezone(UTC):%H:%M}." if _OTHER_CLOCKS.search(message) else ""
    )
    return (
        f"(My clock shows {now.hour % 12 or 12}:{now:%M %p} on {now:%A}, {now.date().isoformat()}"
        f"{here}.{other})"
    )
