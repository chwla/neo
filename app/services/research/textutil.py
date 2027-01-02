"""Small, topic-agnostic text and URL helpers shared by the research stages."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from datetime import date
from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dateutil import parser as date_parser

# Function words of English. Linguistic, not topical: they carry no subject matter.
_STOPWORDS = frozenset(
    """
    a about above after again against all also am an and any are as at be because been
    before being below between both but by can could did do does doing down during each
    few for from further had has have having he her here hers him his how i if in into is
    it its itself just me more most my no nor not now of off on once only or other our out
    over own same she should so some such than that the their them then there these they
    this those through to too under until up very was we were what when where which while
    who whom why will with would you your yours between versus vs via per etc
    """.split()
)

_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#]*(?:[.-][a-z0-9+#]+)*")
#: Symbols a token may carry that set a short name apart from the letter it is written with.
_NAME_SYMBOLS = "+#"
_TRACKING_PARAMS = frozenset(
    {
        "gclid",
        "fbclid",
        "msclkid",
        "yclid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "ref",
        "ref_src",
        "spm",
        "_hsenc",
        "_hsmi",
    }
)
_SECOND_LEVEL_LABELS = frozenset(
    {"co", "com", "ac", "gov", "edu", "org", "net", "or", "ne", "go", "gob", "gouv", "mil", "nic"}
)


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def tokens(text: str) -> list[str]:
    return [
        token
        for token in _TOKEN.findall((text or "").lower())
        if token not in _STOPWORDS and (len(token) > 1 or token.isdigit())
    ]


_SENTENCE_END = re.compile(r"(?<=[.!?\u3002\uff01\uff1f])\s+")
#: A full stop that shortens a word: "designed by D. Freshfield", "[ O.S. 3 May ]", "in St. Mary's".
_SHORTENED = re.compile(
    r"(?:^|[\s(\[,.])(?:[^\W\d_]|St|Dr|Mrs?|Ms|Prof|vs|ca|cf|[Ff]igs?|spp?|approx|e\.g|i\.e)\.$"
)
#: Words no name and no unit begins with, so the full stop before one did end a sentence. In
#: small letters they go on with it: "in the U.S. and Canada".
_BEGINS = re.compile(
    r"(?:The|An?|Its?|This|These|Those|In|On|At|For|From|He|She|They|We|There|But|And|However|"
    r"As|If|When|While|After|By|To|With|Some|Many|Most|All|No|One)\b"
)


def _runs_on(sentence: str, following: str) -> bool:
    """Whether the full stop at the end of ``sentence`` stands inside it."""
    if sentence.count("(") + sentence.count("[") > sentence.count(")") + sentence.count("]"):
        # Up to the bracket that closes it: "Titus ( r. 79-81 )", "(see Smith et al. 2020)".
        closes = following.count(")") + following.count("]")
        if closes > following.count("(") + following.count("["):
            return True
    return bool(_SHORTENED.search(sentence)) and not _BEGINS.match(following)


def split_sentences(text: str) -> list[str]:
    """Sentence-sized units of a chunk: its lines, each split after sentence punctuation.

    Lines without sentence punctuation (list items, table rows, headings) stay whole. The units
    are what the evidence judge cites by number, so an excerpt is rebuilt from the chunk's own
    words rather than copied out by a model.
    """
    units: list[str] = []
    for line in (text or "").split("\n"):
        begun = len(units)
        for piece in _SENTENCE_END.split(line.strip()):
            piece = normalize_ws(piece)
            if len(units) > begun and piece and _runs_on(units[-1], piece):
                units[-1] = f"{units[-1]} {piece}"
            elif piece:
                units.append(piece)
    return units


def token_set(text: str) -> set[str]:
    return set(tokens(text))


def stem(token: str) -> str:
    """A crude English stem, so "photos", "posting" and "posted" meet "photo" and "post"."""
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith(("sses", "xes", "zes", "ches", "shes")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    if len(token) > 4 and token.endswith("ed"):
        return token[:-2]
    return token


def stem_set(text: str) -> set[str]:
    return {stem(token) for token in tokens(text)}


#: "What are the best ways to save electricity at home?", "how do I remove rust from a pan?"
_ASKS_FOR_WAYS = re.compile(
    r"^(?:(?:please|hi|hey|ok|neo|so|tell me|give me|find|list|research|show me)\b[\s,:]*)*"
    r"(?:what(?:['\u2019]?s| is| are)? |some |any |the |which (?:is|are) )*"
    r"(?:how to |how (?:can|do|could|should|might|would) "
    r"(?:i|we|you|people|one|somebody|someone) |"
    r"(?:[a-z]+ ){0,3}?(?:ways?|tips|methods?|steps|tricks|ideas) (?:to|for|on|of) )", re.I,
)
_HELD_TOGETHER = re.compile(
    r"\b(?:vs|versus|than|compar\w+|differ(?:s|ent|ences?)?|between|similar\w*)\b", re.I
)
_OF_ANY_WAY = frozenset(
    stem(word) for word in (
        "how to can do does could should might would what which who when where why is are was the "
        "a an and or for of on in at by with from without my your our his her their i we you me us "
        "it its this that these those best good better easy easiest simple simplest quick quickest "
        "fast fastest cheap cheapest effective efficient safe safest right proper properly way "
        "ways tip tips method methods step steps trick tricks idea ideas please some any all more "
        "most many much give tell find list show get make be have there need want about so if"
    ).split()
)


def as_typed(question: str) -> str:
    """A question as a search: the person's own words, without the mark at their end."""
    return normalize_ws(question).rstrip(" ?.!")


def asked_ways(query: str) -> set[str]:
    """What a question for advice is about, as word stems: save, electricity, home. Empty for
    every other question.

    Its words are topics and not names: a good tip ("shut the door of a room you cool") names
    none of them, so it is the page that has to be on the topic. Seen live: every tip was left
    out as "not about home, electricity", and what a home is was the one confirmed finding.
    """

    text = normalize_ws(query)
    if not _ASKS_FOR_WAYS.match(text) or _HELD_TOGETHER.search(text):
        return set()
    return stem_set(text) - _OF_ANY_WAY


def on_topic(asked: set[str], *texts: str) -> bool:
    """Whether a page and its passage speak of more than one word of what was asked."""

    return len(asked & stem_set(" ".join(texts))) >= (2 if len(asked) > 2 else 1)


_SAYS_WHAT_TO_DO = re.compile(
    r"^(?:(?:so|then|also|instead|and|or|if you [^,]{1,60}|when you [^,]{1,60}),? )?(?:try|avoid|"
    r"keep|use|turn|make|set|put|take|get|do|don['\u2019]?t|never|always|switch|shut|close|open|"
    r"check|buy|install|replace|choose|look|ask|start|stop|clean|wash|add|remove|limit|reduce|"
    r"consider|plan|go|eat|drink|wear|cover|lower|raise|unplug|insulate|write|read|practi[cs]e|"
    r"learn|talk|give|leave|let|wait|apply|rinse|soak|mix|run|walk|save|pay|move|bring)\b|"
    r"\b(?:you (?:can|should|could|must|may|need)|should|try to|avoid|make sure|be sure|instead of|"
    r"recommend\w*|advise\w*|helps? (?!of\b)(?:to |you |with )?\w+|(?:can|may|will) "
    r"(?:greatly )?(?:help|reduce|improve|save|cut|lower|prevent|benefit|"
    r"be (?:reduced|improved|prevented|avoided|"
    r"saved|optimal|beneficial|helpful|effective|good))|(?:reduces|improves|saves|cuts|lowers|"
    r"prevents) |(?:is|are) (?:the |a )?(?:key|best|good|great|important|essential|crucial|"
    r"helpful|effective|better) (?:way )?(?:to|for)\b)", re.I,
)


#: Somebody speaking for a country or an institute: "we must increase it", "we can provide".
_FOR_EVERYBODY = re.compile(
    r"\bwe (?:must|can|could|should|need|have to|want|will)\b", re.I
)


def says_what_to_do(text: str) -> bool:
    """Whether a sentence is a tip and not only a fact: it tells somebody to do something, or
    what doing it is good for."""

    if text.rstrip().endswith("?") or _FOR_EVERYBODY.search(text):
        return False
    return _SAYS_WHAT_TO_DO.search(text.strip()) is not None


def jaccard(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def name_forms(names: list[str]) -> set[str]:
    """Separator-insensitive forms of a set of names, ignoring forms too short to match.

    A name whose letters are too few to find inside run-together text still has a form when
    symbols that prose never attaches to a word make it distinctive (a letter followed by
    "#" or "++"). That form keeps its symbols and is matched as a whole word by
    :func:`mentions_any`, since stripping them would leave a letter that every text contains.
    """
    forms: set[str] = set()
    for name in names:
        form = compact(name)
        if len(form) >= 3:
            forms.add(form)
            continue
        written = re.sub(r"\s+", "", (name or "").lower())
        if any(symbol in written for symbol in _NAME_SYMBOLS) and _TOKEN.fullmatch(written):
            forms.add(written)
    return forms


def mentions_any(text: str, forms: set[str]) -> bool:
    haystack = compact(text)
    lowered: str | None = None
    for form in forms:
        if form.isalnum():
            if form in haystack:
                return True
            continue
        lowered = (text or "").lower() if lowered is None else lowered
        if _written_form(form).search(lowered):
            return True
    return False


@lru_cache(maxsize=256)
def _written_form(form: str) -> re.Pattern[str]:
    # No letter, digit or symbol attached before it and no letter or symbol after it, so a
    # version number may follow but a longer word may not.
    return re.compile(rf"(?<![a-z0-9+#]){re.escape(form)}(?![a-z+#])")


_WORD = re.compile(r"[A-Za-z0-9]+")
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9&]{1,7}s?\b")


def _singular(form: str) -> str:
    return form[:-1] if len(form) > 4 and form.endswith("s") else form


def names_as_words(text: str, names: list[str]) -> bool:
    """Whether ``text`` uses one of ``names`` as whole words, in any spacing or punctuation.

    Stricter than :func:`names_entity`, for deciding whom a sentence is about: "GTA VI" does
    not name "GTA V", nor "instant" "Insta". A possessive or plural ending still counts.
    """
    lowered = (text or "").lower()
    for name in names:
        words = _WORD.findall(name.lower())
        if not words or len("".join(words)) < 2:
            continue
        joined = r"[\W_]*".join(re.escape(word) for word in words)
        if re.search(rf"(?<![a-z0-9]){joined}(?:'?s|es)?(?![a-z0-9])", lowered):
            return True
    return False


def names_entity(text: str, names: list[str], other_names: list[str]) -> bool | None:
    """Whether ``text`` refers to an entity by one of its names; None when code cannot tell.

    A name counts when its compact form appears, singular or plural. A two-character name
    counts only when written exactly as the name is, so an ordinary word is not mistaken for
    it. A word of the name that no other entity's names share also counts. When nothing
    matches but the text holds an acronym that could stand for the name, or a name is a
    single character, the answer is None rather than a guess.
    """
    pairs = [(name, compact(name)) for name in names if compact(name)]
    if not pairs or any(len(form) < 2 for _, form in pairs):
        return None
    haystack = compact(text)
    words = set(_WORD.findall(text or ""))
    for name, form in pairs:
        if len(form) >= 3 and _singular(form) in haystack:
            return True
        written = "".join(_WORD.findall(name))
        if len(form) == 2 and (written in words or f"{written}s" in words):
            return True
    shared = {_singular(token) for name in other_names for token in tokens(name)}
    distinctive = {
        _singular(token)
        for name, _ in pairs
        for token in tokens(name)
        if len(token) >= 4 and not token.isdigit()
    } - shared
    if distinctive & {_singular(token) for token in tokens(text)}:
        return True
    initials = {
        "".join(part[0] for part in parts).upper()
        for name, _ in pairs
        if len(parts := _WORD.findall(name)) >= 2
    }
    acronyms = _ACRONYM.findall(text or "")
    if any(initial in acronym for acronym in acronyms for initial in initials):
        return None
    return False


_IT = re.compile(r"\b(?:it|its|they|their)\b", re.IGNORECASE)
_LEADS_TO_IT = re.compile(
    r"(?:with|at|in|on|from|by|for|under|among|between|built|known|born|made|found|\w{3,}(?:ed|ing))"
    r"\b.*,\s*$",
    re.IGNORECASE | re.DOTALL,
)


def speaks_of_it(text: str) -> bool:
    """Whether a sentence says "it" of the page's subject, having named nothing else before.

    "With an estimated population of 54.2 million, it is the 26th-most populous country": yes, and
    "Designed by Skidmore, Owings & Merrill, it is the tallest building", whoever designed it.
    "Nairobi has 4.4 million people, and it is the capital": that is Nairobi.
    """
    found = _IT.search(text)
    if not found:
        return False
    before = text[: found.start()]
    first, *rest = before.split() or [""]
    plain = not tokens(first) and not any(word[:1].isupper() for word in rest)
    return plain or _LEADS_TO_IT.match(before) is not None


_PROPER_NAME = re.compile(r"(?<=\s)[A-Z][\w-]*(?:\s+[A-Z][\w-]*)*")


def name_put_for(question: str, subjects: list[str], others: list[str]) -> str | None:
    """The one name a planned question uses for a subject the plan only describes.

    Asked for the second largest planet and its moons, a plan lists "second largest planet" and
    asks "How many moons does Saturn have?". None where the question names a subject itself.
    """
    if any(compact(name) in compact(question) for name in subjects if compact(name)):
        return None
    known = {token for name in others for token in tokens(name)}
    names = {m[0] for m in _PROPER_NAME.finditer(question) if not known & set(tokens(m[0]))}
    return names.pop() if len(names) == 1 else None


#: What separates the items of a list, a tag cloud or a navigation trail.
_ITEM_BREAK = re.compile(r"\s*(?:[,;|\u2022\u00b7\u203a\u00bb\n]|\s[/>\u2013\u2014-]\s)\s*")
#: A label introducing a value, as metadata writes "Published: ..." or "Keywords: ...".
_LABEL = re.compile(r"(?:^|(?<=\s))[A-Z][A-Za-z]*(?:\s[A-Za-z]+){0,2}:(?=\s|$)")
_LINKING = frozenset({"and", "or", "nor", "but"})
#: A verb a sentence is built on. Names and titles write theirs with a capital, if at all.
_STATES = re.compile(r"\b(?:is|are|was|were|has|had|have|became|began|[a-z]{3,}ed)\b")


def is_propositional(text: str) -> bool:
    """Whether text states something about what it names, rather than only naming things.

    Structural, so it holds in any subject: keyword lists and tag clouds are runs of short
    items with no connecting clause, navigation trails and titles are strings of capitalised
    words without a sentence's end, and metadata is labels with short values. A sentence that
    enumerates ("symptoms include a, b and c") keeps its linking word and still passes.
    """
    value = normalize_ws(text)
    words = _WORD.findall(value)
    if len(words) < 3:
        return False
    items = [item for item in _ITEM_BREAK.split(value) if _WORD.search(item)]
    item_words = [_WORD.findall(item) for item in items]
    if len(items) >= 4 and max(map(len, item_words)) <= 4:
        linked = any(part[0].lower() in _LINKING for part in item_words[1:])
        if not linked:
            return False
    labels = _LABEL.findall(value)
    if len(labels) >= 2:
        values = [part for part in _LABEL.split(value) if _WORD.search(part)]
        # Metadata values are names, dates and identifiers; a clause has lowercase words.
        if not any(sum(word[0].islower() for word in _WORD.findall(part)) >= 2 for part in values):
            return False
    alphabetic = [word for word in words if word[0].isalpha()]
    if (
        len(alphabetic) >= 3
        and not re.search(r"[.!?:][\"')\]]*$", value)
        and sum(word[0].isupper() for word in alphabetic) >= 0.6 * len(alphabetic)
        and not (_STATES.search(value) and re.search(r"\d", value))
    ):
        return False
    return True


def grounding_form(text: str) -> str:
    """Whitespace- and typography-insensitive form used to prove an excerpt is verbatim."""
    value = unicodedata.normalize("NFKC", text or "")
    value = value.translate(
        {
            0x2018: "'",
            0x2019: "'",
            0x201C: '"',
            0x201D: '"',
            0x2013: "-",
            0x2014: "-",
            0x2212: "-",
            0x00A0: " ",
            0x2026: "...",
        }
    )
    return normalize_ws(value)


def is_grounded(excerpt: str, source_text: str, *, min_chars: int = 12) -> bool:
    candidate = grounding_form(excerpt)
    return len(candidate) >= min_chars and candidate in grounding_form(source_text)


def text_hash(text: str) -> str:
    return hashlib.sha1(normalize_ws(text).lower().encode("utf-8")).hexdigest()[:16]


def shingles(text: str, size: int = 5, cap: int = 4000) -> set[int]:
    words = tokens(text)
    found: set[int] = set()
    for index in range(max(0, len(words) - size + 1)):
        found.add(hash(" ".join(words[index : index + size])))
        if len(found) >= cap:
            break
    return found


def canonicalize_url(url: str) -> str | None:
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower().removeprefix("www.")
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
        ]
    )
    path = parsed.path.rstrip("/") or ""
    return urlunparse(("https", host, path, "", query, ""))


def host_of(url: str) -> str:
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def host_group(host: str) -> str:
    """Registrable-domain approximation using generic public-suffix conventions."""
    labels = [label for label in (host or "").lower().split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_LABELS:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


#: Words that say "no particular scope", so they narrow nothing and contradict nothing.
_SCOPE_WILDCARDS = frozenset(
    {"general", "generally", "global", "globally", "overall", "any", "all", "unspecified", "none"}
)


def scope_tokens(scope: str | None) -> set[str]:
    """The words that make a stated scope specific, plurals folded together."""
    return {_singular(token) for token in tokens(scope or "")} - _SCOPE_WILDCARDS


def scope_conflict(left: str | None, right: str | None) -> bool:
    """Whether two stated scopes describe different subjects rather than one narrowing the other.

    Generic by construction: scopes are compared as words, so a place, a population, a
    version, a period or a set of conditions are all handled alike. An unstated or merely
    generic scope contradicts nothing. Otherwise two scopes describe the same subject only
    when one contains the other ("Ferrindale" and "rural Ferrindale"); each having a word
    the other lacks makes them different subjects ("dry season trials" and "irrigated
    trials"), even when they share a common noun.
    """
    first, second = scope_tokens(left), scope_tokens(right)
    if not first or not second:
        return False
    return not (first <= second or second <= first)


#: A question whose answer is a figure or a date, in the words people ask it with: the whole
#: question, or one joined to another ("who painted it and when").
ASKS_FIGURE = re.compile(
    r"(?:^\W*|\band\s+|[,;?]\s*)(?:(?:about|at|by|in|on|since|for|from|to|until)\s+)?(?:"
    r"(?P<date>when|(?:what|which)\s+(?:year|date|day|month|century))"
    r"|how\s+(?:many|much|long|far|fast|tall|high|deep|wide|big|large|heavy|old|hot|cold"
    r"|often|soon)"
    r"|(?:what|which)\s+(?:is\s+|are\s+|was\s+|were\s+)?(?:the\s+)?(?:[a-z]+\s+){0,2}"
    r"(?:percentage|age|temperature|speed|(?:boiling|melting|freezing)\s+point|height|depth"
    r"|length|width|weight|mass|distance|size|area|population|price|cost|number|rate"
    r"|duration|lifespan|half-life)"
    r")\b(?!-)",
    re.IGNORECASE,
)

_CITED = re.compile(r"\[[^\]]*\]|\(\s*\d+(?:st|nd|rd|th)\s*\)|\u00b1\s*[\d.,]+")
_YEAR = re.compile(r"(?<![\d.,])(?:1\d{3}|20\d{2})(?![\d.,]*\d|\s*(?:%|\u00b0))\b")
_MEASURE = re.compile(
    r"(?<![\w.,])((?:\d{1,3}(?:[, ]\d{3})+|\d+)(?:\.\d+)?)(?![.,]?\d)"
    r"\s*([a-z\u00b5\u03bc\u00b0%][a-z\u00b0]*)?",
    re.IGNORECASE,
)
_UNITS = {
    form: unit
    for unit, forms in {
        "m": "metre metres meter meters",
        "km": "kilometre kilometres kilometer kilometers",
        "cm": "centimetre centimetres centimeter centimeters",
        "mi": "mile miles",
        "ft": "foot feet",
        "kg": "kilogram kilograms kilo kilos",
        "t": "tonne tonnes",
        "\u00b0c": "\u00b0c celsius",
        "%": "percent",
    }.items()
    for form in forms.split()
}
#: How far apart two measurements of one thing may lie and still be the same answer.
_SAME_MEASURE = 0.02


def named_years(text: str) -> set[int]:
    return {int(year) for year in _YEAR.findall(text)}


def _measures(text: str) -> dict[str, list[float]]:
    """The figures a passage gives, by unit; "" holds counts of three digits or more."""
    found: dict[str, list[float]] = defaultdict(list)
    for match in _MEASURE.finditer(_CITED.sub(" ", text)):
        value = float(re.sub(r"[, ]", "", match[1]))
        unit = (match[2] or "").lower()
        unit = _UNITS.get(unit, unit)
        if value >= 100 and not _YEAR.fullmatch(match[1].strip()):
            found[""].append(value)
        if unit and unit not in _STOPWORDS:
            found[unit].append(value)
    return found


_ASKS_WHO = re.compile(r"\W*(?:who|whom|whose|which)\b", re.IGNORECASE)
#: Words that turn a passage's first name into who it was not.
_NOT_THE_ONE = re.compile(
    r"\b(?:not|never|lost|loses?|loss|beaten|(?:defeated|won|made|written)\s+by|runners?-up"
    r"|contrary|however|although|though|despite|disput\w+|claim\w*|wrongly|falsely)\b",
    re.IGNORECASE,
)


#: A word that may be a name: with a capital, and no month.
_CAPITALISED = re.compile(
    r"\b(?!(?:January|February|March|April|May|June|July|August|September|October|November"
    r"|December)\b)[A-Z][\w-]+"
)


def _same_name(question: str, left: str, right: str) -> bool:
    """Whether two passages answer a who or which question with the same name.

    Seen live: "The reigning champion is Spain", "Champions | Spain" and "Spain won the final
    against Argentina" were named as disagreeing about who won the last World Cup. Each speaks
    first of the one it says did it, once the names the question gives are left out.
    """
    if not _ASKS_WHO.match(question) or any(map(_NOT_THE_ONE.search, (left, right))):
        return False
    asked, firsts = stem_set(question), []
    for text in (left, right):
        label, bar, value = text.rpartition("|")
        said = value if bar and "|" not in label else text
        names = (m[0] for m in _CAPITALISED.finditer(_CITED.sub(" ", said)))
        firsts.append(next((n for n in names if tokens(n) and stem(n.lower()) not in asked), None))
    return firsts[0] is not None and firsts[0] == firsts[1]


def far_apart(left: str, right: str) -> bool:
    """Whether every count one passage gives is more than ten times every one of the other's."""
    first, second = (_measures(text).get("", []) for text in (left, right))
    if not first or not second:
        return False
    return min(first) > 10 * max(second) or min(second) > 10 * max(first)


def same_answer(question: str, left: str, right: str) -> bool:
    """Whether two passages give the same figure or year to a question that asks for one.

    A small model asked for disagreements also names passages that agree. Seen on record:
    "founded in 1088" against "established in AD 1088", and 384,399 km against 384,784 km, each
    of which turned a right answer into "sources disagree". Two passages say the same when all
    the figures one gives are among the other's; what only one of them adds is no disagreement.
    """
    if compact(left) == compact(right):
        return True
    asks = ASKS_FIGURE.search(question)
    if asks is None:
        return _same_name(question, left, right)
    if asks["date"]:
        years = sorted((set(_YEAR.findall(left)), set(_YEAR.findall(right))), key=len)
        return bool(years[0]) and years[0] <= years[1]
    first, second = _measures(left), _measures(right)
    units = [unit for unit in first if unit and unit in second]
    if not units:
        units, slack = [""], 0.0
    else:
        slack = _SAME_MEASURE
    for unit in units:
        few, many = sorted((first.get(unit, []), second.get(unit, [])), key=len)
        if not few or not all(any(abs(a - b) <= slack * max(a, b) for b in many) for a in few):
            return False
    return True


#: What follows a page's own title: its site, a subtitle, or which of several things is meant.
TITLE_REST = re.compile(r"\s+[-\u2013\u2014|\u00b7]\s.*|\s*[:(|].*", re.DOTALL)


ASKS_LATEST = re.compile(r"\b(?:last|latest|newest|most\s+recent(?:ly)?)\b", re.IGNORECASE)
#: How a page or a fact speaks of an event that has not been held.
TO_COME = re.compile(r"\b(?:will|upcoming|scheduled|to\s+be\s+(?:held|played))\b", re.IGNORECASE)
_ROMAN = re.compile(r"(?=[IVXL])(XC|XL|L?X{0,3})(IX|IV|V?I{0,3})")


def edition(title: str, names: list[str]) -> tuple[str, int] | None:
    """Which edition of a subject a page is about: ("year", 2022) for "2022 FIFA World Cup"."""
    words = re.findall(r"[\w-]+", TITLE_REST.sub("", title))
    for name in names:
        rest = [word for word in words if compact(word) not in {compact(w) for w in name.split()}]
        if len(rest) != 1 or len(rest) + len(name.split()) != len(words):
            continue
        if number := re.fullmatch(r"(\d{1,4})(?:st|nd|rd|th)?", rest[0]):
            return ("year" if named_years(rest[0]) else "number"), int(number[1])
        if roman := _ROMAN.fullmatch(rest[0]):
            values = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
            digits = [values[letter] for letter in roman[0]]
            follow = [*digits[1:], 0]
            return "number", sum(-d if d < n else d for d, n in zip(digits, follow, strict=True))
    return None


def newest_editions(titles: dict[str, str], names: list[str], year: int | None) -> list[str]:
    """The keys of the pages on the two newest editions of a subject, the newest first.

    Two, for the newest may not have been held yet. One of a later year than ``year`` has not.
    """
    found = {key: at for key, title in titles.items() if (at := edition(title, names))}
    held = {k: at for k, at in found.items() if at[0] != "year" or not year or at[1] <= year}
    kinds = ("year", "number")
    newest = [sorted({at for at in held.values() if at[0] == kind})[-2:] for kind in kinds]
    return sorted(
        (key for key, at in held.items() if any(at in kept for kept in newest)),
        key=lambda key: -held[key][1],
    )


def parse_number(value: str | None) -> float | None:
    if not value:
        return None
    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", value)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date_parser.parse(value, fuzzy=False).date()
    except (ValueError, OverflowError, TypeError):
        return None
