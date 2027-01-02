"""Questions whose answer is one line in the box at the top of an article.

Who holds an office and on which day a festival falls change, and a small model gives what it
has learned although the right line is in front of it. So Neo reads the line itself.
"""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING

from app.services.search import places
from app.services.search.content import KEY_FACTS_PREFIX
from app.services.search.intent import changes_with_time, won_last

if TYPE_CHECKING:
    from app.services.search.types import EvidenceChunk

_WHO_IS = re.compile(
    r"^(?:(?:hey|hi|hello|ok|so|and|neo|please|tell me|do you know|can you tell me)\b[\s,]*)*"
    r"who(?:['\u2019]?s| is| are)? (?:(?:now|currently|today) )?(?:the )?"
    r"(?:(?:current|new|present|acting) )?(?P<what>[^?!\n]{3,80}?)"
    r"(?: (?:now|right now|currently|today|at the moment|these days))?[\s?.!]*$", re.I,
)
_HOLDER = re.compile(
    r"Incumbent: (?P<name>[^\W\d_][^;,()\d]{2,60}?)(?:,? since (?P<since>[^;()]{4,30}?))?"
    r"\s*(?:\([^()]*\)\s*)?(?:;|$)"
)
_PERSON_AND_ROLE = re.compile(r"([^\W\d_][^(),;:]{2,60}?)\s*\(([^()]{2,80})\)")
_LEADS = {"ceo": r"CEO|chief executive", "chairman": r"chair(?:man|woman|person)?"}


def _meant_by(text: str) -> set[str]:
    """The words of an office or a company, with one name for each country."""

    text = re.sub(r"\bpm\b", "prime minister", text, flags=re.I)
    words = re.findall(r"[^\W_][\w.\u2019'-]*", text)
    said: list[str] = []
    at = 0
    while at < len(words):
        for size in (3, 2, 1):
            part = " ".join(words[at : at + size])
            part = re.sub(r"['\u2019]s$", "", part)
            land = places.known_country("US" if part.casefold() in {"us", "u.s"} else part)
            if land is not None:
                said += places.key(land.name).split()
                at += size
                break
        else:
            said += places.key(re.sub(r"['\u2019]s$", "", words[at])).split()
            at += 1
    return set(said) - {"of", "the", "and", "a", "an", "for", "in", "at"}


def office_holder(query: str, chunks: list[EvidenceChunk]) -> tuple[str, str, int] | None:
    """Who holds an office: the name, a sentence and the number of the page.

    "Who is the prime minister of the UK?" has its answer in one line at the top of the article
    about that office. Small models read past it, and give the name they have learned.
    """

    asked = _WHO_IS.match(" ".join(query.split()))
    if asked is None:
        return None
    meant = _meant_by(asked["what"])
    for chunk in chunks:
        facts, title = chunk.text, re.sub(r" [-\u2013|] Wikipedia$", "", chunk.source_title or "")
        if KEY_FACTS_PREFIX not in facts or not title:
            continue
        its = _meant_by(title)
        if its == meant and (held := _HOLDER.search(facts)):
            name = held["name"].strip()
            what = f"the {title}" if len(title.split()) > 1 else title.lower()
            line = f"{name} has been {what} since {held['since'].strip()}" if held["since"] else (
                f"{name} is {what}"
            )
            return name, line, chunk.source_index
        for role, written in _LEADS.items():
            if its and meant == its | {role}:
                leads = re.compile(rf"(?<!vice )(?<!vice-)(?<!former )\b(?:{written})\b", re.I)
                names = [
                    found[1].strip() for found in _PERSON_AND_ROLE.finditer(facts)
                    if leads.search(found[2])
                ]  # fmt: skip
                if len(names) == 1:
                    shown = role.upper() if role == "ceo" else role
                    return names[0], f"{names[0]} is the {shown} of {title}", chunk.source_index
    return None


#: The row of a cup or a league that says who won it last, and what stands in it.
_LAST_WINNER = re.compile(
    r"(?:^|[:;,] )(?:(?:current|defending|reigning) champions?|(?:current )?holders?|most recent|"
    r"(?:currently )?held by): (?P<who>[^;\n]{1,200})", re.I | re.M,
)
_ONE_WINNER = re.compile(r"(?P<name>[^\W\d_][^()]{1,60}?)(?P<more>(?: ?\([^()]{1,30}\))*)\s*")
#: Said or left out of the name of a cup without meaning another one.
_SAID_OR_NOT = {"icc", "uefa", "men"}


def _the_same_cup(name: str, title: str) -> bool:
    """"IPL" is the Indian Premier League, and the T20 World Cup is the men's."""

    asked, its = _meant_by(name) - _SAID_OR_NOT, _meant_by(title) - _SAID_OR_NOT
    return bool(asked) and (asked == its or is_short_for(name, title))


def is_short_for(name: str, title: str) -> bool:
    if re.search(r"\d", title):
        return False  # "2026 Indian Premier League" is one year of it
    words = [word for word in re.findall(r"[^\W_]+", title) if word[0].isupper()]
    return 3 <= len(name) <= 6 and name.casefold() == "".join(word[0] for word in words).casefold()


def last_winner(query: str, chunks: list[EvidenceChunk]) -> tuple[str, int] | None:
    """Who won a cup or a league last, as the box of its article says: a sentence and the page."""

    name = won_last(query)
    if name is None:
        return None
    for chunk in chunks:
        title = re.sub(r" [-\u2013|] Wikipedia$", "", chunk.source_title or "")
        if KEY_FACTS_PREFIX not in chunk.text or not title or not _the_same_cup(name, title):
            continue
        found = _LAST_WINNER.findall(chunk.text)
        # One for men and one for women, or for singles and doubles: the page has to be read.
        one = _ONE_WINNER.fullmatch(found[0]) if len(found) == 1 else None
        if one is not None:
            more = re.sub(r"\(\s+|\s+\)", lambda m: m[0].strip(), one["more"]).strip()
            winner = f"{one['name'].strip()} {more}".strip()
            line = f"{title}: the current champion is {winner}"
            when = re.search(r"(?:; |: )(?:latest|last) edition: (20\d\d)\b", chunk.text, re.I)
            return f"{line}. Latest edition: {when[1]}" if when else line, chunk.source_index
    return None


_MONTHS = (
    "January February March April May June July August September October November December".split()
)
_MONTH = rf"(?P<month>{'|'.join(_MONTHS)})"
_ON_THE = re.compile(
    rf"(?P<day>\d{{1,2}})(?: ?[\u2013-] ?\d{{1,2}})? {_MONTH}|"
    rf"{_MONTH.replace('month', 'month2')},? (?P<day2>\d{{1,2}})"
)
_YEARS = re.compile(r"(?:^|; |: )(?P<year>20\d\d) date: (?P<on>[^;]{3,90})(?=;|$)")
_HELLO = (
    r"^(?:(?:hey|hi|hello|ok|so|and|neo|please|tell me|do you know|can you tell me)\b[\s,]*)*"
)
_WHAT = (
    r"(?:the )?(?:next )?(?P<what>[^?!\n\d]{3,50}?)"
    r"(?: (?:be|fall|start|begin|celebrated|going to be))?"
    r"(?: (?:in )?(?P<year>20\d\d|this year|next year))?[\s?.!]*$"
)
_WHEN = (
    re.compile(
        rf"{_HELLO}(?:when|(?:on )?(?:what|which) (?:date|day))"
        rf"(?:['\u2019]?s| is| will| does)? {_WHAT}", re.I,
    ),
    re.compile(
        rf"{_HELLO}how (?:many (?:days|weeks)|long|far)(?: (?:is it|are there|is there|left|away|"
        rf"more|to go|remain(?:ing)?))* (?:until|till|to|before|for|is) {_WHAT}", re.I,
    ),
)


def day_of(query: str, chunks: list[EvidenceChunk], today: date) -> tuple[str, int] | None:
    """On which day a festival falls next: a sentence and the number of the page."""

    asked = next((m for each in _WHEN if (m := each.match(" ".join(query.split())))), None)
    if asked is None:
        return None
    meant = _meant_by(asked["what"])
    said = (asked["year"] or "").casefold()
    year = {"": None, "this year": today.year, "next year": today.year + 1}.get(said) or (
        int(said) if said.isdigit() else None
    )
    for chunk in chunks:
        title = re.sub(r" [-\u2013|] Wikipedia$", "", chunk.source_title or "")
        if KEY_FACTS_PREFIX not in chunk.text or not meant or _meant_by(title) != meant:
            continue
        for row in _YEARS.finditer(chunk.text):
            first = _first_day(row["on"], int(row["year"]))
            if first is None or (int(row["year"]) != year if year else first < today):
                continue
            return _told(title, first, row["on"].strip(), today), chunk.source_index
    return None


def without_home(query: str, home: str | None) -> str:
    """The question as it was asked, before Neo added the person's country."""

    asked = " ".join(query.split())
    return re.sub(rf" (?:in|from) {re.escape(home)}$", "", asked) if home else asked


_VISA = re.compile(
    r"\bvisas?\b.*?\b(?:for|to|in|enter|visit|visiting)\s+(?:the\s+)?"
    r"(?P<there>[^\W\d_][\w .'-]{2,40}?)"
    r"(?=\s+(?:from|as|with|if|when|for|on|next|this|in)\b|[?!.,;]|$)|"
    r"^(?P<first>[^\W\d_][\w .'-]{2,30}?)\s+visas?\b", re.I,
)


def visa_for(asked: str) -> str | None:
    """The country somebody asks a visa for. The rules stand in its own article, and not in
    "Visa requirements for Thai citizens", which has the most words of the question."""

    if re.search(r"\bvisa (?:card|debit|credit)|\b(?:debit|credit) card", asked, re.I):
        return None
    found = _VISA.search(asked[:200])
    while found is not None:
        name = re.sub(r"^(?:visit|enter|go to|travel to)\s+(?:the\s+)?", "",
                      found["there"] or found["first"], flags=re.I)  # fmt: skip
        if (land := places.known_country(name)) is not None:
            return "the United Kingdom" if land.name == "Britain" else land.name
        found = _VISA.search(asked[:200], found.start() + 1)
    return None


def article(query: str, home: str | None = None) -> str | None:
    """What the article is called that has the answer in its box: "Diwali", "Nestle"."""

    asked = without_home(query, home)
    if (land := visa_for(asked)) is not None:
        return f"Visa policy of {land}"
    if (cup := won_last(asked)) is not None:
        return cup
    found = next((m for each in _WHEN if (m := each.match(asked))), None)
    if found is not None:
        return found["what"].strip()
    found = _WHO_IS.match(asked)
    if found is None or changes_with_time(asked) is None:
        return None
    what = re.sub(r"['\u2019]s\b", "", found["what"]).strip()
    led = re.sub(r"^(?:ceo|chair(?:man|woman|person)) of | (?:ceo|chair(?:man|woman|person))$", "",
                 what, flags=re.I)  # fmt: skip
    return led or what


def is_it(name: str, title: str) -> bool:
    title = title.removesuffix(" - Wikipedia")
    return bool(name) and (_meant_by(name) == _meant_by(title) or _the_same_cup(name, title))


def _first_day(written: str, year: int) -> date | None:
    found = _ON_THE.search(written)
    if found is None:
        return None
    try:
        return date(
            year, _MONTHS.index(found["month"] or found["month2"]) + 1,
            int(found["day"] or found["day2"]),
        )
    except ValueError:
        return None


def _told(name: str, first: date, written: str, today: date) -> str:
    left = (first - today).days
    away = {0: "today", 1: "tomorrow"}.get(left, f"in {left} days")
    if len(re.findall(r"\d+", re.sub(r"\b20\d\d\b", "", written))) > 1:
        # Two days, or several: the line as it stands.
        line = f"{name} {first.year}: {written}"
        return f"{line}. The first of these days is {away}" if left >= 0 else line
    line = f"{first:%A}, {first.day} {first:%B} {first.year}"
    return f"{name} is on {line}, {away}" if left >= 0 else f"{name} was on {line}"
