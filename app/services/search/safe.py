"""Pages made for adults stay out of the results, unless the question asks for them.

Search engines filter as well, and are told to. But an engine that understands nothing of a
question than "last week" and "India" has answered one about shoes with such pages, and a child
may have asked it.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

_ASKED_FOR = re.compile(
    r"\b(?:porn\w*|xxx|hentai|sex\w*|nud(?:e|es|ity)|naked|fetish\w*|erotic\w*|escorts?|onlyfans|"
    r"adult (?:sites?|videos?|films?|content)|strip ?(?:club|tease)\w*)\b", re.I,
)
_HOST = re.compile(
    r"porn|xxx|hentai|xvideos|xnxx|xhamster|redtube|brazzers|chaturbate|stripchat|camgirls?|"
    r"callgirls?|escortgirls?|fetish|onlyfans|(?<![a-z])(?:sex(?!ton|ual|ed)|nudes?)(?![a-z]*\.gov)",
    re.I,
)
_XXX = r"porn\w*|(?<!bowl )(?<!the )xxx"  # Super Bowl XXX, the XXX Olympiad
_TITLE = re.compile(
    r"\b(?:free|best|hot|hottest|watch|top|real|live|amateur|hd|desi)\b[^.|]{0,30}"
    rf"\b(?:{_XXX}|hentai|sex (?:videos?|cams?|chat|tube|movies|clips)|nudes)\b|"
    rf"\b(?:{_XXX}|sex|nude) (?:videos?|tube|movies|pics|photos|clips|cams?|stars?)\b", re.I,
)


def asked_for(query: str) -> bool:
    return _ASKED_FOR.search(query) is not None


def level(query: str) -> int:
    """How strictly SearXNG is asked to filter: 2 is strict, 1 is moderate."""

    return 1 if asked_for(query) else 2


def fit_to_show(query: str, title: str, url: str) -> bool:
    if asked_for(query):
        return True
    return not _HOST.search(urlparse(url).hostname or "") and not _TITLE.search(title)
