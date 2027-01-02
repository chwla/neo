"""An answer that goes in circles: a small model that says the same lines over and over.

Seen live: asked in Hindi how to make tea, a model of 3 billion values repeated one step until its
limit, was asked to go on twice and repeated it again. Five and a half minutes, and then nothing.
"""

from __future__ import annotations

import re

#: So much text, made of one piece at least four times, does not end by itself.
_ROUNDS = 4
_PROSE = 1000
#: A plan for sixty days counts on while its words come round again. So do ever new steps that
#: say the same, only for longer.
_COUNTED = 3000
_WORDS_IN_IT = 20
#: A table of zeros or a long list in code may well look like that.
_ROWS = 5000
_EVERY = 200
_WANTED = re.compile(
    r"\b(?:times in a row|repeat\w*|over and over|again and again|copies"
    r"|(?:\d+|ten|eleven|twelve|\w+teen|\w+ty|dozen|hundred|thousand) times"
    r"|(?:\d+|(?:ein)?hundert|cent|cien|cem|cento|honderd|sto|sau|सौ)[ -]?"
    r"(?:mal|fois|veces|vezes|volte|keer|razy|раз|baar|बार))\b|\d+ ?[遍次回번]",
    re.I,
)
#: So many letters of a question are more than what it wants to have said again.
_MORE_THAN_THAT = 5
_IN_ROWS = re.compile(r"\b(?:rows|lines|zeros|ones|matrix|grid|pattern|table|lorem)\b", re.I)
#: What a line or a sentence is counted with: "14.", "Day 14:".
_COUNTER = re.compile(r"((?:^|[.!?]\s+|\n)[^\d\n.!?]{0,12})\d+")
_ONE = re.compile(r".", re.S)
_NUMBER_OR_ONE = re.compile(r"\d+|\D", re.S)
_ENDS = re.compile(r"(?:(?<!\d)[.!?\u0964\u3002\n][\"')\]*]*|\n)\s*(?=\S|$)")


def _round(text: str) -> int | None:
    """How long the piece is that the whole text is made of."""

    return next(
        (size for size in range(1, len(text) // _ROUNDS + 1) if text[size:] == text[:-size]), None
    )


def _counted_round(text: str) -> int | None:
    """The same where only the numbers change: step 14 says what step 13 said. A table of
    sevens has hardly a letter in it and is none."""

    plain = re.sub(r"\d+", "#", text)
    size = _round(plain)
    letters = sum(map(str.isalpha, plain[:size])) if size else 0
    if not size or letters < _WORDS_IN_IT:
        return None
    # "Day 14: read pages 131 to 140": there more goes on than the number of the line.
    whole_lines = text[text.find("\n") + 1 :]
    return size if _round(_COUNTER.sub(r"\1", whole_lines)) else None


def _letters(text: str) -> str:
    return "".join(filter(str.isalpha, text.lower()))


class Circles:
    """Reads an answer as it comes and says when it only repeats itself."""

    def __init__(self, asked: str) -> None:
        self.looks = not _WANTED.search(asked)
        self._asked = _letters(asked)
        self._rows = _IN_ROWS.search(asked) is not None
        self._since = self._much = 0
        self._counted = False

    def found(self, answer: str) -> bool:
        if not self.looks or len(answer) - self._since < _EVERY:
            return False
        self._since = len(answer)
        rows = self._rows or answer.count("```") % 2 == 1 or "|" in answer[-200:]
        alike, count = (_ROWS, _ROWS) if rows else (_PROSE, _COUNTED)
        for much, counted in ((alike, False), (count, True)):
            tail = answer[-much:]
            size = None
            if len(tail) == much:
                size = _counted_round(tail) if counted else _round(tail)
            if size and self._dictated((re.sub(r"\d+", "#", tail) if counted else tail)[-size:]):
                self.looks = False
                return False
            if size:
                self._much, self._counted = much, counted
                return True
        return False

    def _dictated(self, piece: str) -> bool:
        """Whether the question holds these very words and more: "Write a hundred times: I must
        not talk in class", in whatever language."""

        said = _letters(piece)
        if not said or len(self._asked) < len(said) + _MORE_THAN_THAT:
            return False
        # Where the piece begins is chance, so each of its letters may be the first.
        return any(said[at:] + said[:at] in self._asked for at in range(len(said)))

    def without_them(self, answer: str) -> str:
        """The answer that was found to go in circles, up to the end of the first round."""

        pieces = list((_NUMBER_OR_ONE if self._counted else _ONE).finditer(answer))
        plain = "".join("#" if self._counted and p[0].isdigit() else p[0] for p in pieces)
        cut = next(n for n, p in enumerate(pieces) if p.end() > len(answer) - self._much)
        size = _round(plain[cut:])
        if size is None:
            return answer
        start = len(plain) - size
        while start > 0 and plain[start - 1] == plain[start - 1 + size]:
            start -= 1
        at = pieces[min(start + size, len(pieces) - 1)].start()
        if (whole := _ENDS.search(answer, at, min(len(answer), at + 2 * size + 1))) is not None:
            return answer[: whole.end()].rstrip()
        said = answer[:at].rstrip()
        ends = [found.end() for found in _ENDS.finditer(said)]
        # Not in the middle of a sentence, where there is a whole one.
        return (said[: ends[-1]] if ends and ends[-1] > len(said) // 2 else said).rstrip()
