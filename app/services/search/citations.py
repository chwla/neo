from __future__ import annotations

import re
from collections.abc import Callable

from pydantic import BaseModel, Field

from app.services.source_citations import SourceCitation

#: One marker, or a group such as [1, 2] -- models write both, and the rest of
#: the chat pipeline already reads groups (``_referenced_citation_indices``).
_MARKER = re.compile(r"\[(?P<group>\d+(?:\s*,\s*\d+)*)]")
_SOURCES_HEADER = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s*)?(?:sources?|references?)\s*:",
    re.IGNORECASE,
)
_INLINE_SOURCES_HEADER = re.compile(
    r"\s*\[\s*(?:sources?|references?)\s*:",
    re.IGNORECASE,
)
#: Code in an answer: fenced, also when the answer stops inside it, or inline.
_CODE = re.compile(
    r"^[ \t]*(?:(?:[-*+>]|\d+[.)])[ \t]+)*(?P<fence>`{3,}|~{3,})"
    r"[\s\S]*?(?:^[ \t>]*(?P=fence)[`~]*[ \t]*$|\Z)|`[^`\n]+`",
    re.MULTILINE,
)


def keep_code(text: str, edit: Callable[[str], str]) -> str:
    """``edit`` the prose of an answer and leave the code in it exactly as it was written.

    ``[0]`` in code is an index, not a citation, and its spacing carries meaning.
    """

    if "\0" in text:  # The code is already set aside.
        return edit(text)
    kept: list[str] = []

    def set_aside(match: re.Match) -> str:
        kept.append(match.group(0))
        return f"\0{len(kept) - 1}\0"

    edited = edit(_CODE.sub(set_aside, text))
    return re.sub(r"\0(\d+)\0", lambda match: kept[int(match.group(1))], edited)


def close_gaps(text: str) -> str:
    """Single spaces between words. Indentation stays: it is what nests a list."""

    return re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", text)


class CitationValidationResult(BaseModel):
    answer: str
    valid: bool
    used_indices: list[int] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


def strip_generated_sources_block(answer: str) -> str:
    """Remove only model-generated source/reference blocks.

    The backend appends its own verified source list after validation.
    """

    cut = len(answer)
    for pattern in (_SOURCES_HEADER, _INLINE_SOURCES_HEADER):
        match = pattern.search(answer)
        if match is not None:
            cut = min(cut, match.start())
    return answer[:cut].rstrip()


def validate_citation_markers(
    answer: str,
    citations: list[SourceCitation],
    *,
    supported_indices: set[int] | None = None,
    require_marker: bool = True,
) -> CitationValidationResult:
    cleaned = strip_generated_sources_block(answer)
    markers = list(_MARKER.finditer(cleaned))
    used = list(
        dict.fromkeys(
            int(number)
            for marker in markers
            for number in re.findall(r"\d+", marker.group("group"))
        )
    )
    available = {citation.index for citation in citations if citation.fetched}
    supported = available if supported_indices is None else available & supported_indices
    errors: list[str] = []

    if require_marker and citations and not used:
        errors.append("The answer has no verified citation markers.")
    unknown = sorted(set(used) - available)
    if unknown:
        errors.append(f"Unknown citation indices: {unknown}.")
    unsupported = sorted(set(used) - supported)
    if unsupported:
        errors.append(f"Unsupported citation indices: {unsupported}.")
    for marker in markers:
        prefix = cleaned[max(0, marker.start() - 120) : marker.start()]
        # A marker belongs to the text before it. Anything that can end a claim
        # counts -- a word, a closing bracket or quote, markdown emphasis, or
        # another marker ("[1][2]") -- so only a marker with no claim before it
        # (the start of the answer, or after an opening bracket) is orphaned.
        if not re.search(r"[^\s(\[](?:[.!?,;:]|\s)*$", prefix):
            errors.append(f"Orphaned citation marker: [{marker.group('group')}].")
            break
    return CitationValidationResult(
        answer=cleaned,
        valid=not errors,
        used_indices=used,
        errors=errors,
    )


#: A run of this many consecutive words found verbatim in a source is worth flagging.
_VERBATIM_RUN = 8
_QUOTED_SPAN = re.compile(r"[\"“]([^\"”]{12,300})[\"”]")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


class CitationAudit(BaseModel):
    """What the structural citation check found, and the answer with any fix applied.

    Only structural faults change the answer: a marker that no shown source has, a source
    whose identity differs between the citation list and the passages shown (a pipeline
    fault, so its markers are removed rather than trusted), and markers written against an
    earlier evidence pack, which are carried over by source identity. Text overlap never
    changes a citation: two sources can share a long phrase and state different claims, so
    overlap only marks a sentence for review.
    """

    body: str
    unknown: list[int] = Field(default_factory=list)
    mismatched: list[int] = Field(default_factory=list)
    translated: dict[int, int] = Field(default_factory=dict)
    stripped: list[int] = Field(default_factory=list)
    incomplete_cited: list[int] = Field(default_factory=list)
    suspicious: list[dict[str, object]] = Field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.unknown or self.mismatched or self.translated or self.stripped)

    def summary(self) -> dict[str, object]:
        return {
            "unknown": self.unknown,
            "mismatched": self.mismatched,
            "translated": {str(k): v for k, v in self.translated.items()},
            "stripped": self.stripped,
            "incomplete_cited": self.incomplete_cited,
            "suspicious": self.suspicious,
        }


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (text or "").lower())).strip()


def audit_citations(
    body: str,
    citations: list[SourceCitation],
    chunks: list,
    *,
    generated_with: list[SourceCitation] | None = None,
) -> CitationAudit:
    """Check every marker in ``body`` against the sources it can refer to.

    ``citations`` and ``chunks`` are the evidence the answer is being validated against.
    ``generated_with`` is the citation list of the pack the answer was written from, when
    that differs: markers are then mapped through each source's identity to its number in
    the current list, and a marker whose source is not in the current list is removed.
    """

    current = {citation.index: citation for citation in citations}
    passage_ids: dict[int, set[str]] = {}
    for chunk in chunks:
        if getattr(chunk, "source_id", None):
            passage_ids.setdefault(int(chunk.source_index), set()).add(chunk.source_id)
    mismatched = sorted(
        index
        for index, citation in current.items()
        if citation.source_id
        and passage_ids.get(index)
        and citation.source_id not in passage_ids[index]
    )
    by_identity = {
        citation.source_id: citation.index for citation in citations if citation.source_id
    }
    translation: dict[int, int | None] = {}
    if generated_with is not None:
        for earlier in generated_with:
            target = by_identity.get(earlier.source_id) if earlier.source_id else None
            if target != earlier.index:
                translation[earlier.index] = target

    unknown: list[int] = []
    stripped: list[int] = []
    translated: dict[int, int] = {}

    def rewrite(match: re.Match) -> str:
        kept: list[int] = []
        for number in (int(n) for n in re.findall(r"\d+", match.group("group"))):
            if number in translation:
                target = translation[number]
                if target is None:
                    stripped.append(number)
                    continue
                translated[number] = target
                number = target
            if number not in current:
                unknown.append(number)
                continue
            if number in mismatched:
                stripped.append(number)
                continue
            if number not in kept:
                kept.append(number)
        return f"[{', '.join(str(n) for n in kept)}]" if kept else ""

    cleaned = _MARKER.sub(rewrite, body)
    if cleaned != body:
        cleaned = close_gaps(re.sub(r"(?<=\S)[ \t]+([.,;:!?])(?=\s|$)", r"\1", cleaned))

    passages: dict[int, str] = {}
    for chunk in chunks:
        index = int(chunk.source_index)
        passages[index] = f"{passages.get(index, '')} {_norm(getattr(chunk, 'text', ''))}"
    incomplete = sorted(
        {
            int(n)
            for group in _MARKER.findall(cleaned)
            for n in re.findall(r"\d+", group)
            if int(n) in current and current[int(n)].incomplete
        }
    )
    suspicious: list[dict[str, object]] = []
    for sentence in _SENTENCE_SPLIT.split(cleaned):
        cited = {int(n) for group in _MARKER.findall(sentence) for n in re.findall(r"\d+", group)}
        if not cited:
            continue
        spans = [_norm(span) for span in _QUOTED_SPAN.findall(sentence)]
        words = _norm(_MARKER.sub("", sentence)).split()
        spans.extend(
            " ".join(words[i : i + _VERBATIM_RUN])
            for i in range(0, max(0, len(words) - _VERBATIM_RUN + 1))
        )
        for span in spans:
            if not span:
                continue
            holders = sorted(index for index, text in passages.items() if span in text)
            if holders and not set(holders) & cited:
                suspicious.append(
                    {"sentence": sentence[:240], "cited": sorted(cited), "also_in": holders}
                )
                break
    return CitationAudit(
        body=cleaned,
        unknown=sorted(set(unknown)),
        mismatched=mismatched,
        translated=translated,
        stripped=sorted(set(stripped)),
        incomplete_cited=incomplete,
        suspicious=suspicious,
    )


# ----------------------------------------------------------------------- sources as bullets
#
# A small model often answers in one sentence and then lists the pages it used: "- Smithsonian
# Magazine (www.smithsonianmag.com) [4]". Neo writes that list itself, so the numbers go to the
# sentence and the bullets go away.

_BULLET_LINE = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+(?P<said>.*\S)\s*$")
_ENOUGH_OF_A_TITLE = 4


def _names_only_a_page(said: str, above: set[str], pages: dict[int, SourceCitation]) -> bool:
    cited = [int(n) for group in _MARKER.findall(said) for n in group.split(",")]
    if not cited or any(n not in pages for n in cited):
        return False
    words = set(_norm(re.sub(r"\([^()]*\)", " ", _MARKER.sub(" ", said))).split())
    if words <= above:
        return True  # "- Mount Elbrus [1]", under the sentence that says so
    for page in (pages[n] for n in cited):
        host = re.sub(r"^https?://(?:www\.)?|/.*$", "", page.url)
        if len(words) <= 8 and host and f"({host})" in said.replace("(www.", "("):
            return True
        title = set(_norm(page.title).split())
        if words <= title and len(words) >= max(_ENOUGH_OF_A_TITLE, 0.6 * len(title)):
            return True
    return False


#: "- [3] does not provide advice on treating a fever.", "indianagri.com does not mention rice.":
#: tells of a page that was no help, and not of what was asked.
_NO_HELP = re.compile(
    r"^\s*(?:(?:[-*\u2022]|\d{1,2}[.)])\s+)?(?:\*\*)?(?:however, |but )?"
    r"(?:(?:source )?\[\d+(?:\s*,\s*\d+)*\]|source \d+|(?:www\.)?[\w-]+(?:\.[\w-]+)*\.[a-z]{2,6})"
    r"(?:\*\*)?:?(?:\s*(?:\[\d+\]|\([^()\n]{0,80}\)))?\s+(?:also |only )?"
    r"(?:does|do|did)(?:\s+not|n't)\s+(?:\w+\s+)?(?:provide|contain|mention|offer|include|address|give|discuss|specify|say|state|"
    r"answer|cover)\b",
    re.I,
)


_NOTHING_THERE = re.compile(
    r"\bno (?:mention|information|details?|data|advice|evidence)\b|"
    r"\b(?:does|do|did)(?:\s+not|n't)\s+(?:\w+\s+)?(?:provide|contain|mention|offer|"
    r"include|address|discuss|specify|cover)\b", re.I,
)


def tells_of_the_wrong_pages(body: str) -> bool:
    """Whether an answer mostly goes through pages that hold nothing: cats and army rations, for
    somebody who asks about the rice from yesterday."""

    said = [part for part in re.split(r"(?<=[.!?\]])\s+|\n+", body[:6000]) if len(part) > 20]
    empty = sum(1 for part in said if _NOTHING_THERE.search(part[:400]))
    return empty >= 2 and empty * 3 >= len(said)


def without_page_talk(body: str) -> str:
    """``body`` without the sentences that only say that one page does not help."""

    kept = []
    for line in body.split("\n"):
        parts = _SENTENCE_PARTS.split(line) if "not" in line or "n't" in line else [line]
        left = "".join(
            "" if n % 2 == 0 and _NO_HELP.match(part[:400]) else part
            for n, part in enumerate(parts)
        )
        if left == line or not re.fullmatch(r"[\s*\u2022-]*(?:\d{1,2}[.)])?\s*", left):
            kept.append(left if left == line else left.rstrip())
    said = "\n".join(kept)
    return said if said.strip() else body


def fold_listed_sources(
    body: str, citations: list[SourceCitation], sources: dict[int, str]
) -> str:
    """``body`` without bullets that only name a page. A list that says something stays."""

    pages = {citation.index: citation for citation in citations}
    lines = body.split("\n")
    kept: list[str] = []
    at = 0
    while at < len(lines):
        end, run = at, []
        while end < len(lines) and (found := _BULLET_LINE.match(lines[end])) is not None:
            run.append(found["said"])
            end += 1
        above = next((n for n in range(len(kept) - 1, -1, -1) if kept[n].strip()), None)
        text = kept[above].rstrip() if above is not None else ""
        if not run or not text or text.endswith(":") or text.lstrip().startswith(("#", "|")) or (
            _BULLET_LINE.match(text)
        ) or not all(_names_only_a_page(said, set(_norm(text).split()), pages) for said in run):
            kept.extend(lines[at : max(end, at + 1)])
            at = max(end, at + 1)
            continue
        if not _MARKER.search(text):
            cited = [int(n) for said in run for group in _MARKER.findall(said)
                     for n in group.split(",")]
            last = re.split(r"(?<=[.!?])\s+", text)[-1]
            figures = {value for value in _values(last) if value > _SMALLEST_FIGURE}
            names = {start for name in sentence_anchors(last).hard for start in _name_starts(name)}
            holds = [n for n in dict.fromkeys(cited) if (
                figures & _values(sources.get(n, "")) if figures
                else names & _name_starts(sources.get(n, ""))
            )]  # fmt: skip
            marker = ", ".join(str(n) for n in sorted((holds or cited[:1])[:2]))
            head, tail = _TRAILING.match(text).groups()
            kept[above] = f"{head.rstrip()} [{marker}]{tail}"
        at = end
    return "\n".join(kept)


# ------------------------------------------------------------------------------ figures
#
# A model can write "[1]" after a figure that stands in none of the pages it was shown. The
# marker makes an invented number look checked, so it goes when most figures of its sentence are
# not in what the model read. Half of them may be worked out, such as miles beside kilometres. A
# year alone holds nothing up where the sentence has other figures. The same goes for a name.

_FIGURE = re.compile(
    r"(?<![\w.,])(\d[\d.,\u00a0\u202f']*\d|\d)(?:\s?(k|m|bn|mio|mrd|lakhs?|crores?|hundred|thousand|"
    r"tausend|mil|millones|million(?:en|s)?|milli?ard(?:e|en|s)?|billion(?:s)?|trillion(?:s)?)\b)?",
    re.I,
)
_TIMES = {
    "k": 1e3, "m": 1e6, "bn": 1e9, "mio": 1e6, "mrd": 1e9, "lakh": 1e5, "crore": 1e7,
    "hundred": 1e2, "thousand": 1e3, "tausend": 1e3, "mil": 1e3, "million": 1e6,
    "millones": 1e6, "millionen": 1e6, "milliard": 1e9, "miliard": 1e9, "billion": 1e9,
    "trillion": 1e12,
}  # fmt: skip
_CLOCK = re.compile(
    r"\b\d{1,2}[:.]\d\d\s?(?:[ap]\.?m\b\.?|uhr|h)|\b\d{1,2}:\d\d\b|\b\d{1,2}\s?[ap]\.?m\b", re.I
)
_ROUGHLY = re.compile(
    r"\b(?:about|around|approximately|approx|roughly|nearly|almost|over|under|more than|less than|"
    r"up to|some|etwa|rund|circa|ca|environ|unos|cerca)\b|~", re.I,
)
#: Smaller ones are counts ("3 kinds"), which a page writes as words or not at all.
_SMALLEST_FIGURE = 12


def _values(text: str) -> set[float]:
    """Every value that the figures in a text can stand for: "1.973" is two numbers."""

    found: set[float] = set()
    for digits, word in _FIGURE.findall(text):
        plain = re.sub(r"[\u00a0\u202f']", "", digits)
        if len(plain) > 25:  # no figure anybody would check
            continue
        readings = {re.sub(r"[.,]", "", plain)}
        if re.fullmatch(r"[\d.,]*\d[.,]\d{1,2}|\d{1,3}[.,]\d+", plain):
            whole, part = re.split(r"[.,](?=\d+$)", plain)
            readings.add(f"{re.sub(r'[.,]', '', whole) or 0}.{part}")
            if re.search(r"[.,]\d{1,2}$", plain):  # never a mark between thousands
                readings.discard(re.sub(r"[.,]", "", plain))
        word = word.lower()
        times = _TIMES.get(word) or _TIMES.get(word.rstrip("s"), 1)
        found |= {float(reading) * times for reading in readings}
        if word in {"m", "k", "mil"}:  # also metres
            found |= {float(reading) for reading in readings}
    return found


#: "The Spanish team" is no name to look for where the page says Spain.
_OF_A_LAND = re.compile(r"(?:ish|ese|[aei]an|[cm]an|ench|utch|iss|reek|[aeq]i)s?$")


def _in_english(text: str) -> bool:
    words = _norm(text[:20_000]).split()
    return 7 * sum(word in _COMMON for word in words) >= len(words) > 0


def _name_starts(text: str) -> set[str]:
    """How its words begin: "Argentina" and "Argentinian" begin alike."""

    return {word[:5] for word in _norm(text).split() if len(word) > 2}


#: "She is 41 years old", and in the other languages of most questions. "$25" is no age, though
#: a page on a museum from 2002 holds the year for it.
_OF_AGE = re.compile(
    r"\b(?:aged?|old|turn(?:s|ed|ing)|birthday|alt|jahre|ans|a\u00f1os|anni|anos|jaar|saal|umar)\b|"
    r"\b\d{1,3}-year|\u0938\u093e\u0932|\u0909\u092e\u094d\u0930", re.I,
)


def without_invented_figures(
    body: str,
    evidence: str,
    *,
    asked: str = "",
    year: int | None = None,
    sources: dict[int, str] | None = None,
) -> tuple[str, int]:
    """``body`` with the markers taken off sentences whose figures no source holds, and how many.

    A sentence without figures is held to its names: "won by Argentina [1]". With ``sources``, a
    marker that stands for the wrong page is moved to the one that holds what is said.
    """

    shown = _values(evidence)
    given = _values(asked)
    pages = {n: (_values(text), _name_starts(text)) for n, text in (sources or {}).items()}
    # Names are written another way in another language, and German gives every noun a capital.
    by_name = all(_in_english(text) for text in (body, *(sources or {0: evidence}).values()))
    names_shown = _name_starts(evidence) if by_name else set()
    names_asked = _name_starts(asked)
    dropped = 0

    def is_year(value: float) -> bool:
        return value == int(value) and 1800 <= value <= 2100

    def held(value: float, leeway: float, among: set[float], of_age: bool) -> bool:
        if value in among:
            return True
        if of_age and year and 0 < value < 130 and {year - value, year - value - 1} & among:
            return True  # an age, where the page has the year of birth
        if is_year(value):
            return False  # the one or another, never nearly
        return any(abs(value - other) <= leeway * value for other in among)

    def sentence(part: str) -> str:
        nonlocal dropped
        cited = [int(n) for group in _MARKER.findall(part) for n in group.split(",")]
        if not cited:
            return part
        said = _CLOCK.sub(" ", _MARKER.sub(" ", re.sub(r"^\s*\d+[.)]\s", "", part)))
        figures = {
            value for value in _values(said) - given
            if value > _SMALLEST_FIGURE or value != int(value)
        }  # fmt: skip
        leeway = 0.1 if _ROUGHLY.search(said) else 0.01
        of_age = _OF_AGE.search(f"{said} {asked}") is not None
        figures = {value for value in figures if not is_year(value)} or figures
        names: set[str] = set()
        if not figures and by_name:
            plain = re.sub(r"[*_#>\[\]()]|^\s*[-+]\s", " ", said)
            named = [name for name in sentence_anchors(plain).hard if not name[:1].isdigit()]
            named = [word for name in named for word in name.split() if not _OF_A_LAND.search(word)]
            names = _name_starts(" ".join(named)) - names_asked

        def held_in(values: set[float], starts: set[str]) -> bool:
            if figures:
                found = sum(held(value, leeway, values, of_age) for value in figures)
                return 2 * found >= len(figures)
            return bool(names & starts)

        if not figures and not names:
            return part
        if not held_in(shown, names_shown):
            dropped += 1
            return re.sub(rf"[ \t]*{_MARKER.pattern}", "", part)
        if any(n not in pages or held_in(*pages[n]) for n in cited):
            return part
        right = next((n for n, page in pages.items() if held_in(*page)), None)
        if right is None:
            return part
        first = _MARKER.search(part)
        rest = re.sub(rf"[ \t]*{_MARKER.pattern}", "", part[first.end() :])
        return f"{part[: first.start()]}[{right}]{rest}"

    # A marker may follow the full stop that it belongs to: "... a day. [1]".
    parts = re.split(r"((?<=[.!?])\s+(?!\[\d)|(?<=\])\s+(?=[A-Z])|\n+)", body)
    edited = "".join(part if n % 2 else sentence(part) for n, part in enumerate(parts))
    return (edited.rstrip() if dropped else edited), dropped


# --------------------------------------------------------------------------- attachment
#
# A small model often answers correctly from the evidence and leaves out the [n]
# markers. Asking it to rewrite the whole answer with markers costs a full
# generation and, in the chats measured, rarely produced valid ones. Most of the
# time the tie between a sentence and its source can be checked in the text
# itself: the specific things a sentence asserts (its numbers, names and quoted
# words) either appear in a source's fetched passages or they do not.
#
# A marker is only ever placed where the source holds every specific thing the
# sentence names. A sentence that names nothing specific stays unmarked: there
# is nothing to check it against, and an unchecked marker would claim support
# that was never verified.

#: Words too common to tell one source from another. Only used to keep phrase
#: anchors meaningful; never to decide what a sentence asserts.
_COMMON = frozenset(
    "a an the and or but nor so yet of to in on at by for with from as into onto over under "
    "about after before between during through than then this that these those it its is are "
    "was were be been being has have had do does did will would can could may might must "
    "shall should not no he she they them his her their its we you i our your which who whom "
    "whose what when where why how all any each more most other some such only own same very "
    "also just there here up out if while because until".split()
)
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")
_CAPITALISED = re.compile(r"[A-Z][\w'’-]*")
_NAME_JOINERS = frozenset({"of", "de", "da", "del", "la", "le", "von", "van", "der", "and", "&"})
_LINE_SPLIT = re.compile(r"(\n)")
_SENTENCE_PARTS = re.compile(r"(?<=[.!?])(\s+)")
_TRAILING = re.compile(r"(?s)^(.*?)(\s*[.!?…:;]+[\"”’')*_]*\s*|\s*)$")
_FENCE = re.compile(r"^\s*(```|~~~)")

#: The share of sentences naming something specific that must end up with a
#: verified marker for an attached answer to stand in for a rewrite.
MIN_ATTACHED_COVERAGE = 0.6
#: Most sources a single sentence is attributed to.
MAX_SOURCES_PER_SENTENCE = 2


class Anchors(BaseModel):
    """What a sentence asserts that a source can be checked for."""

    hard: list[str] = Field(default_factory=list)  # numbers, names, quoted words
    phrases: list[str] = Field(default_factory=list)  # three-word runs, optional support


class MarkerAttachment(BaseModel):
    """An answer with markers placed only where the sources were checked to hold them."""

    body: str
    attached: dict[int, list[int]] = Field(default_factory=dict)
    #: Sentences naming something specific (a number, a name, a quote): the
    #: claims a reader most needs a source for.
    factual: list[int] = Field(default_factory=list)

    @property
    def covered(self) -> int:
        return len(set(self.attached) & set(self.factual))

    @property
    def coverage(self) -> float:
        return self.covered / len(self.factual) if self.factual else 0.0

    @property
    def acceptable(self) -> bool:
        return bool(self.attached) and self.coverage >= MIN_ATTACHED_COVERAGE

    def summary(self) -> dict[str, object]:
        return {"factual": len(self.factual), "covered": self.covered,
                "attached": len(self.attached), "coverage": round(self.coverage, 3)}


def _contains(text: str, anchor: str) -> bool:
    return f" {anchor} " in text


def sentence_anchors(sentence: str, *, first_word_is_start: bool = True) -> Anchors:
    """The checkable specifics of one sentence, normalised like source passages."""

    plain = _MARKER.sub("", sentence)
    hard: list[str] = []
    for match in _QUOTED_SPAN.finditer(plain):
        hard.append(_norm(match.group(1)))
    for match in _NUMBER.finditer(plain):
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) >= 2 or "." in match.group(0):
            hard.append(_norm(match.group(0)))
    words = re.findall(r"\w[\w'’&-]*", plain)
    run: list[str] = []
    runs: list[tuple[int, list[str]]] = []
    start = 0
    for position, word in enumerate(words + [""]):
        capitalised = bool(_CAPITALISED.fullmatch(word)) and not word.isupper() or (
            word.isupper() and len(word) > 1 and word.isalpha()
        )
        if capitalised or (run and word.lower() in _NAME_JOINERS):
            if not run:
                start = position
            run.append(word)
            continue
        while run and run[-1].lower() in _NAME_JOINERS:
            run.pop()
        if run:
            runs.append((start, run))
        run = []
    for begin, name in runs:
        while name and name[0].lower() in _COMMON:
            name, begin = name[1:], begin + 1
        if not name or (
            len(name) == 1 and begin == 0 and first_word_is_start and not name[0].isupper()
        ):
            continue  # a capital that only marks the start of a sentence (acronyms stay)
        hard.append(_norm(" ".join(name)))
    tokens = _norm(plain).split()
    phrases = [
        " ".join(tokens[i : i + 3])
        for i in range(max(0, len(tokens) - 2))
        if sum(token in _COMMON for token in tokens[i : i + 3]) <= 1
        and not all(token.isdigit() for token in tokens[i : i + 3])
    ]
    unique = list(dict.fromkeys(anchor for anchor in hard if anchor))
    return Anchors(hard=unique, phrases=list(dict.fromkeys(phrases)))


def _support(anchors: Anchors, text: str) -> int:
    """How many anchors ``text`` holds, or -1 when it lacks any specific one."""

    if any(not _contains(text, anchor) for anchor in anchors.hard):
        return -1
    return len(anchors.hard) + sum(_contains(text, phrase) for phrase in anchors.phrases)


def _units(body: str) -> list[tuple[int, int, str]]:
    """Each markable sentence as (line, part, text), in reading order.

    Headings, table rows and fenced code are never marked: a heading asserts
    nothing, and a marker inside a table cell or code changes what it shows.
    """

    lines = body.split("\n")
    units: list[tuple[int, int, str]] = []
    fenced = False
    for line_no, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        stripped = line.strip()
        if fenced or not stripped or stripped.startswith(("#", "|")):
            continue
        for part_no, part in enumerate(_SENTENCE_PARTS.split(line)):
            if part_no % 2 == 0 and part.strip():
                units.append((line_no, part_no, part))
    return units


def citable_sentences(body: str) -> list[str]:
    """The sentences ``attach_supported_markers`` numbers from 1, for a mapping request."""

    return [" ".join(text.split()) for _, _, text in _units(_MARKER.sub("", body))]


def _passages(citations: list[SourceCitation], chunks: list) -> dict[int, str]:
    allowed = {citation.index: citation for citation in citations}
    identities: dict[int, set[str]] = {}
    texts: dict[int, str] = {}
    for chunk in chunks:
        index = int(getattr(chunk, "source_index", 0) or 0)
        if index not in allowed:
            continue
        if getattr(chunk, "source_id", None):
            identities.setdefault(index, set()).add(chunk.source_id)
        texts[index] = f"{texts.get(index, '')} {_norm(getattr(chunk, 'text', ''))}"
    # A source whose identity differs from the passages shown is a pipeline fault
    # (see ``audit_citations``): nothing is attributed to it.
    return {
        index: f" {text} "
        for index, text in texts.items()
        if not (
            allowed[index].source_id
            and identities.get(index)
            and allowed[index].source_id not in identities[index]
        )
    }


def attach_supported_markers(
    body: str,
    citations: list[SourceCitation],
    chunks: list,
    *,
    proposed: dict[int, list[int]] | None = None,
) -> MarkerAttachment:
    """Place [n] markers where a source's own text holds what the sentence asserts.

    Unprompted, a source is attached when it holds every number, name and quote
    in the sentence and at least two anchors in all, so one shared year or one
    common name is never enough on its own. ``proposed`` (sentence number, from
    1, to source numbers) is a model's own mapping: a proposed source is
    accepted on one anchor, since the model has already judged it relevant, but
    it must still hold every specific thing the sentence names. A proposal for a
    sentence that names nothing checkable is refused.
    """

    clean = _MARKER.sub("", body)
    passages = _passages(citations, chunks)
    lines = clean.split("\n")
    parts_by_line: dict[int, list[str]] = {}
    attached: dict[int, list[int]] = {}
    factual: list[int] = []
    for number, (line_no, part_no, text) in enumerate(_units(clean), start=1):
        anchors = sentence_anchors(text)
        if anchors.hard:
            factual.append(number)
        scores = {index: _support(anchors, passage) for index, passage in passages.items()}
        chosen = {index for index, score in scores.items() if score >= 2}
        for index in (proposed or {}).get(number, []):
            if scores.get(index, -1) >= 1:
                chosen.add(index)
        if not chosen or not (anchors.hard or anchors.phrases):
            continue
        best = sorted(chosen, key=lambda index: (-scores[index], index))
        sources = sorted(best[:MAX_SOURCES_PER_SENTENCE])
        attached[number] = sources
        parts = parts_by_line.setdefault(line_no, _SENTENCE_PARTS.split(lines[line_no]))
        match = _TRAILING.match(parts[part_no])
        head, tail = (match.group(1), match.group(2)) if match else (parts[part_no], "")
        parts[part_no] = f"{head.rstrip()} [{', '.join(str(s) for s in sources)}]{tail}"
    for line_no, parts in parts_by_line.items():
        lines[line_no] = "".join(parts)
    return MarkerAttachment(body="\n".join(lines), attached=attached, factual=factual)
