"""Reading "How much is 1,500 dollars in rupees?": an amount and two currencies.

Only a question that is nothing but this is read. "How much did the pound fall against the
dollar?" and "200 pounds in kg" are left to the chat model, as are currencies the exchange
rates do not hold.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

#: The currencies the rates hold, as people call them. A plain "dollar" is the American one.
_CALLED: dict[str, str] = {
    "AUD": r"(?:australian|aussie) dollars?|au?\$",
    "BRL": r"(?:brazilian )?(?:real|reais|reals)|r\$",
    "CAD": r"canadian dollars?|ca?\$",
    "CHF": r"(?:swiss )?francs?",
    "CNY": r"(?:chinese )?(?:yuan|renminbi|rmb)",
    "CZK": r"(?:czech )?korunas?|czech crowns?",
    "DKK": r"danish (?:krone[rn]?|crowns?)",
    "EUR": r"euros?|€",
    "GBP": r"(?:british |uk )?pounds?(?: sterling)?|quid|£",
    "HKD": r"hong kong dollars?|hk\$",
    "HUF": r"(?:hungarian )?forints?",
    "IDR": r"(?:indonesian )?rupiahs?",
    "ILS": r"(?:israeli )?(?:new )?shekels?|₪",
    "INR": r"(?:indian )?rupees?|rs\.?|₹",
    "ISK": r"icelandic (?:kr[oó]na|kr[oó]nur|crowns?)",
    "JPY": r"(?:japanese )?yen|¥",
    "KRW": r"(?:south )?(?:korean )?won|₩",
    "MXN": r"mexican pesos?",
    "MYR": r"(?:malaysian )?ringgits?",
    "NOK": r"norwegian (?:krone[rn]?|crowns?)",
    "NZD": r"(?:new zealand|kiwi) dollars?|nz\$",
    "PHP": r"(?:philippine|filipino) pesos?|₱",
    "PLN": r"(?:polish )?z[lł]ot(?:y|ys|ych)|zł",
    "RON": r"(?:romanian )?(?:leu|lei)",
    "SEK": r"swedish (?:kronor|krona|crowns?)",
    "SGD": r"singapore(?:an)? dollars?|s\$",
    "THB": r"(?:thai )?bahts?|฿",
    "TRY": r"(?:turkish )?liras?|₺",
    "USD": r"(?:us |u\.s\. |american )?(?:dollars?|bucks?)|us\$|\$",
    "ZAR": r"(?:south african )?rands?",
}
_TIMES = {
    "hundred": 100, "thousand": 1_000, "k": 1_000, "grand": 1_000, "lakh": 100_000,
    "lakhs": 100_000, "lac": 100_000, "million": 1_000_000, "m": 1_000_000, "mn": 1_000_000,
    "crore": 10_000_000, "crores": 10_000_000, "billion": 1_000_000_000, "bn": 1_000_000_000,
}  # fmt: skip


def _currency(name: str) -> str:
    # Longer names first, so that "hk$" is not read as "$".
    each = sorted(_CALLED.items(), key=lambda one: -len(one[1]))
    return f"(?P<{name}>{'|'.join(f'{code}|{called}' for code, called in each)})"


_NUMBER = (
    r"(?:(?P<number>\d[\d,. ]*\d|\d)\s*(?P<times>" + "|".join(sorted(_TIMES, key=len, reverse=True))
    + r")?(?![a-z]*\d)|(?P<one>an?|one)(?=\s))"
)
_LEAD = (
    r"^(?:(?:hi|hey|hello|please|ok|so|neo|can you|could you|tell me|what would|what does)[\s,]+)*"
    r"(?:(?:how much|how many|what)(?:\s+(?:is|are|would|does))?(?:'s)?|convert|change|exchange|"
    r"(?:what(?:'s| is)\s+)?(?:the\s+)?(?:current\s+)?(?:exchange|conversion)\s+rate\s+"
    r"(?:of|for|from|between))?\s*"
)
_END = (
    r"(?:\s+(?:exchange\s+|conversion\s+)?rate)?"
    r"(?:\s+(?:today|now|right now|currently|please|at the moment|be|cost|worth))*[\s?!.]*$"
)
_BETWEEN = r"\s*(?:\b(?:is|are|worth|be)\s+)?(?:\b(?:in|to|into|as|and)\b|/|=)\s*(?:an?\s+|the\s+)?"
_ASKED = (
    re.compile(
        _LEAD + _NUMBER + r"\s*" + _currency("first") + _BETWEEN + _currency("second") + _END, re.I
    ),
    # "$1,500 in euros"
    re.compile(
        _LEAD + r"(?P<first>(?:us|ca|au|nz|hk|c|a|s|r)?\$|[€£¥₹₩₪₺฿₱]|rs\.?|[a-z]{3}(?=\s?\d))\s*"
        + _NUMBER + _BETWEEN + _currency("second") + _END,
        re.I,
    ),
    # "how many rupees are 20 dollars?"
    re.compile(
        r"^how many\s+" + _currency("second") + r"\s+(?:is|are|for|do i get for|would be)\s+"
        + _NUMBER + r"\s*" + _currency("first") + _END,
        re.I,
    ),
    # "dollar to rupee", "USD/INR rate"
    re.compile(_LEAD + _currency("first") + _BETWEEN + _currency("second") + _END, re.I),
)  # fmt: skip
#: After such an answer: "and in euros?", "what about 200?", "and 50 pounds?"
_NEXT = re.compile(
    r"^(?:(?:and|or|what about|how about|now)\s+)+(?:(?:(?:in|to|into)\s+)?" + _currency("second")
    + "|" + _NUMBER + r"(?:\s*" + _currency("first") + r")?)" + _END,
    re.I,
)  # fmt: skip


@dataclass(frozen=True)
class Exchange:
    amount: Decimal
    first: str
    second: str


def asked(query: str) -> Exchange | None:
    for form in _ASKED:
        found = form.match(query.strip())
        if found is None:
            continue
        amount = _amount(found)
        first, second = _code(found["first"]), _code(found["second"])
        if amount is None or first is None or second is None or first == second:
            return None
        return Exchange(amount, first, second)
    return None


def goes_on(query: str, amount: Decimal, first: str, second: str) -> Exchange | None:
    """A short question after an answer about these."""

    found = _NEXT.match(query.strip())
    if found is None:
        return None
    if found["second"]:
        second = _code(found["second"]) or second
    else:
        amount, first = _amount(found) or amount, _code(found["first"] or "") or first
    return Exchange(amount, first, second) if first != second else None


def _code(said: str) -> str | None:
    said = " ".join(said.split())
    if said.upper() in _CALLED:
        return said.upper()
    for code, called in _CALLED.items():
        if re.fullmatch(called, said, re.I):
            return code
    return None


def readable(amount: Decimal) -> str:
    """An amount with two places, or with enough of them to see a very small one."""

    if 0 < abs(amount) < Decimal("0.1"):
        return f"{amount:.{1 - amount.adjusted()}f}"
    return f"{amount:,.2f}"


def _amount(found: re.Match[str]) -> Decimal | None:
    parts = found.groupdict()
    number = (parts.get("number") or "").replace(" ", "").rstrip(",.")
    if not number:
        return Decimal(1)
    point, comma = number.rfind("."), number.rfind(",")
    if point >= 0 and comma >= 0:
        # The last one is before the cents: 1,500.50 or 1.500,50.
        aside = "," if point > comma else "."
        number = number.replace(aside, "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:,\d{2,3})*,\d{3}", number):
        number = number.replace(",", "")  # 1,500 and 1,50,000
    else:
        number = number.replace(",", ".")
    if number.count(".") > 1:
        number = number.replace(".", "")  # 1.500.000
    return Decimal(number) * _TIMES.get((parts.get("times") or "").casefold(), 1)
