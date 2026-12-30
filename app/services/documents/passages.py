"""Which parts of a document a question is about.

A long document does not fit in front of an AI, least of all a small one on a slow computer. So
only what fits the question goes along, each part with its page, and the answer can say where
it is from. Ranking is by words, as a search engine does it (BM25), and by nothing that needs a
model: it takes a few milliseconds for a book.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

#: A passage: long enough to stand for itself, short enough that several fit.
PASSAGE_CHARS = 900

_PART = re.compile(r"^\[((?:Page|Slide|Sheet) [^\]\n]{1,80})\]$", re.M)
_WORD = re.compile(r"[^\W_]+(?:[.,:/-]\d+)*", re.UNICODE)
#: Words that say nothing about the subject of a question.
COMMON = frozenset(
    (
        "much many often far a about all an and any are as at be been but by can could did do does "
        "for from give had has have he her his how i if in into is it its me more my no not of on "
        "one or our out please she should so some tell than that the their them then there these "
        "they this those to up us was we were what when where which who whom whose why will with "
        "would you your say says said document file page pages pdf text attached show find explain "
        "mean means"
    ).split()
)


@dataclass(frozen=True)
class Passage:
    at: int
    #: "Page 4", "Slide 2", or nothing where the document has no such parts.
    part: str
    text: str


def words(text: str) -> list[str]:
    """Words to compare: without accents and capitals, and without the commonest endings."""

    plain = unicodedata.normalize("NFKD", text).casefold()
    plain = "".join(letter for letter in plain if not unicodedata.combining(letter))
    return [_stem(word) for word in _WORD.findall(plain)]


def own_words(text: str) -> list[str]:
    """The words that say what it is about. Not the "s" of "what's"."""

    return [word for word in words(text)
            if word not in COMMON and (len(word) > 1 or word.isdigit())]


def _stem(word: str) -> str:
    if len(word) > 4 and word.isascii() and word.isalpha():
        for ending, instead in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                return word[: -len(ending)] + instead
    return word


def split(text: str) -> list[Passage]:
    found: list[Passage] = []
    begins = [(match.start(), match.end(), match[1]) for match in _PART.finditer(text)]
    if not begins or begins[0][0] > 0:
        begins.insert(0, (0, 0, ""))
    for index, (_, start, name) in enumerate(begins):
        end = begins[index + 1][0] if index + 1 < len(begins) else len(text)
        for piece in _pieces(text[start:end].strip()):
            found.append(Passage(len(found), name, piece))
    return found


def _pieces(text: str) -> list[str]:
    pieces, now = [], ""
    for line in re.split(r"\n+", text):
        while len(line) > PASSAGE_CHARS:
            ends = (line.rfind(end, 200, PASSAGE_CHARS) for end in (". ", "\u0964 "))
            cut = max(ends)
            cut = cut + 1 if cut > 0 else line.rfind(" ", 200, PASSAGE_CHARS)
            cut = cut if cut > 0 else PASSAGE_CHARS
            if now:
                pieces.append(now)
                now = ""
            pieces.append(line[:cut].strip())
            line = line[cut:].strip()
        heading = line.startswith("#")
        if now and (len(now) + len(line) > PASSAGE_CHARS or (heading and len(now) > 200)):
            pieces.append(now)
            now = ""
        now = f"{now}\n{line}" if now else line
    return [piece for piece in [*pieces, now] if piece.strip()]


def asked_parts(question: str) -> list[str]:
    """Pages, slides or sheets a question names: "page 4", "pages 3 to 5"."""

    found: list[str] = []
    for kind, first, last in re.findall(
        r"\b(page|slide|sheet|seite|p[aá]gina|पृष्ठ|पेज)s?\s*(\d{1,4})(?:\s*(?:-|\u2013|to|and|bis|a)\s*(\d{1,4}))?",
        question, re.I,
    ):
        name = {"slide": "Slide", "sheet": "Sheet"}.get(kind.lower(), "Page")
        end = min(int(last or first), int(first) + 30)
        found += [f"{name} {number}" for number in range(int(first), max(int(first), end) + 1)]
    return list(dict.fromkeys(found))


def scores(passages: list[Passage], question: str) -> list[float]:
    """How well each passage fits, by BM25: rare words count more, long passages less."""

    asked = [word for word in dict.fromkeys(words(question)) if word not in COMMON]
    counted = [Counter(words(passage.text)) for passage in passages]
    if not asked or not passages:
        return [0.0] * len(passages)
    average = sum(sum(count.values()) for count in counted) / len(counted) or 1
    result = [0.0] * len(passages)
    for word in asked:
        having = sum(1 for count in counted if word in count)
        if not having:
            continue
        weight = math.log(1 + (len(counted) - having + 0.5) / (having + 0.5))
        for at, count in enumerate(counted):
            if times := count.get(word):
                length = sum(count.values()) / average
                result[at] += weight * times * 2.2 / (times + 1.2 * (0.25 + 0.75 * length))
    return result


def covered(passages: list[Passage], question: str) -> float:
    """The share of the question's own words that the document uses at all."""

    asked = set(own_words(question))
    if not asked:
        return 0.0
    there = {word for passage in passages for word in words(passage.text)}
    return len(asked & there) / len(asked)


def choose(passages: list[Passage], question: str, room: int) -> list[Passage]:
    """The passages that fit the question best and into ``room`` characters, in reading order.

    The beginning always comes along when there is space, because it says what the document is.
    A passage takes its neighbour with it where a sentence runs on.
    """

    if sum(len(passage.text) + 12 for passage in passages) <= room:
        return passages
    taken: dict[int, int] = {}
    left = room

    def take(at: int) -> bool:
        nonlocal left
        if not 0 <= at < len(passages) or at in taken:
            return False
        size = len(passages[at].text) + 12
        if size > left:
            return False
        taken[at] = size
        left -= size
        return True

    named = set(asked_parts(question))
    for passage in passages:
        if passage.part in named:
            take(passage.at)
    fit = scores(passages, question)
    ranked = sorted((at for at in range(len(passages)) if fit[at] > 0), key=lambda at: -fit[at])
    if room > 3_000:
        take(0)
    for at in ranked:
        # One that fits far worse than the best is only noise to a small model.
        if fit[at] < fit[ranked[0]] * 0.25:
            break
        if take(at) and passages[at].text.rstrip()[-1:] not in ".!?:;\u0964":
            if at + 1 < len(passages) and passages[at + 1].part == passages[at].part:
                take(at + 1)
    if not named and not ranked:
        return sample(passages, room)
    return [passages[at] for at in sorted(taken)]


def sample(passages: list[Passage], room: int) -> list[Passage]:
    """A fair look at the whole: the beginning, the end, and evenly between them."""

    count = max(1, room // (PASSAGE_CHARS + 12))
    if count >= len(passages):
        return passages
    opening = min(max(1, count // 3), 3)
    step = (len(passages) - opening) / max(1, count - opening)
    spread = (opening + int((index + 0.999) * step) - 1 for index in range(count - opening))
    at = [*range(opening), *spread]
    taken, left = [], room
    for index in sorted(set(at)):
        size = len(passages[min(index, len(passages) - 1)].text) + 12
        if size <= left:
            taken.append(passages[min(index, len(passages) - 1)])
            left -= size
    return taken


def written(passages: list[Passage]) -> str:
    """Passages as the AI gets them, each stretch under the name of its page."""

    out: list[str] = []
    last: Passage | None = None
    for passage in passages:
        follows = last is not None and passage.at == last.at + 1
        if not follows and last is not None:
            out.append("[...]")
        if last is None or passage.part != last.part or not follows:
            if passage.part:
                out.append(f"[{passage.part}]")
        out.append(passage.text)
        last = passage
    return "\n".join(out)
