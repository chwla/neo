"""Measures in other units: "5 feet 8 inches in cm", "100 f in c", "how many ml in a cup?".

Worked out here because small models get it wrong, and only when both units measure the same:
"50 pounds in rupees" is about money.
"""

from __future__ import annotations

import re
from fractions import Fraction

F = Fraction
#: kind: (how large it is in the smallest of its kind, one, several, other ways to write it)
_UNITS: dict[str, tuple[tuple[Fraction, str, str, str], ...]] = {
    "length": (
        (F(1), "mm", "mm", r"millimet(?:er|re)s?|mm"),
        (F(10), "cm", "cm", r"centimet(?:er|re)s?|cms?"),
        (F(1000), "m", "m", r"met(?:er|re)s?|mtrs?|m"),
        (F(1_000_000), "km", "km", r"kilomet(?:er|re)s?|kms?"),
        (F("25.4"), "inch", "inches", r"inch(?:es)?|in|\"|\u201d|\u2033|''"),
        (F("304.8"), "foot", "feet", r"foot|feet|ft|'|\u2019|\u2032"),
        (F("914.4"), "yard", "yards", r"yards?|yds?"),
        (F(1_609_344), "mile", "miles", r"miles?|mi"),
        (F(1_852_000), "nautical mile", "nautical miles", r"nautical miles?|nmi"),
    ),
    "weight": (
        (F(1), "mg", "mg", r"milligram(?:me)?s?|mgs?"),
        (F(1000), "g", "g", r"gram(?:me)?s?|gms?|g"),
        (F(1_000_000), "kg", "kg", r"kilogram(?:me)?s?|kilos?|kgs?"),
        (F(1_000_000_000), "tonne", "tonnes", r"(?:metric )?tonnes?|metric tons?"),
        (F("28349.523125"), "ounce", "ounces", r"ounces?|oz"),
        (F("453592.37"), "pound", "pounds", r"pounds?|lbs?"),
        (F("6350293.18"), "stone", "stone", r"stones?"),
    ),
    "volume": (
        (F(1), "ml", "ml", r"millilit(?:er|re)s?|ml"),
        (F(10), "cl", "cl", r"centilit(?:er|re)s?|cl"),
        (F(100), "dl", "dl", r"decilit(?:er|re)s?|dl"),
        (F(1000), "litre", "litres", r"lit(?:er|re)s?|ltrs?|l"),
        (F("4.92892159375"), "US teaspoon", "US teaspoons", r"(?:us )?(?:teaspoons?|tsps?)"),
        (F("14.78676478125"), "US tablespoon", "US tablespoons",
         r"(?:us )?(?:tablespoons?|tbsps?)"),
        (F("29.5735295625"), "US fluid ounce", "US fluid ounces",
         r"(?:us )?(?:fluid ounces?|fl\.? ?oz)"),
        (F("236.5882365"), "US cup", "US cups", r"(?:us )?cups?"),
        (F("473.176473"), "US pint", "US pints", r"(?:us )?pints?"),
        (F("946.352946"), "US quart", "US quarts", r"(?:us )?quarts?"),
        (F("3785.411784"), "US gallon", "US gallons", r"(?:us )?gall?ons?"),
        (F("568.26125"), "UK pint", "UK pints", r"(?:uk|imperial|british) pints?"),
        (F("4546.09"), "UK gallon", "UK gallons", r"(?:uk|imperial|british) gall?ons?"),
    ),
    "area": (
        (F("0.0001"), "cm\u00b2", "cm\u00b2",
         r"square centimet(?:er|re)s?|sq\.? ?cm|cm\u00b2|cm2"),
        (F(1), "m\u00b2", "m\u00b2", r"square met(?:er|re)s?|sq\.? ?(?:m|mtrs?)|m\u00b2|m2|sqm"),
        (F(1_000_000), "km\u00b2", "km\u00b2",
         r"square kilomet(?:er|re)s?|sq\.? ?kms?|km\u00b2|km2"),
        (F(10_000), "hectare", "hectares", r"hectares?|ha"),
        (F("0.09290304"), "square foot", "square feet",
         r"square (?:foot|feet)|sq\.? ?(?:ft|feet)|sqft|ft\u00b2|ft2"),
        (F("0.83612736"), "square yard", "square yards", r"square yards?|sq\.? ?(?:yds?|yards?)"),
        (F("4046.8564224"), "acre", "acres", r"acres?"),
        (F("2589988.110336"), "square mile", "square miles", r"square miles?|sq\.? ?mi(?:les?)?"),
    ),
    "speed": (
        (F(1), "km/h", "km/h", r"kilomet(?:er|re)s? (?:per|an) hour|km ?/ ?h(?:r|our)?|kmp?h|kph"),
        (F("1.609344"), "mph", "mph", r"miles? (?:per|an) hour|mph|mi/h"),
        (F("3.6"), "m/s", "m/s", r"met(?:er|re)s? (?:per|a) second|m ?/ ?s(?:ec)?|mps"),
        (F("1.852"), "knot", "knots", r"knots?|kn"),
    ),
    "time": (
        (F(1), "second", "seconds", r"seconds?|secs?|s"),
        (F(60), "minute", "minutes", r"minutes?|mins?"),
        (F(3600), "hour", "hours", r"hours?|hrs?|h"),
        (F(86_400), "day", "days", r"days?"),
        (F(604_800), "week", "weeks", r"weeks?"),
    ),
    "energy": (
        (F(1), "kJ", "kJ", r"kilojoules?|kj"),
        (F("4.184"), "kcal", "kcal", r"kilocalories?|kcals?|calories?|cals?"),
    ),
    "count": (
        (F(1000), "thousand", "thousand", r"thousands?"),
        (F(100_000), "lakh", "lakh", r"lakhs?|lacs?"),
        (F(1_000_000), "million", "million", r"millions?"),
        (F(10_000_000), "crore", "crore", r"crores?"),
        (F(1_000_000_000), "billion", "billion", r"billions?"),
    ),
}
_FEET, _INCH = ("length", 5), ("length", 4)
_DEGREES = {
    "C": r"(?:\u00b0 ?|deg(?:ree)?s? ?)?(?:celsius|celcius|centigrade|c)",
    "F": r"(?:\u00b0 ?|deg(?:ree)?s? ?)?(?:fahrenheit|farenheit|f)",
    "K": r"(?:deg(?:ree)?s? )?(?:kelvins?|k)",
}
_ANY = [
    (kind, n, re.compile(words, re.I))
    for kind, rows in _UNITS.items() for n, (_, _, _, words) in enumerate(rows)
]  # fmt: skip
_UNIT = "(?:" + "|".join(
    sorted((f"(?:{row[3]})" for rows in _UNITS.values() for row in rows), key=len, reverse=True)
) + r")(?![^\W\d_])"
_N = r"(?:\d+ \d+/\d+|\d+/\d+|\d[\d,]*(?:\.\d+)?|\.\d+|an?|one|half an?)"
_MEASURE = rf"{_N} ?{_UNIT}(?:,? (?:and )?{_N} ?{_UNIT}|,? ?(?:and )?\d+(?:\.\d+)?(?: ?{_UNIT})?)?"
_ASK = (
    r"(?:(?:hi|hey|hello|neo|please|ok|so|quick|can you|could you|tell me)[\s,]+)*"
    r"(?:(?:convert|change|turn|calculate|what(?:['\u2019]?s| is| are)|"
    r"how (?:much|many|tall|long|high|heavy|far|big|hot|cold|fast)(?: is| are)?) )?"
)
_INTO = r" ?(?:in|into|to|as|=|equals?(?: how many)?|is how many) ?(?:how many )?"
_TO = re.compile(rf"^{_ASK}(?P<what>{_MEASURE}){_INTO}(?P<unit>{_UNIT})$", re.I)
_HOW_MANY = re.compile(
    rf"^(?:(?:so|ok|and|hey|neo)[\s,]+)*how many (?P<unit>{_UNIT})(?: (?:is|are|make|makes|equals?|"
    rf"go(?:es)?))?(?: there)?(?: in(?:to)?)? (?P<what>{_MEASURE})$", re.I,
)
_TEMPERATURE = re.compile(
    rf"^{_ASK}(?P<n>(?:-|\u2212|minus )?\d+(?:[.,]\d+)?) ?"
    rf"(?:(?P<of>{'|'.join(_DEGREES.values())})|deg(?:ree)?s?|\u00b0)"
    rf"{_INTO}(?P<to>{'|'.join(_DEGREES.values())})$", re.I,
)
_PART = re.compile(rf"(?P<n>{_N}) ?(?P<unit>{_UNIT})?", re.I)


def answer(asked: str) -> str | None:
    """``asked`` has single spaces and no question mark at its end."""

    asked = re.sub(r"[\s,]+(?:please|pls|for me)$", "", asked, flags=re.I)
    asked = re.sub(r"^(?:and|what about|how about)\s+(?=\d)", "", asked, flags=re.I)
    for sign, part in {"\u00bd": "1/2", "\u00bc": "1/4", "\u00be": "3/4"}.items():
        asked = re.sub(rf" ?{sign}", f" {part}", asked).strip()
    return _degrees(asked) or _measure(asked)


def _which(word: str, kind: str | None = None) -> list[tuple[str, int]]:
    return [(k, n) for k, n, words in _ANY if kind in (None, k) and words.fullmatch(word)]


def _number(said: str) -> Fraction | None:
    said = said.casefold()
    if said in {"a", "an", "one"}:
        return F(1)
    if said.startswith("half"):
        return F(1, 2)
    if re.fullmatch(r"\d+,\d{1,2}", said):  # "2,5 kg"
        said = said.replace(",", ".")
    elif "," in said and not re.fullmatch(r"\d{1,3}(?:,\d{2,3})*,\d{3}(?:\.\d+)?", said):
        return None
    try:
        return sum((F(part) for part in said.replace(",", "").split()), F(0))
    except (ValueError, ZeroDivisionError):
        return None


def _measure(asked: str) -> str | None:
    asked = re.sub(r"\b(feet|foot|ft) (?:and )?(?:inch(?:es)?|in)$", r"\1", asked, flags=re.I)
    found = _TO.match(asked) or _HOW_MANY.match(asked)
    if found is None or len(asked) > 80:
        return None
    for kind, to in _which(found["unit"]):
        parts = _parts(found["what"], kind)
        if parts is None:
            continue
        rows = _UNITS[kind]
        size, one, several, _ = rows[to]
        whole = sum((count * rows[n][0] for count, n in parts), F(0)) / size
        said = " ".join(
            f"{_written(count)[0]} {rows[n][1] if count == 1 else rows[n][2]}" for count, n in parts
        )
        number, rounded = _written(whole)
        about = "about " if rounded else ""
        given = f"{said} = {about}{number} {one if whole == 1 else several}"
        if (kind, to) == _FEET and rounded and 1 < whole < 100:
            # Nobody says "5.58 feet tall".
            inches = round(whole * 12)
            left = f" {inches % 12} inch{'es' if inches % 12 != 1 else ''}" if inches % 12 else ""
            given += f", or {inches // 12} feet{left}"
        return given
    return None


def _parts(said: str, kind: str) -> list[tuple[Fraction, int]] | None:
    """ "5 feet 8" is 5 feet and 8 inches."""

    parts: list[tuple[Fraction, int]] = []
    said = re.sub(r",? and ", " ", said.strip(), flags=re.I)
    at = 0
    while at < len(said):
        found = _PART.match(said, at)
        if found is None or len(parts) == 2:
            return None
        count = _number(found["n"])
        if found["unit"]:
            which = _which(found["unit"], kind)
        else:
            which = [_INCH] if parts and (kind, parts[0][1]) == _FEET else []
        if count is None or not which:
            return None
        parts.append((count, which[0][1]))
        at = found.end()
        while at < len(said) and said[at] in " ,":
            at += 1
    if len(parts) == 2 and _UNITS[kind][parts[0][1]][0] <= _UNITS[kind][parts[1][1]][0]:
        return None  # "8 inches 5 feet" is no one measure
    return parts or None


def _degrees(asked: str) -> str | None:
    found = _TEMPERATURE.match(asked)
    if found is None or len(asked) > 80:
        return None

    def which(word: str) -> str:
        return next(name for name, words in _DEGREES.items() if re.fullmatch(words, word, re.I))

    to = which(found["to"])
    # "100 degrees in Celsius" can only have been the other one.
    of = which(found["of"]) if found["of"] else {"C": "F", "F": "C"}.get(to, "C")
    if of == to:
        return None
    n = F(re.sub(r"\u2212|minus ", "-", found["n"], flags=re.I).replace(",", "."))
    celsius = {"C": n, "F": (n - 32) * F(5, 9), "K": n - F("273.15")}[of]
    if celsius < F("-273.15"):
        return None
    value = {"C": celsius, "F": celsius * F(9, 5) + 32, "K": celsius + F("273.15")}[to]
    sign = {"C": "\u00b0C", "F": "\u00b0F", "K": " K"}
    number, rounded = _written(value, places=1 if "K" not in (of, to) else 2)
    about = "about " if rounded else ""
    return f"{_written(n)[0]}{sign[of]} = {about}{number}{sign[to]}"


def _written(value: Fraction, places: int = 2) -> tuple[str, bool]:
    """A number to read, and whether it was rounded."""

    if value and abs(value) < 1:  # "0.000621 miles"
        digits = 3
        while abs(value) * 10 ** (digits - 2) < 1 and digits < 15:
            digits += 1
        places = max(places, digits)
    text = f"{float(round(value, places)):,.{places}f}"
    text = (text.rstrip("0").rstrip(".") if "." in text else text).replace("-", "\u2212")
    return text, round(value, places) != value
