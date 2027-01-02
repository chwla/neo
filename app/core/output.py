"""What a program prints, kept so that it says the most in the least room.

The beginning says what ran and the end says how it went: a test run names its failures in its last
lines. So where something has to go, it is the middle. And a program that never stops printing,
which takes one wrong loop in a test, must not fill the computer's memory before its time is up.
"""

from __future__ import annotations

import codecs
import io
from collections import deque
from typing import IO

LEFT_OUT = "\n... (too long: the middle is left out) ...\n"
#: Of what a program prints, in characters: the most that is kept of its beginning and of its end.
KEPT = 16 * 1024 * 1024
#: What a piece takes besides its characters, so that a million empty lines count as well.
_EACH = 56


class Kept:
    """The beginning and the end of a text that arrives in pieces."""

    def __init__(self, first: int = KEPT, last: int = KEPT) -> None:
        self._first: list[str] = []
        self._last: deque[str] = deque()
        self._room, self._most, self._held, self._cut = first, last, 0, False

    def add(self, piece: str) -> None:
        if not piece:
            return
        if self._room > _EACH:
            fits = piece[: self._room - _EACH]
            self._first.append(fits)
            self._room -= len(fits) + _EACH
            if not (piece := piece[len(fits) :]):
                return
            self._room = 0
        self._last.append(piece)
        self._held += len(piece) + _EACH
        while self._held > self._most and len(self._last) > 1:
            self._held -= len(self._last.popleft()) + _EACH
            self._cut = True

    def text(self) -> str:
        last = self._last.copy()  # a program that could not be ended may still be adding
        return "".join([*self._first, *([LEFT_OUT] if self._cut else []), *last])


def read_parts(stream: IO):
    """A program's output as text, in large parts as they arrive, however the stream was opened.

    Not line by line: a program that prints without end then kept Python so busy that nothing else
    got its turn, the clock that was to stop that program included.
    """

    raw = getattr(stream, "buffer", stream)
    read = getattr(raw, "read1", raw.read)
    text = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8")("replace"), True)
    while part := read(64 * 1024):
        yield text.decode(part)
    yield text.decode(b"", final=True)


def shorten(text: str, limit: int) -> str:
    """``text`` in about ``limit`` characters: a third from its beginning, the rest from its end."""

    if len(text) <= limit:
        return text
    first, last = text[: limit // 3], text[len(text) - (limit - limit // 3) :]
    # Whole lines, unless that would lose most of it.
    if (at := first.rfind("\n")) > len(first) // 2:
        first = first[:at]
    if -1 < (at := last.find("\n")) < len(last) // 2:
        last = last[at + 1 :]
    return f"{first}{LEFT_OUT}{last}"
