"""What a question about the weather asks for: the place, the days, and rain or the sun.

Read from the words, without a model. A small one takes "on Sunday" for today, and "Goa next
week" for the name of a place.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.services.search import places
from app.services.search.live_data import DayAhead, WeatherForecast, WeatherReport, degrees

_MOST_CHARS = 160

_SUN = re.compile(
    r"\b(?:sun ?rises?|sun ?sets?|sun (?:come|comes|go|goes) (?:up|down)|sun ?(?:up|down)|"
    r"(?:gets?|getting) dark|gets? light)\b", re.I,
)
_RAIN = re.compile(
    r"\b(?:rain(?:s|ing|y)?|snow(?:s|ing|y)?|umbrella|rain ?coat|storms?|thunder ?storms?)\b", re.I
)
_WEATHER = re.compile(
    r"\b(?:weather|forecast|temperatures?|how (?:hot|cold|warm)|sunny|cloudy)\b", re.I
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEKDAY = "|".join(_WEEKDAYS)
_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_MONTH = "|".join(f"{name[:3]}(?:{name[3:]})?" for name in _MONTHS)
_DAYS = re.compile(
    rf"\b(?:(?P<after>(?:the )?day after tomorrow|overmorrow)|(?P<tomorrow>tomorrow)|"
    r"(?P<today>today|tonight|right now|now|currently|at the moment|"
    r"this (?:morning|afternoon|evening))|"
    r"(?P<weekend>(?:(?:on|over|at|for) )?(?:the |this |next |coming )*weekend)|"
    r"(?P<next_week>(?:for |in )?(?:the )?next week)|"
    r"(?P<this_week>(?:for |in )?(?:the |this )week)|"
    r"(?:(?:for|in|over) )?(?:the )?(?:next|coming) "
    r"(?P<many>\d{1,2}|two|three|four|five|six|seven|few) days|"
    r"in (?P<in_days>\d{1,2}|two|three|four|five|six|seven) days|"
    rf"(?:(?:on|for|by) )?(?:(?:this|next|coming) )?(?P<weekday>{_WEEKDAY})(?:'s)?|"
    rf"(?:(?:on|for) )?(?:the )?(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<month>{_MONTH})|"
    rf"(?:(?:on|for) )?(?P<month2>{_MONTH}) (?P<day2>\d{{1,2}})(?:st|nd|rd|th)?)"
    r"(?: (?P<part>morning|afternoon|evening|night))?\b(?!\s*(?:degrees|°))", re.I,
)
_ANOTHER_TIME = re.compile(
    r"\b(?:yesterday|last (?:week|weekend|month|year|night|summer|winter)|ago|"
    r"(?:this|next|every|each) (?:month|year|summer|winter|spring|autumn)|20\d\d|19\d\d|"
    rf"(?:in|during|for|around|by|of|mid|early|late)[ -](?:the )?(?:{_MONTH}|summer|winter|spring|"
    r"autumn|monsoon|rainy season)|historical|average|normally|usually|best time)\b", re.I,
)
#: Looked for before the days are taken out: "last Monday" holds a day that is ahead as well.
_GONE = re.compile(
    rf"\b(?:last|past|previous) (?:{_WEEKDAY}|(?:\d{{1,2}}|two|three|four|five|six|seven|few|"
    r"couple of) (?:days|weeks|months|years))\b", re.I,
)
_MEANS = re.compile(
    r"what(?:'s| is| are| does)? (?:an? )?(?:weather|forecast|temperature|rain|snow|storm|"
    r"thunder ?storm|sun ?rise|sun ?set|umbrella)s?(?: mean)?", re.I,
)
_TELLS = re.compile(
    r"(?:(?:and|but|oh|well|so|yes|no|wow|ugh|hey|hi|neo)\b[\s,]*)*"
    r"(?:it(?:'?s| is| was| will| has)|i|i'\w+|we|they|he|she|there(?:'s| is| was| will)|"
    r"(?:today|tomorrow|the \w+) (?:is|was|will))\b"
    r"(?! (?:want|need|would like) to know)", re.I,
)
_THERE = re.compile(r"(?<!\bis )(?<!\bare )(?<!\bwill )(?<!\bbe )\bthere\b(?! be\b)", re.I)
_GOES_ON = re.compile(
    r"\b(?:(?:what|how) about|then|so|also|the whole|all of|next|for|on)\b", re.I
)
_NUMBER = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "few": 4}
#: Everything else that such a question is made of. What is left is the place.
_AROUND = re.compile(
    r"^(?:and\b\s*)?(?:(?:hey|hi|hello|ok|okay|so|neo|please|quick|can you|could you|tell me|"
    r"show me|check|give me|get me|do you know|i want to know|what's|whats|how's|hows|what|when|"
    r"how|which|is|are|will|would|does|do|be|it|the|a|an|there|going to|gonna|like|look|looking|"
    r"have|get|gets|hot|cold|warm|time|at what|exact|i|we|need|needs?|to take|to bring|to carry|"
    r"take|bring|carry|should|my|local|current|daily|hourly|outside|expected|any|chances?|of|much|"
    r"about|out|really|your|today's|tomorrow's|tonight's)\b[\s,]*)*", re.I,
)
_TAIL = re.compile(
    r"(?:\s*\b(?:please|be|like|going to be|for me|outside|again|look|looking|is|will|get|there|"
    r"thanks|thank you|neo|exactly)\b)+$", re.I,
)
_BEFORE_A_PLACE = re.compile(r"^(?:(?:in|for|at|near|over|around|of)\s+)+(?:the\s+)?", re.I)
_NO_PLACE = re.compile(
    r"^(?:(?:it|that|this|here|there|general|space|celsius|fahrenheit|degrees|winter|summer|spring|"
    r"autumn|fall|my|our|your|a|an|me|us|home|hell|heaven|bed|front|case|total|particular|"
    rf"{_MONTH})\b|.*\b(?:in|for|at|on|is|are|and|or|if|so|that|when|with|than|to|my|you|i|games?|"
    r"movies?|songs?|books?|stock|stocks|app|apps|api|oven|fridge|body|water|room|cpu|gpu|sales|"
    r"market|budget)\b)", re.I,
)
_LETTERS = re.compile(r"[^\W\d_][^\W\d_ .,'\u2019-]*(?:[ .,'\u2019-]+[^\W\d_]+){0,4}\.?")


@dataclass(frozen=True)
class Asked:
    """``place`` is "" where none is named. ``days`` is "today", "tomorrow", a day or two days
    with a stroke between them, as an intent keeps it."""

    about: str  # "weather", "rain" or "sun"
    place: str
    days: str


def about(text: str) -> str | None:
    """Rain, the sun or the weather, whichever the words name."""

    if _SUN.search(text):
        return "sun"
    return "rain" if _RAIN.search(text) else "weather" if _WEATHER.search(text) else None


def asked(text: str, today: date) -> Asked | None:
    """A whole question about the weather; ``None`` for anything that holds more than that."""

    if only_tells(text) or about_the_thing(text):
        return None
    said = " ".join(text.replace("\u2019", "'").split()).strip(" ?!.,")
    if not 0 < len(said) <= _MOST_CHARS or (what := about(said)) is None:
        return None
    rest, days = _without_days(said, today)
    if days is None:
        return None
    for signal in (_SUN, _RAIN, _WEATHER):
        rest = signal.sub(" | ", rest)
    # The question stands on one side of the word, the place on the other, or on both.
    parts = []
    for part in rest.split("|"):
        part = _TAIL.sub("", _AROUND.sub("", " ".join(part.split()).strip(" ,") + " ").strip())
        part = re.sub(r"^'s\b", "", part).strip(" ,")
        if part and not re.fullmatch(r"(?:in|for|at|on|the|of|be|to|'s)", part, re.I):
            parts.append(part)
    if not parts and _THERE.search(said):
        return None  # the place is one that was talked of before
    if not parts:
        # "How hot is it?" may be about the soup that was talked of before.
        plain = what != "weather" or re.search(r"\b(?:weather|forecast|outside)\b", said, re.I)
        return Asked(what, "", days) if plain else None
    if len(parts) > 1:
        return None
    place = _BEFORE_A_PLACE.sub("", parts[0])
    led = place != parts[0]
    place = re.sub(r"'s$", "", place).strip(" ,.")
    if not _LETTERS.fullmatch(place) or _NO_PLACE.match(place):
        return None
    sure = places.known(place) is not None
    # "How hot is the sun?", "forecast for sales": only a name is a place there.
    plain = led and re.search(r"\b(?:weather|rain|sun)", said, re.I) is not None
    if not (sure or plain or (led and place[0].isupper() and "forecast" not in said.lower())):
        return None
    return Asked(what, place, days)


def only_tells(text: str) -> bool:
    """"It's raining" tells something, and asks for nothing."""

    return "?" not in text and _TELLS.match(text.replace("\u2019", "'").strip()) is not None


def about_the_thing(text: str) -> bool:
    """"What is rain?" is about rain itself, and not about today's."""

    said = " ".join(text.replace("\u2019", "'").split()).strip(" ?!.,")
    return len(said) <= 60 and _MEANS.fullmatch(said) is not None


def asked_there(text: str, today: date) -> Asked | None:
    """"When is sunset there?": a question about the place that was talked of before."""

    if len(text) > _MOST_CHARS or _THERE.search(text) is None:
        return None
    found = asked(_THERE.sub(" ", text), today)
    return found if found is not None and not found.place else None


def more_days(text: str, today: date) -> str | None:
    """The days of "and on Sunday?", which says nothing else."""

    if len(text) > _MOST_CHARS or _DAYS.search(text) is None:
        return None
    rest, days = _without_days(" ".join(text.replace("\u2019", "'").split()), today)
    if days is None:
        return None
    rest = _GOES_ON.sub(" ", rest)
    return None if _AROUND.sub("", rest.strip(" ?!.,") + " ").strip(" ?!.,") else days


def query(about: str | None, place: str, days: str) -> str:
    """The question as an intent keeps it. ``about`` reads it back."""

    words = {"sun": "Sunrise and sunset", "rain": "Rain"}.get(about or "", "Weather")
    return f"{words} in {place} {days}"


def of_another_time(text: str) -> bool:
    """Whether the weather of last week, of June or of the winter is asked for: for the web."""

    if len(text) > _MOST_CHARS:
        return False
    return bool(_GONE.search(text) or _ANOTHER_TIME.search(_DAYS.sub(" ", text)))


def days_in(text: str, today: date) -> str | None:
    """Only the days: for "and on Sunday?"."""

    said = " ".join(text.replace("\u2019", "'").split())
    if len(said) > _MOST_CHARS:
        return None
    rest, days = _without_days(said, today)
    return days if rest != said else None


def without_days(text: str) -> str:
    """"Goa next week" without the week."""

    return " ".join(_DAYS.sub(" ", text).split()).strip(" .,?!")


def _without_days(said: str, today: date) -> tuple[str, str | None]:
    """The text without the words for a day, and the day. ``None`` for two different ones."""

    found = list(_DAYS.finditer(said))
    days = {_days(match, today) for match in found if not match["today"]}
    if len(days) > 1 or None in days:
        return said, None
    if of_another_time(said):
        return said, None
    return _DAYS.sub(" ", said), days.pop() if days else "today"


def _days(found: re.Match[str], today: date) -> str | None:
    if found["tomorrow"]:
        return "tomorrow"
    if found["after"]:
        return str(today + timedelta(days=2))
    if found["in_days"]:
        return str(today + timedelta(days=_count(found["in_days"])))
    if found["many"]:
        return f"{today}/{today + timedelta(days=_count(found['many']) - 1)}"
    if found["weekend"]:
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        if today.weekday() == 6:
            saturday = today - timedelta(days=1)  # on a Sunday it is this one
        if re.search(r"\bnext\b", found["weekend"], re.I) and today.weekday() >= 5:
            saturday += timedelta(days=7)
        return f"{max(saturday, today)}/{saturday + timedelta(days=1)}"
    if found["this_week"]:
        return f"{today}/{today + timedelta(days=6)}"
    if found["next_week"]:
        monday = today + timedelta(days=7 - today.weekday())
        return f"{monday}/{monday + timedelta(days=6)}"
    if found["weekday"]:
        ahead = (_WEEKDAYS.index(found["weekday"].lower()) - today.weekday()) % 7
        return str(today + timedelta(days=ahead)) if ahead else "today"
    month = (found["month"] or found["month2"]).lower()[:3]
    number = next(n for n, name in enumerate(_MONTHS, 1) if name.startswith(month))
    for year in (today.year, today.year + 1):
        try:
            day = date(year, number, int(found["day"] or found["day2"]))
        except ValueError:
            return None
        if day >= today:
            return str(day)
    return None


def _count(written: str) -> int:
    return max(1, _NUMBER.get(written.lower()) or int(written))


def span(days: str, today: date) -> tuple[date, date]:
    """The first and the last day of what ``Asked.days`` says."""

    if days in {"today", "tomorrow"}:
        day = today + timedelta(days=days == "tomorrow")
        return day, day
    first, _, last = days.partition("/")
    return date.fromisoformat(first), date.fromisoformat(last or first)


def called(day: date, today: date) -> str:
    """"Today", "Tomorrow", "On Sunday, 10 January"."""

    near = {0: "Today", 1: "Tomorrow"}.get((day - today).days)
    return near or f"On {day:%A}, {day.day} {day:%B}"


def told(report: WeatherForecast, about: str, today: date, home: str | None) -> str:
    """The answer in words: the day that was asked for, or a line for each day."""

    days, where = report.days, report.place
    if len(days) > 1:
        rows = []
        for day in days:
            low, high = degrees(day.min_c, home), degrees(day.max_c, home)
            line = _sun(day) if about == "sun" else (
                f"{low} to {high}, with {day.condition}.{chance(day)}"
            )
            when = called(day.day, today).removeprefix("On ")
            rows.append(f"- **{when}:** {line[0].upper()}{line[1:]}")
        what = "Sunrise and sunset" if about == "sun" else "Weather"
        return f"{what} in {where}:\n\n" + "\n".join(rows)
    day = days[0]
    when, between = called(day.day, today), f"it will be {_between(day, home)}"
    if about == "sun":
        return f"{when} in {where} {_sun(day)}"
    if about == "rain":
        rain = _rain(day)
        return (
            f"{when} in {where}: {rain[0].lower()}{rain[1:]} "
            f"{between[0].upper()}{between[1:]}, with {day.condition}."
        )
    return f"{when} in {where} {between}, with {day.condition}.{chance(day)}"


def _between(day: DayAhead, home: str | None) -> str:
    return f"between {degrees(day.min_c, home)} and {degrees(day.max_c, home)}"


def chance(day: DayAhead | WeatherReport) -> str:
    """How likely it is to get wet, as a sentence that goes on after another."""

    if day.rain_chance is None:
        return ""
    if not day.rain_chance:
        return " No rain or snow is expected."
    return f" The chance of {'snow' if day.snow else 'rain'} is up to {day.rain_chance}%."


def _rain(day: DayAhead) -> str:
    """The answer first: nobody who asks about an umbrella wants to read degrees before it."""

    what = "Snow" if day.snow else "Rain"
    of = day.rain_chance
    if of is None:
        return f"{what} is expected." if day.wet else "No rain or snow is expected."
    if of < 10 and not day.wet:
        return "No rain or snow is expected."
    how = "unlikely" if of < 30 else "possible" if of < 60 else "likely"
    return f"{what} is {how}, with a chance of up to {of}%."


def _sun(day: DayAhead) -> str:
    up, down = day.sunrise, day.sunset
    if up is None or down is None:
        return "has no times for the sun that I could read."
    if down <= up:
        return "the sun does not rise at all."
    if (down - up).total_seconds() >= 86_400:
        return "the sun does not set at all."
    return f"the sun rises at {_clock(up)} and sets at {_clock(down)}, local time."


def _clock(at: datetime) -> str:
    return f"{at.hour % 12 or 12}:{at:%M %p}"
