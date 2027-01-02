"""Which place a name means, and which clock that place keeps.

The clocks come from the time zone data Neo carries, so most of them need no internet.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from importlib import resources
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, available_timezones

from app.services.disclosure import Label, label_of, public
from app.services.llm import GenerationCancelled, LLMMessage
from app.services.provider_runtime.scheduler import Preempted
from app.services.search.query_guard import QueryGuard

if TYPE_CHECKING:
    from app.services.llm import LLMClient

_LOG = logging.getLogger("neo.chat.routing")
#: A country with more different times than this is asked about instead of listed.
_MOST_TIMES = 3
#: What countries are called every day and the time zone data does not write.
_ALSO_CALLED = {
    "us": "US", "usa": "US", "u s": "US", "u s a": "US", "america": "US", "uae": "AE",
    "united kingdom": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "holland": "NL", "korea": "KR",
}  # fmt: skip


@dataclass(frozen=True)
class Clocks:
    """A place with its time zones: one for a city, several for a wide country."""

    name: str
    zones: tuple[str, ...]

    def times(self, now: datetime) -> dict[str, list[str]]:
        """The zones by what their clocks show at this moment."""

        shown: dict[str, list[str]] = {}
        for zone in self.zones:
            shown.setdefault(now.astimezone(ZoneInfo(zone)).isoformat(), []).append(zone)
        return shown


def key(name: str) -> str:
    """A name as it is compared: no accents, no capitals, no points or dashes."""

    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    plain = re.sub(r"[._/\-‐-―]+", " ", plain.casefold().replace("&", " and ").replace("’", "'"))
    return re.sub(r"^the ", "", " ".join(plain.split()).strip(" ,?!"))


def _rows(name: str, between: str = "\t") -> list[list[str]]:
    text = resources.files("tzdata").joinpath("zoneinfo", name).read_text(encoding="utf-8")
    return [line.split(between) for line in text.splitlines() if line and line[0] != "#"]


@lru_cache(maxsize=1)
def _tables() -> tuple[dict[str, Clocks], dict[str, Clocks], dict[str, str]]:
    """Cities by name, countries by name and by code, and the country of each zone."""

    try:
        named, placed = _rows("iso3166.tab"), _rows("zone.tab")
        older = {row[2]: row[1] for row in _rows("tzdata.zi", " ") if row[0] == "L"}
    except (ImportError, OSError):
        _LOG.warning("time_zone_tables_missing")
        return {}, {}, {}
    country_of = {row[2]: row[0] for row in placed}
    countries: dict[str, Clocks] = {}
    bases = [key(row[1].partition("(")[0]) for row in named]
    for (code, name), base in zip(named, bases, strict=True):
        zones = tuple(zone for zone, its in country_of.items() if its == code)
        if not zones:
            continue
        words = re.fullmatch(r"(.+?) \((.+)\)(.*)", name)
        first, aside = (words[1], words[2]) if words else (name, "")
        known = Clocks(f"{aside} {first}" if bases.count(base) > 1 and aside else first, zones)
        countries[code] = countries[key(name)] = countries[key(known.name)] = known
        if aside and bases.count(base) == 1:
            countries[base] = countries[key(aside)] = known
    regions = {zone.partition("/")[0] for zone in country_of}
    cities = {"utc": Clocks("UTC", ("UTC",)), "gmt": Clocks("GMT", ("GMT",))}
    for zone in sorted(available_timezones()):
        region, _, city = zone.partition("/")
        # Older names of the same zones are cities as well, except in Australia ("South").
        if region in regions and city and "/" not in city:
            if region != "Australia" or zone in country_of:
                if city in {"Christmas", "Easter"}:
                    city += "_Island"  # the days are meant far more often
                cities[key(city)] = Clocks(city.replace("_", " "), (zone,))
    for link, zone in older.items():  # what some systems still say ("Asia/Calcutta")
        if zone in country_of:
            country_of.setdefault(link, country_of[zone])
    return cities, countries, country_of


def known(name: str) -> Clocks | None:
    """The clocks of a city or country the time zone data names, or ``None``."""

    return _tables()[0].get(key(name)) or known_country(name)


def known_country(name: str) -> Clocks | None:
    countries, asked = _tables()[1], name.strip(" .,?!")
    code = asked if len(asked) == 2 and asked.isupper() else _ALSO_CALLED.get(key(asked), "")
    return countries.get(key(asked)) or countries.get(code)


def country(code: str | None) -> Clocks | None:
    return _tables()[1].get(code or "")


def code_of(land: str) -> str | None:
    """The code of a country by its name."""

    clocks = known_country(land)
    return clocks and next((row[0] for row in country_rows() if country(row[0]) == clocks), None)


def country_rows() -> list[list[str]]:
    """Code and name of every country that has a clock."""

    return [row for row in _rows("iso3166.tab") if row[0] in _tables()[1]]


def home_country(timezone: str | None) -> str | None:
    """The country of somebody with this time zone."""

    return _tables()[2].get(timezone or "")


def several(text: str) -> list[str]:
    """"Tokyo and New York" are two places; "Trinidad and Tobago" and "Paris, France" are one."""

    text = text.strip(" .,?!")
    if known(text):
        return [text]
    places: list[str] = []
    for part in re.split(r"\s*,?\s+and\s+|\s*&\s*", text, flags=re.IGNORECASE):
        pieces = [piece for piece in re.split(r"\s*,\s*", part) if piece]
        cities = _tables()[0]
        places += pieces if all(key(piece) in cities for piece in pieces) else [part]
    return [place for place in places if place]


def told(clocks: Clocks, now: datetime, home: ZoneInfo, *, date_only: bool = False) -> str | None:
    """What the clocks of a place show, in a sentence; ``None`` if it has too many times."""

    shown = clocks.times(now)
    if len(shown) > _MOST_TIMES:
        return None

    def says(zone: str) -> str:
        there = now.astimezone(ZoneInfo(zone))
        day = f"{there:%A, %B} {there.day}"
        if date_only:
            return f"{day}, {there.year}"
        time = _time(there)
        return time if there.date() == now.astimezone(home).date() else f"{time} on {day}"

    groups = list(shown.values())
    if len(groups) == 1 or (date_only and len({says(zones[0]) for zones in groups}) == 1):
        zone = groups[0][0]
        return f"It is {says(zone)} in {clocks.name}{f' ({zone})' if zone != clocks.name else ''}."
    each = [f"{says(zones[0])} in {_listed([_city(zone) for zone in zones])}" for zones in groups]
    return f"{clocks.name} has more than one time zone. It is {_listed(each)}."


def _city(zone: str) -> str:
    return zone.rpartition("/")[2].replace("_", " ")


def _listed(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


@dataclass(frozen=True)
class Between:
    """A time in one place, asked for in another: "When it's 9am in London, what time is it
    in Mumbai?" """

    hour: int
    minute: int
    here: str
    there: str


_AT = r"(?P<hour>\d{1,2})(?:[:.](?P<minute>\d\d))?\s*(?P<half>[ap]\.?m\.?)?(?:\s*o'clock)?"
_SAYS = r"(?:when|if)\s+(?:it(?:'s|\s+is)\s+)?" + _AT + r"\s+in\s+(?P<here>[^\d?!,]{2,40}?)"
_ASKS = r"what(?:\s+time|(?:'s|\s+is)\s+the\s+time)(?:\s+(?:is|will|would)\s+it(?:\s+be)?)?\s+"
_THERE = r"(?:in\s+)?(?P<there>(?<=in\s)[^\d?!,]{2,40}?|here)"
_BETWEEN = (
    re.compile(rf"^{_SAYS}\s*,?\s+(?:then\s+)?{_ASKS}{_THERE}[\s?!.]*$", re.I),
    re.compile(rf"^{_ASKS}{_THERE}\s*,?\s+{_SAYS}[\s?!.]*$", re.I),
)


def between(query: str) -> Between | None:
    found = next((match for each in _BETWEEN if (match := each.match(query.strip()))), None)
    if found is None:
        return None
    hour, minute, half = int(found["hour"]), int(found["minute"] or 0), (found["half"] or "")[:1]
    if half and 1 <= hour <= 12:
        hour = hour % 12 + (12 if half.casefold() == "p" else 0)
    elif half:
        return None
    if hour > 23 or minute > 59:
        return None
    return Between(hour, minute, found["here"].strip(), found["there"].strip())


def told_between(asked: Between, here: Clocks, there: Clocks, now: datetime) -> str | None:
    """The answer, by today's clocks; ``None`` where one of the two has several times."""

    if len(here.times(now)) > 1 or len(there.times(now)) > 1:
        return None
    zone = ZoneInfo(here.zones[0])
    first = now.astimezone(zone).replace(hour=asked.hour, minute=asked.minute)
    other = first.astimezone(ZoneInfo(there.zones[0]))
    days = (other.date() - first.date()).days
    day = {0: "", 1: " the next day", -1: " the day before"}[days]
    return (
        f"When it is {_time(first)} in {here.name} ({here.zones[0]}), "
        f"it is {_time(other)}{day} in {there.name} ({there.zones[0]})."
    )


@dataclass(frozen=True)
class Apart:
    """Two places whose clocks are compared; ``here`` is "here" for the person's own."""

    here: str
    there: str


_LEAD_IN = (
    r"^(?:(?:and|so|ok|hey|hi|neo|please|tell me|what(?:'s|\s+is|\s+would\s+be)?|"
    r"how\s+(?:much|big)\s+is|the|current)\b[\s,]*)*"
)
_A_NAME = r"[^\d?!,]{2,40}?"
_APART = (
    re.compile(
        rf"{_LEAD_IN}(?:time|hours?)\s+difference\s+(?:is\s+(?:there\s+)?)?(?:between|from)\s+"
        rf"(?P<here>{_A_NAME})\s+(?:and|to|&)\s+(?P<there>{_A_NAME})[\s?!.]*$", re.I,
    ),
    re.compile(
        rf"{_LEAD_IN}(?:time|hours?)\s+difference\s+(?:to|with|for|in)\s+"
        rf"(?P<there>{_A_NAME})[\s?!.]*$", re.I,
    ),
    re.compile(
        rf"^how\s+(?:many\s+hours|far)\s+(?:ahead|behind)(?:\s+of\s+(?P<here>{_A_NAME}))?\s+is\s+"
        rf"(?P<there>{_A_NAME})[\s?!.]*$", re.I,
    ),
    re.compile(
        rf"^how\s+(?:many\s+hours|far)\s+is\s+(?P<there>{_A_NAME})\s+(?:ahead|behind)"
        rf"(?:\s+(?:of\s+)?(?P<here>{_A_NAME}))?[\s?!.]*$", re.I,
    ),
)
YOUR_OWN = "your own time zone"
_WITH_THE = re.compile(r"(?:uk|usa?|uae|united|netherlands|philippines|maldives|bahamas)\b", re.I)
_MINE = re.compile(r"(?:here|me|(?-i:us)|my (?:place|time|city|country)|home)", re.I)


def apart(query: str) -> Apart | None:
    """ "What is the time difference between India and the UK?" """

    asked = " ".join(query.replace("\u2019", "'").split())
    found = next((match for each in _APART if (match := each.match(asked))), None)
    if found is None:
        return None
    here = (found["here"] or "here").strip() if "here" in found.re.groupindex else "here"
    here, there = re.sub(r"^the\s+", "", here, flags=re.I), found["there"].strip()
    if _MINE.fullmatch(there):
        here, there = there, here
    here = "here" if _MINE.fullmatch(here) else here
    there = re.sub(r"^the\s+", "", there, flags=re.I)
    if there == "here" or not any(
        name[:1].isupper() or known(name) or known_country(name) for name in (here, there)
    ):
        return None  # "between the two laps"
    return Apart(here, there)


def told_apart(here: Clocks, there: Clocks, now: datetime) -> str | None:
    """How far their clocks are apart; ``None`` where the first has several times."""

    if len(here.times(now)) > 1:
        return None
    zone = ZoneInfo(here.zones[0])
    if len(there.times(now)) > 1:
        line = told(there, now, zone)
        where = "here" if here.name == YOUR_OWN else f"in {here.name}"
        return line and f"It is {_time(now.astimezone(zone))} {where}. {line}"
    other = ZoneInfo(there.zones[0])

    def minutes(at: datetime) -> int:
        ahead = at.astimezone(other).utcoffset() - at.astimezone(zone).utcoffset()
        return round(ahead.total_seconds() / 60)

    def length(of: int) -> str:
        hours, rest = divmod(abs(of), 60)
        said = [f"{hours} hour{'s' if hours != 1 else ''}"] if hours else []
        return " ".join([*said, f"{rest} minutes"] if rest else said) or "the same"

    first, second = now.astimezone(zone), now.astimezone(other)
    days = (second.date() - first.date()).days
    day = {0: "", 1: " the next day", -1: " the day before"}[days]
    apart_now, later = minutes(now), minutes(now + timedelta(days=182))
    def called(name: str) -> str:
        return f"the {name}" if _WITH_THE.match(name) else name

    mine, far = here.name == YOUR_OWN, called(there.name)
    whom, where = ("you", "here") if mine else (called(here.name), f"in {called(here.name)}")
    said = (
        f"{far} has the same time as {whom}: it is {_time(first)}." if not apart_now
        else f"{far} is {length(apart_now)} {'ahead of' if apart_now > 0 else 'behind'} "
        f"{whom}: when it is {_time(first)} {where}, it is {_time(second)}{day} in {far}."
    )
    said = said[0].upper() + said[1:]
    if later != apart_now:
        said += f" For part of the year it is {length(later)}, because of summer time."
    return said


def _time(at: datetime) -> str:
    return f"{at.hour % 12 or 12}:{at:%M %p}"


_MEANT_PROMPT = """Somebody asks for the weather or the time in a place, and the map does not know \
which place the name means. Say which towns to look for on the map, at most three.

Reply with one JSON object and nothing else: {"towns": ["<name>", "<name>"], \
"region": "<state or province>", "country": "<two letter country code>"}

- A city, town or village: its name today, then an older or other name.
- A state, province, region, island or country: its capital, then its largest cities.
- Several places with this name: the best known one, unless one is in the person's own country.
- No place at all, or one you do not know: {"towns": [], "region": "", "country": ""}"""
_MEANT_SHAPE = {
    "type": "object",
    "properties": {
        "towns": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        "region": {"type": "string"},
        "country": {"type": "string"},
    },
    "required": ["towns", "region", "country"],
}


@dataclass(frozen=True)
class Meant:
    """What the chat model takes a name for: towns to look for, and where."""

    towns: tuple[str, ...]
    region: str
    country: str


def meant(
    name: str,
    llm: LLMClient | None,
    *,
    home: str | None = None,
    label: Label | None = None,
    asked: str | None = None,
) -> Meant | None:
    """The towns the chat model takes ``name`` for, or ``None``. ``asked`` is the message it
    comes from: a piece of a credential does not look like one."""

    if llm is None or QueryGuard(name, asked).sensitive is not False:
        return None
    own = country(home)
    try:
        raw = llm.chat_with_metadata(
            [
                LLMMessage(
                    role="system", content=_MEANT_PROMPT, source_label=public("builtin:place")
                ),
                LLMMessage(
                    role="user",
                    content=f"PLACE: {name}" + (f"\nTHE PERSON IS IN: {own.name}" if own else ""),
                    source_label=label_of(label),
                ),
            ],
            temperature=0.0,
            num_predict=200,  # a small model can go on naming towns for ever
            json_schema=_MEANT_SHAPE,
        ).content
        text = llm.clean_response(raw) if hasattr(llm, "clean_response") else raw
        found = re.search(r"\{.*\}", text, re.DOTALL)
        said = json.loads(found.group(0)) if found else {}
        towns = tuple(str(town).strip() for town in said["towns"][:3] if str(town).strip())
        land = known_country(str(said["country"]))
    except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
        raise
    except Exception as exc:  # noqa: BLE001 - a model that does not help changes nothing
        _LOG.warning("place_check_failed error=%s", type(exc).__name__)
        return None
    if not towns or land is None:
        return None
    return Meant(towns, str(said.get("region") or ""), _tables()[2][land.zones[0]])
