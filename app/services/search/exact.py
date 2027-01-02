"""Questions with one exact answer that a small model gets wrong: arithmetic and dates.

Only a question that is nothing else is answered here. "What is 9/11?" and "how long until my
flight?" are left to the chat model.
"""

from __future__ import annotations

import re
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction

from app.services.search import units

_ASK = r"^(?:(?:hi|hey|hello|neo|please|ok|so|quick|can you|could you|tell me)[\s,]+)*"
_LEAD = re.compile(
    _ASK + r"(?P<lead>calculate|compute|work out|solve|what(?:'s| is| are| does)|"
    r"how much(?: is|'s)?)?\s*",
    re.I,
)
_WORDS = (
    (r"(?:multiplied by|times|[x×·])(?=[\s\d(])", "*"), (r"divided by|÷", "/"), (r"\bplus\b", "+"),
    (r"\bminus\b|[−–]", "-"), (r"(?:raised )?to the power of|\*\*|\^", "^"),
    (r"\bsquared\b|²", "^2"), (r"\bcubed\b|³", "^3"), (r"(?:the )?square root of|√", "r"),
    (r"(?:%|\bpercent|\bper cent) of\b", "p"),
)  # fmt: skip
_NUMBER = re.compile(
    r"\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?(?![\d,])|\d+(?:\.\d+)?(?![\d,.]*,\d)|\.\d+"
)
#: So long that a calculation could keep the computer busy or fill the screen.
_MOST_DIGITS = 40


def _bare(question: str) -> str:
    """Without what ends a sentence. The point of ".5 g" stands in front and is part of it."""

    said = " ".join(question.split()).rstrip(" ?!.=").lstrip(" ?!=")
    return re.sub(r"^\.(?!\d)[ ?!.=]*", "", said)


def answer(question: str, now: datetime) -> str | None:
    """The answer, or ``None`` if this is another kind of question."""

    asked = _bare(question)
    if not 0 < len(asked) <= 160:
        return None
    whole = _in_digits(asked)
    said = _sum(whole) or _money_sum(whole) or _share(whole) or _several(whole) or _interest(whole)
    if said is not None:
        return _by_lakhs(said) if _LAKHS.search(asked) else said
    return units.answer(asked) or _date(asked, now.date()) or _clock(asked, now)


_TIMES = {
    "k": 1_000, "thousand": 1_000, "lakh": 100_000, "lac": 100_000, "crore": 10_000_000,
    "million": 1_000_000, "billion": 1_000_000_000,
}  # fmt: skip
_COUNTED_IN = re.compile(
    r"(?<![\w.,])(?P<n>\d[\d,]*(?:\.\d+)?)\s?(?P<by>k|thousand|lakh|lac|crore|million|billion)s?\b"
    r"(?!\s+(?:in|to|into)\b)", re.I,
)
#: Somebody who writes 5 lakh or 1,20,000 reads 5,00,000 more easily than 500,000.
_LAKHS = re.compile(r"\b(?:lakhs?|lacs?|crores?)\b|\d,\d\d,\d{3}(?!\d)", re.I)


def _in_digits(asked: str) -> str:
    """"5 lakh" as 500000, and "50k" as 50000. What is to be turned into lakhs stays."""

    def digits(found: re.Match[str]) -> str:
        number = _number(found["n"])
        if number is None or (whole := number * _TIMES[found["by"].casefold()]).denominator != 1:
            return found[0]
        return str(whole.numerator)

    return asked if units.answer(asked) is not None else _COUNTED_IN.sub(digits, asked)


def _by_lakhs(said: str) -> str:
    def grouped(found: re.Match[str]) -> str:
        digits = found[0].replace(",", "")
        head, tail = digits[:-3], digits[-3:]
        return f"{re.sub(r'(?<=\d)(?=(?:\d\d)+$)', ',', head)},{tail}"

    return re.sub(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?!\d)", grouped, said)


#: "And 20%?", "what about 30?", "and in inches?", "divide that by 3".
_GOES_ON = re.compile(
    r"^(?:(?:and|now|then|so|ok|what about|how about|what is|what's)\b[\s,]*)+", re.I
)
_WITH_THAT = re.compile(
    r"^(?P<verb>times|plus|minus|x|\*|\+|-|/|divided by|multiplied by|"
    r"(?:divide|multiply)(?: (?:that|it|this|the result))? by|"
    r"(?:add|subtract|take away)) ?(?P<n>[\d.,]*\d)(?: (?:to|from) (?:that|it|this))?$", re.I,
)
_SIGN_OF = {
    "t": "*", "x": "*", "*": "*", "m": "*", "p": "+", "+": "+", "a": "+", "-": "-", "s": "-",
    "/": "/", "d": "/",
}  # fmt: skip


def goes_on(question: str, said_before: str, now: datetime) -> str | None:
    """The whole question that a short one stands for after ``said_before``, an answer worked out
    here: "15% of 2,400 = 360", then "and 20%?". ``None`` where that has no answer."""

    asked = _bare(question)
    left, equals, right = said_before.strip().split("\n")[0].partition(" = ")
    if not equals or not 0 < len(asked) <= 60:
        return None
    left = left.replace("\u2212", "-")
    right = re.sub(r"^about ", "", right.split(", or ")[0]).replace("\u2212", "-")
    lead = _GOES_ON.match(asked)
    rest = re.sub(r"^in (?=\d)", "", asked[lead.end() :] if lead else asked)
    number, unit = re.match(r"(-?[\d.,]*)\s*(.*)", right).groups()
    if (then := _WITH_THAT.match(rest)) is not None and not unit:
        verb = then["verb"].casefold()
        sign = "-" if verb in {"minus", "take away"} else _SIGN_OF[verb[0]]
        whole = f"{number} {sign} {then['n']}"
    elif lead is None:
        return None
    elif (into := re.fullmatch(r"(?:in|into|to) (.+)", rest, re.I)) is not None and unit:
        whole = f"{left} in {into[1]}"
    elif re.fullmatch(r"[\d.,]*\d ?(?:%|percent)", rest, re.I) and "% of " in left:
        whole = _with_another(r"(?<![\d.,])[\d.,]+%", re.sub(r" ?percent", "%", rest), left)
    elif (of := re.fullmatch(r"of ([\d.,]*\d)", rest, re.I)) and "% of " in left:
        whole = _with_another(r"(?<=% of )[\d.,]*\d", of[1], left)
    elif unit and re.fullmatch(r"-?[\d.,]*\d", rest):
        its = re.match(r"^-?[\d.,]+( ?[^\d]+)$", left)
        whole = f"{rest}{its[1]} in {unit}" if its is not None else ""
    elif unit and re.match(r"-?[\d.,]*\d", rest):
        whole = f"{rest} in {unit}"
    else:
        return None
    return whole if whole and answer(whole, now) is not None else None


def _with_another(what: str, new: str, whole: str) -> str:
    """``whole`` with the one ``what`` in it changed, or ``""`` where there are several."""

    return re.sub(what, lambda _: new, whole) if len(re.findall(what, whole)) == 1 else ""


_COUNT = r"k|thousand|lakhs?|lacs?|crores?|million|billion"
_MONEY_SIGN = r"[$€£₹¥]|(?:rs\.?|inr|usd|eur|gbp) ?"
#: "And for 15 years?", "what if it's 9%?", "and 4 people?": one thing of the sum before, changed.
_INSTEAD = re.compile(
    r"^(?P<lead>(?:(?:and|now|then|so|ok|or|but|what about|how about|what)\b[\s,]*)*"
    r"(?:if (?:it(?:['\u2019]s| is| was)|(?:the )?(?:rate|interest|loan|amount|term)(?: rate)? "
    r"(?:is|was)|there (?:are|were)|we (?:are|were)) ?)?"
    r"(?:(?:for|over|in|at|with|on|of|between|among|by) )?)"
    rf"(?P<new>(?P<sign>{_MONEY_SIGN})?(?P<n>\d[\d,]*(?:\.\d+)?)"
    rf"(?: ?(?P<by>{_COUNT})\b)?"
    r"(?: ?(?P<part>%|percent|per cent)| (?P<unit>years?|yrs?|months?|weeks?|days?)|"
    r" (?P<heads>people|persons|friends|of us|ways|parts))?)(?: instead)?$", re.I,
)
_A_NUMBER = r"(?<![\d.,])(?P<was>\d[\d,]*(?:\.\d+)?"
_ITS = {
    "part": re.compile(rf"{_A_NUMBER} ?(?:%|percent\b|per cent\b))", re.I),
    "unit": re.compile(rf"{_A_NUMBER} (?:years?|yrs?|months?|weeks?|days?)\b)", re.I),
    "heads": re.compile(
        r"\b(?:between|among|amongst|by|into|for) (?P<was>\d+(?: (?:people|persons|friends|of us|"
        r"ways|parts)\b)?)(?![\w.,%]| ?%| \w)", re.I,
    ),
    "": re.compile(
        rf"(?P<was>(?P<sign>{_MONEY_SIGN})?(?<![\d.,])(?P<n>\d[\d,]*(?:\.\d+)?)"
        rf"(?: ?(?P<by>{_COUNT})\b)?)(?![\d.,]*\d)(?! ?%)"
        r"(?! (?:percent|per cent|years?|yrs?|months?|weeks?|days?|people|persons|friends)\b)",
        re.I,
    ),
}  # fmt: skip


def asked_again(question: str, asked_before: str, now: datetime) -> str | None:
    """The question before with one thing in it changed: another rate, another time, another
    amount. ``None`` where it does not say which, or where that has no answer here."""

    found, before = _INSTEAD.match(_bare(question)), _bare(asked_before)
    if found is None or not found["lead"] or answer(before, now) is None:
        return None
    kind = next((kind for kind in ("part", "unit", "heads") if found[kind]), "")
    if not kind and re.search(r"\b(?:between|among) $", found["lead"], re.I):
        kind = "heads"
    there = list(_ITS[kind].finditer(before))
    if len(there) != 1:
        return None
    new = found["new"]
    if not kind:
        if not found["sign"]:
            new = f"{there[0]['sign'] or ''}{new}"
        if there[0]["by"] and not found["by"] and "," not in new and float(found["n"]) < 1000:
            new = f"{new} {there[0]['by']}"  # "And for 30?" after 50 lakh
    whole = before[: there[0].start("was")] + new + before[there[0].end("was") :]
    return whole if answer(whole, now) is not None else None


# -- arithmetic ---------------------------------------------------------------------------


def _sum(asked: str) -> str | None:
    lead = _LEAD.match(asked)
    said = re.sub(r"\s+(?:equals?|make)$", "", asked[lead.end() :], flags=re.I)
    order = (lead["lead"] or "").casefold()
    if order not in {"calculate", "compute", "work out", "solve"}:
        # 24/7, 9/11, 2027-01-15 and 555-1234 are no sums, unless somebody says so, and
        # neither are a 4x4 and 1920x1080.
        if re.fullmatch(r"[\d./-]+", said) or re.fullmatch(r"\d{3,}x\d{3,}", said, re.I):
            return None
        if not order and re.fullmatch(r"\d+x\d+", said, re.I):
            return None
    for words, sign in _WORDS:
        said = re.sub(words, f" {sign} ", said, flags=re.I)
    tokens = _tokens(said)
    if not tokens or not ("-" in tokens[1:] or any(token in tuple("+*/^rp") for token in tokens)):
        return None
    try:
        left, rest = _add(tokens)
        if rest:
            return None
        shown, exact = _readable(left)
    except ZeroDivisionError:
        return "That divides by zero, which has no answer."
    except (ValueError, IndexError, OverflowError, RecursionError):
        return None
    return f"{_written(tokens)} {'=' if exact else '≈'} {shown}"


_BEFORE = re.compile(r"(?:\b(?:rs\.?|inr|usd|eur|gbp)|[$€£₹¥])\s?(?=\d)", re.I)
_BEHIND = re.compile(r"(?<=\d)\s?(?:rupees?|dollars?|euros?|pounds?)\b", re.I)


def _money_sum(asked: str) -> str | None:
    """"₹499 x 3": a sum with one currency in it, which the result keeps."""

    signs = [found.strip() for found in _BEFORE.findall(asked) + _BEHIND.findall(asked)]
    if not signs or len({sign.casefold().rstrip("s.") for sign in signs}) > 1:
        return None
    if len(signs) > 1 and re.search(r"[*x×/÷^]|times|divided|multiplied", asked, re.I):
        return None  # rupees times rupees
    said = _sum(_BEHIND.sub("", _BEFORE.sub("", asked)))
    found = re.fullmatch(r"(?P<sum>.+) [=≈] (?P<minus>\u2212?)(?P<n>[\d,]+(?:\.\d+)?)", said or "")
    if found is None:
        return None
    exact = Fraction(found["n"].replace(",", ""))
    shown = f"{round(exact, 2):,.2f}".removesuffix(".00")
    even = " = " in said and round(exact, 2) == exact
    sign = signs[0]
    if re.search(r"[a-z]{4}", sign, re.I):
        money = f"{shown} {sign}"
    else:
        money = f"{sign}{'' if sign in '$€£₹¥' else ' '}{shown}"
    return f"{found['sum']} {'=' if even else '≈'} {found['minus']}{money}"


_SIGN = r"(?:(?P<sign>rs\.?|inr|usd|eur|gbp|[$€£₹¥])\s?)?"
_AMOUNT = (
    r"(?:an? |the |my |our )?(?:bill |total |price |amount )?(?:of )?"
    rf"{_SIGN}(?P<amount>[\d,.]*\d)"
)
_PART = r"(?P<part>\d+(?:\.\d+)?)\s?(?:%|percent|per cent)"
_TAX = r"(?:sales tax|service charge|tax|gst|vat)"
#: What to do with a part of an amount, and the words for it: 1 adds it, -1 takes it off.
_SHARES = tuple(
    (re.compile(rf"{asked}(?: (?:rupees?|dollars?|euros?|pounds?))?(?: bill)?", re.I), way, said)
    for asked, way, said in (
        (rf"(?:an? )?{_PART} tip (?:on|for|of) {_AMOUNT}", 1, "with the tip"),
        (rf"(?:the )?tip (?:on|for) {_AMOUNT} at {_PART}", 1, "with the tip"),
        (rf"{_PART} (?:off|discount on|discount off|less than) (?:of )?{_AMOUNT}", -1, "left"),
        (rf"{_AMOUNT} (?:with|at|after|minus|less) (?:an? )?{_PART} (?:off|discount)", -1, "left"),
        (rf"(?:decrease|reduce|lower) {_AMOUNT} by {_PART}", -1, "left"),
        (rf"(?:increase|raise) {_AMOUNT} by {_PART}", 1, "altogether"),
        (rf"{_AMOUNT} ?(?:minus|less|-) ?{_PART}", -1, "left"),
        (rf"{_AMOUNT} ?(?:plus|\+) ?{_PART}", 1, "altogether"),
        (rf"(?:add )?{_PART} {_TAX} (?:on|to) {_AMOUNT}", 1, "altogether"),
        (rf"{_AMOUNT} (?:plus|with|and|\+) {_PART} {_TAX}", 1, "altogether"),
    )
)
_WHICH_PART = re.compile(
    r"(?:(?P<a>[\d,.]*\d) is what (?:%|percent(?:age)?|per cent) of (?P<b>[\d,.]*\d)|"
    r"(?:what )?(?:%|percent(?:age)?|per cent) of (?P<d>[\d,.]*\d) is (?P<c>[\d,.]*\d))",
    re.I,
)
_SPLIT = re.compile(
    rf"(?:split|divide) {_AMOUNT} (?:between|among|amongst|by|into|for) (?P<heads>\d{{1,4}})"
    r"(?: (?:people|persons|friends|of us|ways|parts))?",
    re.I,
)


def _share(asked: str) -> str | None:
    """A tip, a discount, a tax, a percentage of two numbers, and a bill split in parts."""

    said = asked[_LEAD.match(asked).end() :]
    for pattern, way, words in _SHARES:
        if (found := pattern.fullmatch(said)) is None:
            continue
        amount, part = _number(found["amount"]), _number(found["part"])
        if amount is None or part is None:
            return None
        share, sign = amount * part / 100, found["sign"]
        return (
            f"{_plain(part)}% of {_plain(amount, sign)} is {_plain(share, sign)}. "
            f"That makes {_plain(amount + way * share, sign)} {words}."
        )
    if (found := _WHICH_PART.fullmatch(said)) is not None:
        small, whole = _number(found["a"] or found["c"]), _number(found["b"] or found["d"])
        if small is None or not whole:
            return None
        return f"{_plain(small)} is {_plain(small * 100 / whole)}% of {_plain(whole)}."
    if (found := _SPLIT.fullmatch(said)) is not None:
        amount, heads, sign = _number(found["amount"]), int(found["heads"]), found["sign"]
        if amount is None or heads < 2:
            return None
        return f"{_plain(amount, sign)} split in {heads} is {_plain(amount / heads, sign)} each."
    return None


_LIST = re.compile(
    r"(?:the )?(?P<what>average|mean|sum|total) of (?P<list>[\d.,\s&]+?(?:(?:,? and |,? ?& ?|, ?)"
    r"[\d.,]*\d))", re.I,
)
_PARTS_OF = {
    "half": Fraction(1, 2), "one half": Fraction(1, 2), "a third": Fraction(1, 3),
    "one third": Fraction(1, 3), "two thirds": Fraction(2, 3), "a quarter": Fraction(1, 4),
    "one quarter": Fraction(1, 4), "three quarters": Fraction(3, 4),
    "a fifth": Fraction(1, 5), "a tenth": Fraction(1, 10), "double": Fraction(2),
    "twice": Fraction(2), "triple": Fraction(3),
}  # fmt: skip
_PART_OF = re.compile(
    rf"(?:(?P<word>{'|'.join(_PARTS_OF)})|(?P<top>\d{{1,4}}) ?/ ?(?P<below>\d{{1,4}}) of)"
    rf"(?: of)? {_SIGN}(?P<amount>[\d,.]*\d)", re.I,
)


def _several(asked: str) -> str | None:
    """An average, a sum of a list, and a half or 3/4 of a number."""

    said = asked[_LEAD.match(asked).end() :]
    if (found := _LIST.fullmatch(said)) is not None:
        written = re.split(r"\s*(?:,\s+(?:and\s+)?|\s+and\s+|&)\s*", found["list"].strip())
        if len(written) == 1 and re.fullmatch(r"\d{1,2}(?:,\d{1,2})+", written[0]):
            written = written[0].split(",")
        numbers = [_number(one) for one in written]
        if len(numbers) < 2 or None in numbers:
            return None
        whole, what = sum(numbers), found["what"].casefold()
        if what in {"average", "mean"}:
            middle = _plain(whole / len(numbers))
            return f"The {what} of these {len(numbers)} numbers is {middle}."
        return f"{' + '.join(_plain(one) for one in numbers)} = {_plain(whole)}"
    if (found := _PART_OF.fullmatch(said)) is not None:
        amount, word = _number(found["amount"]), (found["word"] or "").casefold()
        if amount is None or (not word and not int(found["below"])):
            return None
        part = _PARTS_OF[word] if word else Fraction(int(found["top"]), int(found["below"]))
        named = word or f"{found['top']}/{found['below']}"
        of = " " if word in {"double", "twice", "triple"} else " of "
        sign = found["sign"]
        whose = f"{named}{of}{_plain(amount, sign)}"
        return f"{whose[0].upper()}{whose[1:]} is {_plain(amount * part, sign)}."
    return None


_A_YEAR = (
    r"(?: (?:interest|rate|interest rate|per annum|per year|a year|p\.?a\.?|yearly|annually))*"
)
_FOR_SO_LONG = r"(?:for|over|in) (?P<count>\d{1,3}(?:\.\d)?) (?P<unit>years?|yrs?|months?)"
_INTEREST = re.compile(
    rf"(?:the )?(?P<kind>simple|compound) interest (?:on|for|of) {_AMOUNT} (?:at|@) "
    rf"{_PART}{_A_YEAR} {_FOR_SO_LONG}", re.I,
)
_LOAN = re.compile(
    r"(?:the )?(?:my )?(?:emi|monthly (?:payment|instal?lment|emi)|loan payment) (?:on|for|of) "
    rf"(?:an? )?(?:home |car |personal )?(?:loan (?:of )?)?{_AMOUNT}(?: loan)? (?:at|@|with) "
    rf"{_PART}{_A_YEAR} {_FOR_SO_LONG}", re.I,
)


def _interest(asked: str) -> str | None:
    """Simple and compound interest, and what a loan costs a month."""

    said = asked[_LEAD.match(asked).end() :]
    found = _INTEREST.fullmatch(said) or _LOAN.fullmatch(said)
    if found is None:
        return None
    amount, rate, sign = _number(found["amount"]), _number(found["part"]), found["sign"]
    years = Fraction(found["count"]) / (12 if found["unit"][0] in "mM" else 1)
    if not amount or rate is None or not 0 < years <= 60:
        return None
    if found.re is _INTEREST:
        if found["kind"].casefold() == "simple":
            interest, how = amount * rate / 100 * years, ""
        elif years.denominator == 1:
            interest = amount * ((1 + rate / 100) ** years.numerator - 1)
            how = ", with the interest added once a year"
        else:
            return None
        interest = round(interest, 2)
        return (
            f"The interest is {_plain(interest, sign)}{how}. "
            f"That makes {_plain(amount + interest, sign)} altogether."
        )
    months = years * 12
    if months.denominator != 1:
        return None
    each, growth = rate / 1200, (1 + rate / 1200) ** months.numerator
    monthly = round(amount * each * growth / (growth - 1) if each else amount / months, 2)
    # The last instalment makes up for the cents that the others were rounded by.
    whole = max(Fraction(round(monthly * months)), amount) if each else amount
    each_month = _plain(monthly, sign or "$").removeprefix("" if sign else "$")
    if not each:
        return (
            f"{each_month} a month for {months} months. That is {_plain(whole, sign)} altogether, "
            "without any interest. A bank's fees are not in it."
        )
    return (
        f"{each_month} a month for {months} months. That is {_plain(whole, sign)} "
        f"altogether, of which {_plain(whole - amount, sign)} is interest. A bank's fees are not "
        "in it."
    )


def _number(written: str) -> Fraction | None:
    """The number, or ``None`` where a comma or point could mean two things."""

    found = _NUMBER.fullmatch(written)
    return Fraction(written.replace(",", "")) if found else None


def _plain(value: Fraction, sign: str | None = None) -> str:
    """To the cent, where it does not come out even, with the currency as it was written."""

    if not sign:
        shown, even = _readable(Fraction(round(value, 2) if value >= 1 else value))
        even = even and (value < 1 or value == round(value, 2))
        return shown if even else f"about {shown}"
    cents = round(value, 2)
    money = sign if sign in "$€£₹¥" else f"{sign} "
    shown = f"{money}{float(cents):,.2f}".removesuffix(".00")
    return shown if value == cents else f"about {shown}"


def _tokens(said: str) -> list[Fraction | str] | None:
    tokens: list[Fraction | str] = []
    at = 0
    while at < len(said):
        if said[at].isspace():
            at += 1
            continue
        number = _NUMBER.match(said, at)
        if number is not None:
            if tokens and isinstance(tokens[-1], Fraction):
                return None
            tokens.append(Fraction(number.group().replace(",", "")))
            at = number.end()
        elif said[at] in "+-*/^rp()":
            tokens.append(said[at])
            at += 1
        else:
            return None
    return tokens


_Tokens = list[Fraction | str]


def _add(tokens: _Tokens) -> tuple[Fraction, _Tokens]:
    value, rest = _times(tokens)
    while rest and rest[0] in ("+", "-"):
        sign = rest[0]
        other, rest = _times(rest[1:])
        value = value + other if sign == "+" else value - other
    return value, rest


def _times(tokens: _Tokens) -> tuple[Fraction, _Tokens]:
    value, rest = _signed(tokens)
    while rest and rest[0] in ("*", "/", "p"):
        sign = rest[0]
        other, rest = _signed(rest[1:])
        value = value / other if sign == "/" else value * other / (100 if sign == "p" else 1)
    return value, rest


def _signed(tokens: _Tokens) -> tuple[Fraction, _Tokens]:
    if tokens[0] == "-":
        value, rest = _signed(tokens[1:])
        return -value, rest
    return _power(tokens)


def _power(tokens: _Tokens) -> tuple[Fraction, _Tokens]:
    value, rest = _one(tokens)
    if rest and rest[0] == "^":
        by, rest = _signed(rest[1:])
        size = max(len(str(value.numerator)), len(str(value.denominator)))
        if by.denominator != 1 or abs(by) * size > 400:
            raise ValueError
        value = value ** int(by)
    return value, rest


def _one(tokens: _Tokens) -> tuple[Fraction, _Tokens]:
    first = tokens[0]
    if isinstance(first, Fraction):
        return first, tokens[1:]
    if first == "(":
        value, rest = _add(tokens[1:])
        if not rest or rest[0] != ")":
            raise ValueError
        return value, rest[1:]
    if first == "r":
        value, rest = _one(tokens[1:])
        if value < 0:
            raise ValueError
        return _root(value), rest
    raise ValueError


def _root(value: Fraction) -> Fraction:
    from decimal import Decimal, localcontext
    from math import isqrt

    top, below = isqrt(value.numerator), isqrt(value.denominator)
    if top * top == value.numerator and below * below == value.denominator:
        return Fraction(top, below)
    with localcontext() as context:
        context.prec = 30
        return Fraction((Decimal(value.numerator) / Decimal(value.denominator)).sqrt())


def _readable(value: Fraction) -> tuple[str, bool]:
    """The number, and whether nothing was left out."""

    sign, size = "−" if value < 0 else "", abs(value)
    if size >= 10**_MOST_DIGITS:
        digits = str(size.numerator // size.denominator)
        return f"{sign}{digits[0]}.{digits[1:7]} × 10^{len(digits) - 1}", False
    places = 6
    while 0 < size * 10**places < 1000 and places < 24:
        places += 1  # a small number keeps three digits that say something
    cut = round(size * 10**places)
    whole, part = divmod(cut, 10**places)
    after = f"{part:0{places}d}".rstrip("0")
    return f"{sign}{whole:,}{f'.{after}' if after else ''}", Fraction(cut, 10**places) == size


_SIGNS = {"*": "×", "/": "÷", "-": "−", "r": "√", "p": "% of"}


def _written(tokens: _Tokens) -> str:
    text = ""
    for index, token in enumerate(tokens):
        if isinstance(token, Fraction):
            text += _readable(token)[0]
        elif token in "(r":
            text += _SIGNS.get(token, token)
        elif token in ")^":
            text += token
        elif token == "p":
            text += "% of "
        elif token == "-" and (index == 0 or tokens[index - 1] in tuple("+-*/^rp(")):
            text += "−"
        else:
            text += f" {_SIGNS.get(token, token)} "
    return text


# -- dates --------------------------------------------------------------------------------

_MONTHS = (
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
)  # fmt: skip
_MONTH = "(?P<month{n}>" + "|".join(f"{name[:3]}(?:{name[3:]})?" for name in _MONTHS) + "|sept)"
#: Days that are on the same date every year.
_FIXED = {
    "christmas": (12, 25), "christmas day": (12, 25), "christmas eve": (12, 24),
    "new year": (1, 1), "new years": (1, 1), "new year's": (1, 1), "new years day": (1, 1),
    "new year's day": (1, 1), "new years eve": (12, 31), "new year's eve": (12, 31),
    "halloween": (10, 31), "valentine's day": (2, 14), "valentines day": (2, 14),
}  # fmt: skip


def _day(n: int) -> str:
    month, year = _MONTH.replace("{n}", str(n)), rf"(?:,?\s+(?P<year{n}>\d{{4}}))?"
    after = month.replace(f"<month{n}>", f"<month{n}b>")
    fixed = "|".join(sorted(_FIXED, key=len, reverse=True))
    return (
        rf"(?:(?:the\s+)?(?P<day{n}>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{month}{year}"
        rf"|{after}\s+(?:the\s+)?(?P<day{n}b>\d{{1,2}})(?:st|nd|rd|th)?"
        rf"(?:,?\s+(?P<year{n}b>\d{{4}}))?|(?P<iso{n}>\d{{4}}-\d\d-\d\d)"
        rf"|(?P<fixed{n}>{fixed})(?:\s+(?P<year{n}c>\d{{4}}))?)"
    )


_COUNT = (
    r"(?:how many\s+|number of\s+)?(?P<unit>days|weeks)\s+"
    r"(?:is it\s+|are there\s+|are\s+)?(?:left\s+)?"
)
_UNTIL = re.compile(
    _ASK + rf"(?:{_COUNT}|how long\s+(?:is it\s+)?)(?:until|till|to|before)\s+" + _day(1) + "$",
    re.I,
)
_SINCE = re.compile(
    _ASK + _COUNT + r"(?:have passed\s+|has it been\s+)?since\s+" + _day(1) + "$", re.I
)
_APART = re.compile(
    _ASK + _COUNT + r"(?:between|from)\s+" + _day(1) + r"\s+(?:and|to|until)\s+" + _day(2) + "$",
    re.I,
)
_WEEKDAY = re.compile(
    _ASK + r"(?:what|which)\s+(?:week)?day(?:\s+of\s+the\s+week)?\s+"
    r"(?:is|was|will|does|did)\s+(?:it\s+(?:be\s+)?)?(?:on\s+)?"
    + _day(1) + r"(?:\s+(?:be|fall|on|in))*$",
    re.I,
)
_AHEAD = re.compile(
    _ASK + r"what(?:'s| is| was| will)?\s+(?:the\s+)?(?:date|day)\s+"
    r"(?:(?:is|was|will)\s+(?:it\s+)?(?:be\s+)?|be\s+)?(?:in\s+)?"
    r"(?P<number>\d{1,4}|an?|one|two|three|four|five|six)\s+"
    r"(?P<unit>days?|weeks?|months?|years?)"
    r"(?:(?P<way>\s+from\s+(?:now|today)|\s+ago)|\s+(?P<side>from|after|before)\s+"
    + _day(1) + ")?$",
    re.I,
)
_COUNTED = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_BORN = re.compile(
    _ASK + r"(?:how old|what(?:'s| is) (?:my|his|her|their|the) age)\b(?:\s+(?:am i|is (?:he|she|"
    r"someone|somebody|a person|anyone)|are (?:they|you|people)|would (?:i|he|she|they) be))?"
    r"(?:\s+(?:now|today))?(?:\s+(?:if|when|who))?(?:\s+(?:i|he|she|they|you))?"
    r"(?:\s+(?:was|were|is|are|am))?\s+born\s+(?:in\s+(?P<year>(?:19|20)\d\d)|(?:on\s+)?"
    + _day(1) + ")$",
    re.I,
)


def _date(asked: str, today: date) -> str | None:
    try:
        if found := _UNTIL.match(asked):
            day = _found(found, 1, today, ahead=True)
            if day < today:
                return None
            return _distance(today, day, found["unit"], f"until {_said(day)}")
        if found := _SINCE.match(asked):
            day = _found(found, 1, today, ahead=False)
            if day > today:
                return None
            return _distance(day, today, found["unit"], f"since {_said(day)}")
        if found := _APART.match(asked):
            first = _found(found, 1, today, ahead=True)
            last = _found(found, 2, first, ahead=True)
            first, last = min(first, last), max(first, last)
            words = f"from {_said(first)} to {_said(last)}"
            return _distance(first, last, found["unit"], words)
        if found := _WEEKDAY.match(asked):
            day = _found(found, 1, today, ahead=True)
            return f"{_said(day, weekday=False)} {'was' if day < today else 'is'} a {day:%A}."
        if (found := _AHEAD.match(asked)) and (
            found["way"] or found["side"] or re.search(r"\bin\s", asked, re.I)
        ):
            count = _COUNTED.get(found["number"].casefold()) or int(found["number"])
            side = (found["side"] or "").casefold()
            back = side == "before" or (found["way"] or "").strip().casefold() == "ago"
            first = _found(found, 1, today, ahead=True) if side else today
            return f"{_said(_moved(first, -count if back else count, found['unit'][0]))}."
        if found := _BORN.match(asked):
            return _age(found, today)
    except (ValueError, OverflowError):
        return None  # 31 February
    return None


def _moved(day: date, count: int, unit: str) -> date:
    """So many days, weeks, months or years on. 31 January and a month is the end of February."""

    if (unit := unit.casefold()) in "dw":
        return day + timedelta(days=count * (7 if unit == "w" else 1))
    months = day.year * 12 + day.month - 1 + count * (12 if unit == "y" else 1)
    year, month = divmod(months, 12)
    return date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def _age(found: re.Match[str], today: date) -> str | None:
    if found["year"]:
        years = today.year - int(found["year"])
        if years < 1:
            return None
        return f"{years - 1} until the birthday in {today.year}, and {years} from then on."
    born = _found(found, 1, today, ahead=False)
    if born > today or not any(found[name] for name in ("year1", "year1b", "iso1", "year1c")):
        return None  # without a year nobody knows
    years = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if not years:
        return None
    return f"{years} {'year' if years == 1 else 'years'} old, born on {_said(born)}."


def _found(found: re.Match[str], n: int, today: date, *, ahead: bool) -> date:
    """The day that is named. Without a year it is the next one, or the last."""

    parts = found.groupdict()
    if parts[f"iso{n}"]:
        return date.fromisoformat(parts[f"iso{n}"])
    year = parts[f"year{n}"] or parts[f"year{n}b"] or parts[f"year{n}c"]
    if parts[f"fixed{n}"]:
        month, day = _FIXED[parts[f"fixed{n}"].casefold()]
    else:
        name = (parts[f"month{n}"] or parts[f"month{n}b"])[:3].casefold()
        month = next(i for i, each in enumerate(_MONTHS, 1) if each.startswith(name))
        day = int(parts[f"day{n}"] or parts[f"day{n}b"])
    if year:
        return date(int(year), month, day)
    for away in range(9):
        near = today.year + (away if ahead else -away)
        try:
            there = date(near, month, day)
        except ValueError:  # 29 February
            continue
        if there >= today if ahead else there <= today:
            return there
    raise ValueError


def _said(day: date, *, weekday: bool = True) -> str:
    return f"{f'{day:%A}, ' if weekday else ''}{day:%B} {day.day}, {day.year}"


def _distance(first: date, last: date, unit: str | None, words: str) -> str:
    days = (last - first).days
    if days == 0 and not words.startswith("from"):
        return f"That is today, {_said(last)}."
    if (unit or "days").casefold() == "days":
        return f"{days:,} {'day' if days == 1 else 'days'} {words}."
    weeks, rest = divmod(days, 7)
    parts = ((weeks, "week"), (rest, "day"))
    each = [f"{n:,} {name}{'' if n == 1 else 's'}" for n, name in parts if n]
    return f"{' and '.join(each) or '0 weeks'} {words}."


# -- hours and minutes --------------------------------------------------------------------

_LEFT = re.compile(
    _ASK + r"(?:how (?:many (?P<unit>hours|minutes)|long|much time)\s+"
    r"(?:is it\s+|are there\s+|is there\s+|is\s+|are\s+|do i have\s+)?(?:left\s+)?)"
    r"(?:until|till|to|before)\s+(?:it(?:'s| is)\s+)?"
    r"(?:(?P<named>midnight|noon|midday)|(?P<hour>\d{1,2})(?::(?P<minute>\d\d))?\s*"
    r"(?P<half>[ap]\.?m)?)$",
    re.I,
)
_HOUR = r"(?P<h{n}>\d{{1,2}})(?::(?P<m{n}>\d\d))?\s*(?P<half{n}>[ap]\.?m\.?)?"
_FROM_TO = re.compile(
    _ASK + r"(?:(?:how (?:many hours|long|much time)|hours)(?: is it| are there| is there| is)?\s+"
    r"(?:between|from)\s+" + _HOUR.format(n=1) + r"\s+(?:and|to|until|till|-)\s+"
    + _HOUR.format(n=2) + ")$", re.I,
)
_AWAY = re.compile(
    _ASK + r"what(?:'s| is| was| will)?\s+(?:the\s+)?time\s+(?:is it|was it|will it be|will be)?\s*"
    r"(?P<in>in\s+)?(?P<number>\d{1,3}|an?|half an)\s+(?P<unit>hours?|minutes?|mins?)"
    r"(?P<way>\s+from now|\s+ago)?$",
    re.I,
)


def _clock(asked: str, now: datetime) -> str | None:
    if found := _LEFT.match(asked):
        return _left(found, now)
    if found := _FROM_TO.match(asked):
        first, last = _minutes(found, 1), _minutes(found, 2)
        if first is None or last is None:
            return None
        night = last <= first
        hours, minutes = divmod(last - first + (1440 if night else 0), 60)
        parts = [f"{n} {name}{'' if n == 1 else 's'}" for n, name in
                 ((hours, "hour"), (minutes, "minute")) if n]
        return f"{' and '.join(parts)}{', until the next day' if night else ''}."
    if (found := _AWAY.match(asked)) and bool(found["in"]) != bool(found["way"]):
        number = {"a": 1.0, "an": 1.0, "half an": 0.5}.get(found["number"].casefold())
        number = float(found["number"]) if number is None else number
        minutes = number * (60 if found["unit"].casefold().startswith("h") else 1)
        ago = (found["way"] or "").strip().casefold() == "ago"
        # Through UTC, so that a clock that is put forward in between counts.
        then = (now.astimezone(UTC) + timedelta(minutes=-minutes if ago else minutes)).astimezone(
            now.tzinfo
        )
        days = (then.date() - now.date()).days
        beside = {0: "", 1: " tomorrow", -1: " yesterday"}.get(days, f" on {_said(then.date())}")
        return f"{'It was' if ago else 'It will be'} {_time(then)}{beside}."
    return None


def _minutes(found: re.Match[str], n: int) -> int | None:
    """Since midnight. "9 to 5" may be either half of the day."""

    hour, minute = int(found[f"h{n}"]), int(found[f"m{n}"] or 0)
    half = (found[f"half{n}"] or "").casefold().replace(".", "")
    if minute > 59 or hour > 23 or (half and not 1 <= hour <= 12):
        return None
    if half:
        return (hour % 12 + (12 if half == "pm" else 0)) * 60 + minute
    sure = found[f"m{n}"] and (hour > 12 or len(found[f"h{n}"]) == 2)
    return hour * 60 + minute if sure else None


def _left(found: re.Match[str], now: datetime) -> str | None:
    if found["named"]:
        hour, minute = 0 if found["named"].casefold() == "midnight" else 12, 0
        words = found["named"].casefold()
    else:
        hour, minute = int(found["hour"]), int(found["minute"] or 0)
        half = (found["half"] or "").casefold().replace(".", "")
        if minute > 59 or hour > 23 or (half and not 1 <= hour <= 12):
            return None
        if half:
            hour = hour % 12 + (12 if half == "pm" else 0)
        elif not found["minute"]:
            return None  # "until 5" can be either half of the day
        words = ""
    then = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if then <= now:
        then += timedelta(days=1)
    left = round((then.astimezone(UTC) - now.astimezone(UTC)).total_seconds() / 60)
    if (found["unit"] or "").casefold() == "minutes":
        each = [f"{left:,} {'minute' if left == 1 else 'minutes'}"]
    else:
        hours, minutes = divmod(left, 60)
        parts = ((hours, "hour"), (minutes, "minute"))
        each = [f"{n} {name}{'' if n == 1 else 's'}" for n, name in parts if n]
    return f"{' and '.join(each) or 'Less than a minute'} until {words or _time(then)}."


def _time(when: datetime) -> str:
    return f"{when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"
