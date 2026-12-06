"""What the user wants, found in a long message without reading it with a model.

Routing and search planning each make a model call of their own on the user's message.
For a pasted document that meant reading the whole document before reading it again to
answer, and the document's own words often decided the route. What should decide it is the
request, which people put before the material, after it, or in a short paragraph inside
it. So for a long message those calls get the few sentences that read most like a request,
word for word, and the first words of the material for what "this" refers to. Messages of
ordinary length are passed through untouched.

This is only ever what a *decision* is made from. The answer reads the whole message.
"""

from __future__ import annotations

import re
from statistics import median

#: Up to here a message is used whole: about 600 tokens.
LONG_INPUT_CHARS = 2400
#: A longer passage is material, not a request.
_REQUEST_MAX_CHARS = 320
_MAX_REQUESTS = 3
#: How many of the best passages are looked at.
_CANDIDATES = 40
_MATERIAL_CHARS = 240

_SPACE = re.compile(r"\s+")
#: Ends of lines and sentences, in any of the scripts that have their own marks.
_SENTENCE = re.compile(
    r"[^\n]+?(?:[。！？؟।]+|[.!?]+(?=[\s\"'”’)\]]|\Z)|(?=\n)|\Z)[\"'”’)\]]*"
)
_QUESTION_END = re.compile(r"[?？؟][\"'”’)\]]*$")
#: Someone addressing Neo, or speaking of what they want. These words only rank passages
#: against each other; in other languages question marks and layout do.
_ADDRESS = re.compile(
    r"\b(?:please|can you|could you|would you|will you|tell me|give me|show me|help me|"
    r"remind me|let me know|i (?:want|need|would like|have to)|i'd like)\b",
    re.IGNORECASE,
)
#: An instruction starts with what to do.
_INSTRUCTION = re.compile(
    r"^(?:(?:now|then|also|and|so|ok(?:ay)?|next|finally|neo)[,:]?\s+)*(?:please\s+)?"
    r"(?:summari[sz]e|translate|rewrite|proofread|explain|compare|check|verify|search|find|"
    r"look|google|add|put|schedule|book|remind|cancel|move|write|draft|list|extract|fix|"
    r"debug|review|calculate|convert|tell|give|show|use|answer)\b",
    re.IGNORECASE,
)


def is_long(text: str) -> bool:
    return len(_SPACE.sub(" ", text or "").strip()) > LONG_INPUT_CHARS


def _body(text: str) -> str:
    """``text`` with its line breaks, which separate passages, and no other layout."""

    body = re.sub(r"[ \t\r\f\v]+", " ", (text or "").replace("\r\n", "\n")).strip()
    return re.sub(r"\n{3,}", "\n\n", re.sub(r" ?\n ?", "\n", body))


def _passages(body: str) -> list[tuple[int, int, int, int]]:
    """``(wording, layout, start, end)`` of every passage short enough to be a request.

    ``wording`` is how much it reads like a request; ``layout`` how much it stands like
    one: at the start or end of the message, or a short paragraph between longer ones.
    """

    paragraphs = [(m.start(), m.end()) for m in re.finditer(r"[^\n]+(?:\n[^\n]+)*", body)]
    typical = median([end - start for start, end in paragraphs]) if paragraphs else 0
    found = []
    for at, (first, last) in enumerate(paragraphs):
        alone = last - first <= _REQUEST_MAX_CHARS and body.count("\n", first, last) < 3
        spans = [(first, last)] if alone else [
            m.span() for m in _SENTENCE.finditer(body, first, last)]
        for number, (start, end) in enumerate(spans):
            passage = body[start:end]
            start += len(passage) - len(passage.lstrip())
            passage = passage.strip()
            end = start + len(passage)
            if not 4 <= len(passage) <= _REQUEST_MAX_CHARS:
                continue
            wording = (
                3 * bool(_QUESTION_END.search(passage))
                + 2 * bool(_INSTRUCTION.match(passage))
                + 2 * bool(_ADDRESS.search(passage))
            )
            edge = (at == 0 and number == 0) or (
                at == len(paragraphs) - 1 and number == len(spans) - 1)
            layout = 3 * edge + alone + 2 * (alone and 2 * len(passage) <= typical)
            found.append((wording, layout, start, end))
    return found


def _requests(body: str) -> list[str]:
    """The passages most likely to be what the user asks, in the order they were written."""

    passages = _passages(body)
    if any(wording for wording, *_rest in passages):
        passages = [p for p in passages if p[0]]
    # Between equals the later one: a request usually follows its material.
    ranked = sorted(passages, key=lambda p: (-(p[0] + p[1]), -p[2]))
    # What is written more than once (a log line, a table heading) is material.
    once = [p for p in ranked[:_CANDIDATES] if body.count(body[p[2] : p[3]]) == 1]
    chosen = once[:_MAX_REQUESTS] or ranked[:1]
    chosen = [p for p in chosen if p[0] + p[1] >= chosen[0][0] + chosen[0][1] - 2]
    return [_SPACE.sub(" ", body[p[2] : p[3]]) for p in sorted(chosen, key=lambda p: p[2])]


def _cut(text: str, limit: int) -> str:
    """At most ``limit`` characters, without breaking a word where there are words."""

    if len(text) <= limit:
        return text
    part = text[:limit]
    space = part.rfind(" ")
    return part[:space] if space > limit - 60 else part


def request_text(text: str) -> str:
    """``text`` on one line, or for a long message only what reads like the request."""

    if not is_long(text):
        return _SPACE.sub(" ", text or "").strip()
    body = _body(text)
    return " ".join(_requests(body)) or _cut(_SPACE.sub(" ", body), _REQUEST_MAX_CHARS)


def decision_text(text: str) -> str:
    """``text`` on one line, or for a long message the request and how its material begins."""

    asked = request_text(text)
    if not is_long(text):
        return asked
    material = _SPACE.sub(" ", text).strip()
    size = len(material)
    if material.startswith(asked):
        material = material[len(asked) :].strip()
    return (
        f"{asked}\n(The message also contains {size} characters of pasted text, beginning: "
        f'"{_cut(material, _MATERIAL_CHARS)} ...")'
    )


def likely_request(text: str, limit: int) -> str:
    """The request in a long message as one short line, for when no model can say. This may
    be sent to a search engine, and a pasted document must not be."""

    requests = _requests(_body(text))
    return _cut(requests[-1] if requests else _SPACE.sub(" ", text).strip(), limit)
