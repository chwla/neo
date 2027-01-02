"""What "remind me", "in 20 minutes" and "set a timer" mean for an event made in a chat.

The model that reads the message calculates no dates, so a time from now on is turned into the
time of day before it reads it, and whether somebody wants to be reminded is read from their
own words.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

_UNITS = (
    (r"min(?:ute[sn]?|uto[s]?|uti)?\.?", 1),
    (r"h(?:ours?|rs?|eures?|oras?)?|stunden?|or[ae]|horas?", 60),
    (r"days?|tage?n?|jours?|d[ií]as?|giorn[oi]|dias?", 1440),
    (r"weeks?|wochen?|semaines?|semanas?|settiman[ae]", 10080),
)
_UNIT = "|".join(f"(?:{words})" for words, _ in _UNITS)
_AMOUNT = (
    r"(?P<some>half an|an?|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|"
    r"thirty|\d{1,3}(?:[.,]5)?)(?P<half> and a half)?"
)
_WORDS = {
    "half an": 0.5, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20,
    "thirty": 30,
}  # fmt: skip
_FROM_NOW = re.compile(
    rf"\b(?:(?:in|en|dans|tra|fra|em)\s+{_AMOUNT}[\s-]*(?P<unit>{_UNIT})"
    r"(?P<and_half> and a half)?\b(?!\s+(?:before|after|of|from))|"
    rf"{_AMOUNT.replace('<some>', '<some2>').replace('<half>', '<half2>')}[\s-]*"
    rf"(?P<unit2>{_UNIT})\s+from now\b)",
    re.I,
)
_BEFORE = re.compile(
    rf"\b{_AMOUNT}[\s-]*(?P<unit>{_UNIT})\s+(?:before(?:hand)?|in advance|ahead|earlier)\b", re.I
)
#: "An hour and 15 minutes", "1h 30", "90 seconds".
_LONG = (
    rf"(?:{_AMOUNT}[\s-]*(?P<unit>{_UNIT}|sec(?:ond)?s?)(?P<and_half> and a half)?"
    rf"(?:\s*(?:and|,)?\s*(?P<more>\d{{1,2}})(?:[\s-]*(?P<unit2>{_UNIT}|sec(?:ond)?s?))?)?)"
)
_FOR = r"(?:\s+(?:for|to)\s+(?P<what>(?!\d)[^\d\n,.;:?]{2,60}?))?"
_TIMER = tuple(
    re.compile(
        r"^(?:(?:please|neo|hey|hi|ok|can you|could you)[\s,]+)*"
        r"(?:(?:set|start|begin|put on|make)\s+)?(?:me\s+)?(?:(?:an?|the|my)\s+)?"
        rf"{words}{_FOR}(?:\s+please)?[\s.!?]*$",
        re.I,
    )
    for words in (
        rf"{_LONG}\s+(?:timer|countdown)",
        r"(?:(?P<name>[^\W\d_]{3,20})\s+)?(?:timer|countdown)\s+(?:for|of|to|from)?\s*"
        rf"{_LONG}",
    )
)
_REMIND = re.compile(
    r"\bremind(?:er|ers|s|ed)?\b|\blet me forget\b|\b(?:alert|notify|ping|wake) me\b|"
    r"\balarm\b|\btimer\b|\bcountdown\b|"
    r"\berinner\w*|\brappel\w*|\brecu[eé]rda\w*|\brecordatorio\b|\bricorda\w*|\blembr\w*|"
    r"\bherinner\w*|\bnapomn\w*|напомн\w*|याद\s+(?:दिला|करा)\w*|\byaad\s+(?:dila|kara)\w*",
    re.I,
)
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_CLOCK = r"(?P<hour>\d{1,2})(?:[:.](?P<minute>\d\d))?\s*(?P<half_day>[ap]\.?m\.?)?|noon|midnight"
_WHEN = (
    rf"(?:(?P<day>today|tonight|tomorrow|(?:on |this |coming )?(?:{'|'.join(_DAYS)})|"
    rf"daily|every (?:day|morning|afternoon|evening|night|weekday|{'|'.join(_DAYS)})|"
    r"(?:monthly )?on \d{4}-\d\d-\d\d)"
    r"(?:\s+(?:in the )?(?P<part>morning|afternoon|evening|night))?)?"
    rf"(?:(?:^|\s*,?\s*)(?:at|by|for)?\s*(?P<clock>{_CLOCK}))?"
)
_PLEASE = r"^(?:(?:please|hey|hi|ok|neo|can you|could you|would you|will you)[\s,]+)*"
_SIMPLE = (
    re.compile(
        rf"{_PLEASE}remind me\s+{_WHEN}\s*(?:\s(?:to|about|of|that)\s+(?P<what>.+?))?"
        r"[\s.!?]*$",
        re.I,
    ),
    re.compile(
        rf"{_PLEASE}remind me\s+(?:to|about|of|that)\s+(?P<what>.+?)\s+{_WHEN}"
        r"(?:\s+please)?[\s.!?]*$",
        re.I,
    ),
)
_A_DAY = (
    rf"today|tonight|tomorrow|(?:on |this |coming )?(?:{'|'.join(_DAYS)})|"
    r"(?:monthly )?on \d{4}-\d\d-\d\d|"
    rf"daily|every (?:day|morning|afternoon|evening|night|weekday|{'|'.join(_DAYS)})"
)
_HOUR = r"\d{1,2}(?:[:.]\d\d)?(?:\s*[ap]\.?m\b\.?)?|noon|midnight"
#: "At 7 in the evening", and "at 6:30 tomorrow" for "tomorrow at 6:30".
_HALF = re.compile(
    r"\b(?P<hour>\d{1,2}(?:[:.]\d\d)?)(?: (?:in the |(?:at |on )?(?=night))"
    r"(?P<part>morning|afternoon|evening|night))\b",
    re.I,
)
_PART = re.compile(
    rf"\b(?:(?P<day>{_A_DAY}) )?(?P<this>this|in the) (?P<part>morning|afternoon|evening)\b", re.I
)
_TURNED = re.compile(
    rf"\b(?:at|by|for) (?P<clock>{_HOUR})(?: (?P<part>in the (?:morning|afternoon|evening)))?,? "
    rf"(?P<day>{_A_DAY})\b(?! (?:at|morning|afternoon|evening|night)\b)",
    re.I,
)
#: Longer than this, a message is more than one plain wish.
_A_SENTENCE = 300
#: What else people say for "remind me".
_SAYS = rf"(?P<when>{re.sub(r'[?]P<[a-z_]+>', '?:', _WHEN)})"
_IN_OTHER_WORDS = tuple(
    (re.compile(rf"{_PLEASE}{said}[\s.!?]*$", re.I), plain)
    for said, plain in (
        (r"(?:do not|don'?t|don\u2019t|never) let me forget (?P<to>to|about|that)?\s*"
         r"(?P<what>.+?)", ""),
        (r"i (?:need|want|would like|'?d like) to be reminded (?P<to>to|about|of|that) "
         r"(?P<what>.+?)", ""),
        (rf"(?:ping|alert|notify) me\s+(?P<what>{_SAYS}\s+(?:to|about|of|that)\s+.+?)", "{what}"),
        (rf"(?:(?:set|create|add|make|put)\s+)?(?:me\s+)?(?:a\s+)?reminder\s+(?:for\s+)?{_SAYS}"
         r"\s*(?:[:,-]|\bto\b|\bfor\b|\babout\b)\s*(?P<what>.+?)", "{when} to {what}"),
        (r"(?:(?:set|create|add|make|put)\s+)?(?:me\s+)?(?:a\s+)?reminder\s+(?P<to>to|about|of)\s+"
         r"(?P<what>.+?)", ""),
        (r"(?:(?:set|create|add|make|put)\s+)?(?:me\s+)?(?:a\s+)?reminder\s*:\s*(?P<what>.+?)", ""),
        (rf"wake me(?: up)?\s+{_SAYS}", "{when} to wake up"),
        (rf"(?:(?:set|put|make)\s+)?(?:me\s+)?(?:an?\s+|the\s+|my\s+)?alarm\s+(?:for\s+)?{_SAYS}"
         r"(?:\s+(?:to|for)\s+(?P<what>.+?))?", "{when} to alarm: {what}"),
        (r"(?P<what>(?!(?:i|we|you|he|she|it|they|there|the|my|our|what|when|how|can|could)\b).+?)"
         r"\s*,?\s+(?:and )?(?:please )?remind me(?: please)?", "to {what}"),
    )
)  # fmt: skip
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")  # fmt: skip
_MONTH = "|".join(f"{name[:3]}(?:{name[3:]})?" if len(name) > 3 else name for name in _MONTHS)
_DATE = re.compile(
    rf"\bon (?:the )?(?:(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<month>{_MONTH})|"
    rf"(?P<month2>{_MONTH}) (?:the )?(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?)\b(?! \d{{4}}| ?-)",
    re.I,
)
_THE_DAY = re.compile(
    r"\bon the (?P<day>\d{1,2})(?:st|nd|rd|th)\b(?! (?:of|day|floor|page)\b)", re.I
)
_MONTHLY = re.compile(
    r"\b(?:on )?the (?P<day>\d{1,2})(?:st|nd|rd|th)? (?:of )?(?:every|each) month\b|"
    r"\b(?:(?:every|each) month|monthly) on the (?P<day2>\d{1,2})(?:st|nd|rd|th)?\b",
    re.I,
)
#: A time that is no day yet.
_LOOSE = (
    r"(?:(?:some ?time )?(?:next|this) (?:week|month|year)|(?:on |at |in )?(?:the |this |next )"
    r"?weekend|(?:some ?time )?(?:later|soon)(?: today| on)?|some ?time|some day)"
)
#: The calendar repeats by the day, the week, the month and the year.
_SEVERAL_A_DAY = (
    r"(?:every (?:\w+ )?(?:hours?|minutes?|mins?|hrs?|half an hour)|hourly|"
    r"(?:once an?|each|\w+ times an?) hour|(?:twice|\w+ times) (?:a|per) day)"
)
#: More than one day, or a time that hangs on something else: the model reads those.
_NOT_SIMPLE = re.compile(
    r"\b(?:every|each|daily|weekly|monthly|yearly|before|after|until|till|when|while|once|if|"
    r"between|from|next|and then|o'clock|today|tonight|tomorrow|morning|evening|afternoon|noon|"
    rf"midnight|{'|'.join(_DAYS)})\b|\d",
    re.I,
)
_PARTS = {"morning": 9, "afternoon": 15, "evening": 19, "night": 21}
#: When somebody is reminded of something that has a day and no time.
_MORNING = time(9, 0)


def wanted(text: str) -> bool:
    """Whether the person asks to be reminded."""

    return bool(_REMIND.search(text))


def _minutes(some: str, half: str | None, unit: str) -> float:
    if unit.casefold().startswith("sec"):
        unit, some = "minutes", str(float(_WORDS.get(some.casefold(), some)) / 60)
    size = next(size for words, size in _UNITS if re.fullmatch(words, unit, re.I))
    word = " ".join(some.casefold().split())
    return (_WORDS[word] if word in _WORDS else float(word.replace(",", "."))) * size + (
        size / 2 if half else 0
    )


def with_clock_times(text: str, now: datetime) -> str:
    """"in 20 minutes" as "today at 14:20", and "in 3 days" as its date."""

    def said(found: re.Match[str]) -> str:
        some, unit = found["some"] or found["some2"], found["unit"] or found["unit2"]
        half = found["half"] or found["half2"] or found["and_half"]
        minutes = _minutes(some, half, unit)
        if minutes >= 1440 and minutes % 1440 == 0:
            return f"on {(now + timedelta(minutes=minutes)).date().isoformat()}"
        then = _after(now, minutes + 0.5)  # to the nearest minute
        days = (then.date() - now.date()).days
        day = "today" if days == 0 else "tomorrow" if days == 1 else f"on {then:%Y-%m-%d}"
        return f"{day} at {then:%H:%M}"

    return _FROM_NOW.sub(said, text)


def _after(now: datetime, minutes: float) -> datetime:
    """So long from now as a clock on the wall would not say it in the night it is changed."""

    return (now.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(now.tzinfo)


def started_again(title: str, now: datetime) -> str | None:
    """When a timer of this name is over that starts now, or ``None`` if it is no timer."""

    if not is_timer(title):
        return None
    sizes = {"hour": 60, "minute": 1, "second": 1 / 60}
    said = re.findall(r"(\d+) (hour|minute|second)s?\b", title.rpartition(", ")[2])
    return _after(now, sum(int(n) * sizes[unit] for n, unit in said)).replace(
        microsecond=0
    ).isoformat()


def timer(text: str, now: datetime) -> dict[str, Any] | None:
    """The event for "set a timer for 10 minutes", which needs no model."""

    if len(text) > _A_SENTENCE:
        return None
    found = next(filter(None, (pattern.match(text) for pattern in _TIMER)), None)
    if found is None or _NOT_SIMPLE.search(found["what"] or ""):
        return None
    minutes = _minutes(found["some"], found["half"] or found["and_half"], found["unit"])
    if found["more"]:
        size = _minutes("1", None, found["unit"])
        if size < 1 or size == 1 and not found["unit2"]:
            return None
        minutes += _minutes(found["more"], None, found["unit2"] or "minutes")
    if not 5 / 60 <= minutes <= 1440:
        return None
    hours, rest = divmod(round(minutes * 60), 3600)
    long = " ".join(
        f"{number} {name}{'' if number == 1 else 's'}"
        for number, name in ((hours, "hour"), (rest // 60, "minute"), (rest % 60, "second"))
        if number
    )
    start = _after(now, minutes).replace(microsecond=0)
    what = found["what"] or found.groupdict().get("name")
    what = f" for {what.strip()}" if what else ""
    return {
        "title": f"Timer{what}, {long}", "start_at": start.isoformat(), "all_day": False,
        "reminder_minutes_before": [0],
    }  # fmt: skip


def simple(text: str, now: datetime) -> dict[str, Any] | None:
    """The event for "remind me tomorrow at 9 to call the bank": one thing, one day, one time.

    ``None`` for anything that could be meant another way.
    """

    if len(text) > _A_SENTENCE:
        return None
    said = " ".join(with_clock_times(text, now).split())
    said = _plainly(_day_first(_with_dates(said, now), now), now)
    for pattern in _SIMPLE:
        found = pattern.match(said)
        if found is None or not (found["day"] or found["clock"]):
            continue
        what = re.sub(r" (?:by|is|are|on|at)$", "", (found["what"] or "reminder").strip(" ,"))
        if re.search(r" (?:for|of|from|with|to|in|the)$", what, re.I):
            return None  # "a gift for tomorrow" is for that day, not on it
        if re.search(rf"\b{_LOOSE}$", what, re.I):
            return None  # "call Anna later today": the time is still to be said
        if len(what) > 120 or _NOT_SIMPLE.search(what):
            continue
        start = _start(found, now)
        if start is None:
            return None
        draft = {"title": what[:1].upper() + what[1:], "start_at": start.isoformat()}
        named = (found["day"] or "").casefold()
        whole = not (found["clock"] or found["part"] or _part_of(named))
        if rule := _repeats(named, start):
            draft["recurrence"] = rule
        return reminded({**draft, "all_day": whole}, text, now)
    return None


def _day_first(said: str, now: datetime) -> str:
    """"At 7 in the evening tomorrow" as "tomorrow at 7 pm", "in the morning" as its day."""

    def parted(found: re.Match[str]) -> str:
        part = found["part"].casefold()
        if found["day"]:
            return found[0]
        later = found["this"].casefold() != "this" and _PARTS[part] <= now.hour
        return f"{'tomorrow' if later else 'today'} {part}"

    said = re.sub(r"(?<=\d) o'?\u2019?clock\b", "", said, flags=re.I)
    said = _HALF.sub(
        lambda found: f"{found['hour']} {'am' if found['part'].casefold() == 'morning' else 'pm'}"
        if 1 <= int(re.match(r"\d+", found["hour"])[0]) <= 11 else found[0], said,
    )  # fmt: skip
    said = _PART.sub(parted, said)
    return _TURNED.sub(lambda found: f"{found['day']} at {found['clock']}", said)


def _plainly(said: str, now: datetime) -> str:
    """"Wake me up at 7" and "set a reminder for 5pm: ..." as "remind me ..."."""

    for pattern, plain in _IN_OTHER_WORDS:
        if (found := pattern.match(said)) is None:
            continue
        named = {"when": "", "what": None, "to": None, **found.groupdict()}
        if plain:
            when = named["when"] or ""
            if _MUST_RING.search(said):
                when = _in_the_morning(when, now)
            if named["what"] is None:
                plain = plain.replace(": {what}", "")
            return " ".join(f"remind me {plain}".format(when=when, what=named["what"]).split())
        return f"remind me {named['to'] or 'about'} {named['what']}"
    return said


def _in_the_morning(when: str, now: datetime) -> str:
    """"Wake me at 5": in the morning, unless it is said in the afternoon and means a nap."""

    if (found := re.search(r"(?<![\d:.])([1-6])(?:[:.]\d\d)?$", when)) is None:
        return when
    nap = when[: found.start()].strip() in {"", "at", "by", "for"} and 6 <= now.hour < (
        int(found[1]) + 12
    )
    return when if nap else f"{when} am"


def _with_dates(said: str, now: datetime) -> str:
    """"On 14 January" as the next one there is."""

    def dated(found: re.Match[str]) -> str:
        month = (found["month"] or found["month2"]).casefold()[:3]
        number = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(month))
        for year in range(now.year, now.year + 5):
            try:
                day = date(year, number, int(found["day"] or found["day2"]))
            except ValueError:
                continue
            if day >= now.date():
                return f"on {day.isoformat()}"
        return found[0]

    def monthly(found: re.Match[str]) -> str:
        number = int(found["day"] or found["day2"])
        if not 1 <= number <= 28:  # not every month has one
            return found[0]
        month = now.date().replace(day=1)
        if number <= now.day:
            month = (month + timedelta(days=32)).replace(day=1)
        return f"monthly on {month.replace(day=number).isoformat()}"

    def next_one(found: re.Match[str]) -> str:
        number, month = int(found["day"]), now.date().replace(day=1)
        for _ in range(3):
            try:
                day = month.replace(day=number)
            except ValueError:
                day = None
            if day and day >= now.date():
                return f"on {day.isoformat()}"
            month = (month + timedelta(days=32)).replace(day=1)
        return found[0]

    return _THE_DAY.sub(next_one, _DATE.sub(dated, _MONTHLY.sub(monthly, said)))


def _part_of(named: str) -> str:
    """The part of the day in "tonight" and "every morning"."""

    last = named.split(" ")[-1]
    return "night" if named == "tonight" else last if last in _PARTS else ""


def _repeats(named: str, start: datetime) -> dict[str, Any] | None:
    if named == "every weekday":
        return {"freq": "weekly", "by_weekday": [0, 1, 2, 3, 4]}
    if named.startswith("every ") and named[6:] in _DAYS:
        return {"freq": "weekly", "by_weekday": [_DAYS.index(named[6:])]}
    if named.startswith("monthly "):
        return {"freq": "monthly"}
    return {"freq": "daily"} if named == "daily" or named.startswith("every ") else None


def _start(found: re.Match[str], now: datetime) -> datetime | None:
    start = _first(found, now)
    again = (found["day"] or "").casefold()
    if again == "every weekday":
        while start is not None and start.weekday() > 4:
            start += timedelta(days=1)
    return start


def _first(found: re.Match[str], now: datetime) -> datetime | None:
    said = (found["day"] or "").casefold()
    repeats = said == "daily" or said.startswith("every ")
    named = re.sub(r"^(?:monthly on|on|this|coming|every) ", "", said)
    day = now.date()
    if named == "tomorrow":
        day += timedelta(days=1)
    elif named in _DAYS:
        day += timedelta(days=(_DAYS.index(named) - now.weekday()) % 7 or 7)
    elif named[:1].isdigit():
        day = datetime.fromisoformat(named).date()
    part = (found["part"] or _part_of(said)).casefold()
    if found["clock"] is None:
        hour = _PARTS.get(part, _MORNING.hour if repeats else 0)
        start = datetime.combine(day, time(hour), tzinfo=now.tzinfo)
        if start <= now and repeats and named not in _DAYS:
            start += timedelta(days=1)
        return start if start > now or not (part or repeats) else None
    at = _clock(found, part)
    if at is None:
        return None
    start = datetime.combine(day, at, tzinfo=now.tzinfo)
    if start <= now and (not named or repeats and named not in _DAYS):
        start += timedelta(days=1)
    return start if start > now else None


def _clock(found: re.Match[str], part: str) -> time | None:
    """The time of day. "At 9" is the morning and "at 5" the afternoon, unless it is said."""

    if found["hour"] is None:
        return time(12 if found["clock"].casefold() == "noon" else 0)
    hour, minute = int(found["hour"]), int(found["minute"] or 0)
    half = (found["half_day"] or "").casefold()[:1]
    if hour > 23 or minute > 59 or (half and not 1 <= hour <= 12):
        return None
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    elif not found["hour"].startswith("0") and (
        1 <= hour <= 6 or part in {"evening", "night", "afternoon"} and 1 <= hour < 12
    ) and part != "morning":
        hour += 12
    return time(hour, minute)


def reminded(draft: dict[str, Any], text: str, now: datetime) -> dict[str, Any]:
    """The draft with the reminder that was asked for; unchanged when none was."""

    if not wanted(text):
        return draft
    before = _BEFORE.search(text)
    minutes = round(_minutes(before["some"], before["half"], before["unit"])) if before else 0
    title = re.sub(
        r"^(?:remind(?:er)?(?: me)?)\b.{0,30}?\b(?:before|to|about|for|of)\s+(?:my |the )?", "",
        str(draft.get("title") or ""), flags=re.I,
    )  # fmt: skip
    if title and title != draft.get("title"):
        draft = {**draft, "title": title[:1].upper() + title[1:]}
    draft = {**draft, "reminder_minutes_before": [minutes]}
    if draft.get("all_day") and draft.get("start_at") and not before:
        # An event for the whole day begins at midnight, when nobody wants to hear of it.
        day = datetime.fromisoformat(str(draft["start_at"])).date()
        start = datetime.combine(day, _MORNING, tzinfo=now.tzinfo)
        if start <= now < start + timedelta(hours=14):
            start = (now + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        draft |= {"all_day": False, "start_at": start.isoformat(), "end_at": None}
    return draft


def without_a_time(text: str) -> str | None:
    """What somebody is to be reminded of who did not say when."""

    if len(text) > _A_SENTENCE:
        return None
    found = re.match(rf"{_PLEASE}remind me to\s+(?P<what>.+?)(?:\s+please)?[\s.!?]*$", text, re.I)
    what = found["what"] if found else ""
    return what if what and len(what) <= 120 and not _NOT_SIMPLE.search(what) else None


def missing(text: str, now: datetime) -> str | None:
    """What to ask somebody who wants to be reminded and left the time open."""

    if len(text) > _A_SENTENCE:
        return None
    said = _plainly(" ".join(text.split()), now)
    if re.match(rf"{_PLEASE}remind me(?: {_LOOSE})?(?: please)?[\s.!?]*$", said, re.I):
        return "Of what, and when? For example: remind me tomorrow at 9 to call the bank"
    if (what := without_a_time(said)) is not None and not re.search(
        rf"\b(?:{_LOOSE}|{_SEVERAL_A_DAY})$", what, re.I
    ):
        return f"When? Say it in one sentence, for example: remind me tomorrow at 9 to {what}"
    for when, asks in (
        (_LOOSE, "Which day, and at what time? For example: remind me on Monday at 9 {what}"),
        (_SEVERAL_A_DAY, "I can remind you every day, every week or every month, but not several "
         "times a day. Say it once for each time, for example: remind me every day at 11 "
         "{what}"),
    ):  # fmt: skip
        for order in (
            rf"{when},? (?P<what>(?:to|about|of) .+?)", rf"(?P<what>(?:to|about|of) .+?),? {when}"
        ):
            found = re.match(rf"{_PLEASE}remind me {order}(?: please)?[\s.!?]*$", said, re.I)
            if found and not _NOT_SIMPLE.search(found["what"]):
                return asks.format(what=found["what"])
    return None


_TELLS_TO = re.compile(
    r"\bremind me\b(?! (?:of )?(?:how|what|why|who|whose|where|which|when|that)\b)|"
    r"\berinner[en]? mich\b|\brecu[eé]rda(?:me|nos)\b|\brappel(?:le|lez)[- ]moi\b|"
    r"\bricordami\b|\b(?:me lembr[ae]|lembr[ae][- ]me)\b|\bherinner me\b|\bnapomni mi\b|"
    r"\bнапомни(?:те)? мне\b",
    re.I,
)


def told_to_remind(text: str) -> bool:
    """Whether this tells Neo to remind somebody, so that no list of events answers it."""

    return bool(_TELLS_TO.search(text)) and not text.rstrip().endswith("?")


def again(rule: dict[str, Any] | None) -> str:
    """"every day", "every Monday and Friday", "every 2 weeks"."""

    if not rule:
        return ""
    unit = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}.get(
        str(rule.get("freq")), ""
    )
    every, days = int(rule.get("interval") or 1), rule.get("by_weekday") or []
    if not unit:
        return ""
    if every > 1:
        return f"every {every} {unit}s"
    if days == [0, 1, 2, 3, 4]:
        return "every weekday"
    if days:
        return "every " + " and ".join(
            ", ".join(_DAYS[day].title() for day in part) for part in (days[:-1], days[-1:]) if part
        )
    return f"every {unit}"


def described(draft: dict[str, Any] | None) -> str:
    """" and remind you then", for the sentence that proposes the event."""

    before = (draft or {}).get("reminder_minutes_before")
    if not before:
        return ""
    return f" and remind you {ahead(min(before))}, if Neo is open"


#: Somebody who sleeps through it is late for work.
_MUST_RING = re.compile(r"\bwake me\b|\balarm\b", re.I)


_KIND = r"(?P<kind>reminders?|timers?|alarms?)"
_MINE = r"(?:(?: all| any| the| of| my| active| running| current| upcoming| open)*)"
_LOOKS = tuple(
    re.compile(rf"{_PLEASE}{asked}[\s.!?]*$", re.I)
    for asked in (
        r"(?:what|which|show(?: me)?|list|tell me|see|do i have|have i (?:got|set)|are there|"
        rf"what are|is there)\b(?: an?)?{_MINE} {_KIND}"
        r"(?: (?:do i have|have i|i have|i've|got|set|are|is|there|running|active|on|up|coming))*",
        r"how (?:much|long|many)\b[\w\s']{0,30}?\b(?:on|for|until|till|of|does|will|is)"
        rf"{_MINE} {_KIND}"
        r"(?: (?:rings?|goes off|go off|left|still|is up|ends?|have|has|run|running|take))*",
        rf"when (?:does|do|will|is|are){_MINE} {_KIND} "
        r"(?:rings?|go off|end|up|done|due|over|finish(?:ed)?)",
        r"(?:all )?(?:my )?(?P<kind>reminders|timers|alarms)",
    )
)
_STOPS = re.compile(
    rf"{_PLEASE}(?:stop|cancel|delete|remove|end|clear|kill|(?:turn|switch) off){_MINE} {_KIND}"
    r"(?: (?:to|for|about|of) (?P<what>[^\n]{2,80}?))?(?: please)?[\s.!?]*$",
    re.I,
)


def plain(text: str, now: datetime) -> bool:
    """Whether Neo understands a message about reminders by itself, without any model."""

    return bool(
        timer(text, now) or simple(text, now) or missing(text, now) or about_set_ones(text)
    )


def about_set_ones(text: str) -> tuple[str, str, str] | None:
    """What is asked about reminders that exist: ("look" or "stop", their kind, the words
    that tell which one)."""

    if len(text) > _A_SENTENCE:
        return None
    for what, pattern in (*(("look", pattern) for pattern in _LOOKS), ("stop", _STOPS)):
        if found := pattern.match(text):
            which = (found["what"] or "") if what == "stop" else ""
            return what, found["kind"].casefold().rstrip("s"), which.strip()
    return None


def is_a(kind: str, title: str) -> bool:
    """Whether an event with a reminder is a "timer", an "alarm" or any "reminder"."""

    return kind == "reminder" or insists(title) and is_timer(title) == (kind == "timer")


def left(until: timedelta) -> str:
    """"12 minutes", "1 hour 5 minutes", "40 seconds"."""

    seconds = max(1, round(until.total_seconds()))
    if seconds < 90:
        return f"{seconds} second{'' if seconds == 1 else 's'}"
    hours, minutes = divmod(round(seconds / 60), 60)
    return " ".join(
        f"{number} {name}{'' if number == 1 else 's'}"
        for number, name in ((hours, "hour"), (minutes, "minute")) if number
    )  # fmt: skip


def insists(title: str) -> bool:
    """Whether an event is a timer or an alarm made above, which rings until it is put away."""

    return bool(re.match(r"Timer(?:,| for )|Alarm(?:$|: )|Wake up$", title))


def is_timer(title: str) -> bool:
    return bool(re.match(r"Timer(?:,| for )[^\n]*\d+ (?:hour|minute|second)s?$", title))


def relied_on(text: str) -> str:
    """What somebody has to know who wants to be woken."""

    if not _MUST_RING.search(text):
        return ""
    return (
        "I can ring only while Neo is open in your browser and this computer is awake. "
        "Set the alarm on your phone as well."
    )


def ahead(minutes: int) -> str:
    """"then", "30 minutes before", "a day before"."""

    for size, name in ((10080, "week"), (1440, "day"), (60, "hour"), (1, "minute")):
        if minutes and minutes % size == 0:
            number = minutes // size
            return f"{number} {name}{'' if number == 1 else 's'} before"
    return "then"
