""" "Is the bank open tomorrow?": no name, so no website knows which one is meant.

A search for these words found a restaurant called Left Bank. The day of the week says most of it.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_ASKS = re.compile(
    r"^(?:(?:hi|hey|hello|neo|please|ok|so|and|but|do you know if|can you tell me if|tell me if)\b"
    r"[\s,]*)*(?P<first>(?:is|are|will)\s+)?(?:the\s+|my\s+|our\s+|most\s+|all\s+)?"
    r"(?P<what>banks?|post\s+offices?|shops?|stores?|supermarkets?|malls?|markets?|schools?|"
    r"colleges?|universit(?:y|ies)|offices?|(?:stock|share)\s+markets?|pharmac(?:y|ies)|chemists?|"
    r"doctors?|clinics?|librar(?:y|ies)|gyms?|museums?|restaurants?|government\s+offices?|courts?)\s+"
    r"(?P<told>(?:(?:is|are|be|still)\s+)*)(?:open(?:ed)?|closed|shut)"
    rf"(?:\s+(?P<day>today|tomorrow|tonight|now|right\s+now|(?:on\s+|this\s+|next\s+)?(?:{'|'.join(_DAYS)})s?))"
    r"?[\s?.!]*$", re.I,
)  # fmt: skip


def _asked(message: str) -> re.Match[str] | None:
    said = " ".join(message.split())[:160]
    found = _ASKS.match(said)
    if found is None or "?" in said or found["first"] or not found["told"]:
        return found
    return found if re.search(r"\bif\b", said[: found.start("what")], re.I) else None


def asks(message: str) -> bool:
    """Whether this asks if some shop or office without a name is open."""

    return _asked(message) is not None


def note(message: str, today: date, land: str | None) -> str:
    """What the model is told with the question, or ``""``."""

    found = _asked(message)
    if found is None:
        return ""
    day = (found["day"] or "today").casefold().split()[-1].removesuffix("s")
    if day in _DAYS:
        then = today + timedelta(days=(_DAYS.index(day) - today.weekday()) % 7)
        named = "That day"
    else:
        then = today + timedelta(days=day == "tomorrow")
        named = "Tomorrow" if day == "tomorrow" else "Today"
    what, where = " ".join(found["what"].casefold().split()), f" in {land}" if land else ""
    return (
        f"({named} is {then:%A}, {then.day} {then:%B %Y}. You do not know which {what} I mean and "
        f"cannot look it up. Start with the day, then say whether that is usually open on a "
        f"{then:%A}{where}, and that a public holiday can change it. Three sentences at most.)"
    )
