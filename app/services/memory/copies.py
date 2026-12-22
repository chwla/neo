"""What Neo keeps of a conversation besides the messages: copies without their credentials.

A turn leaves more than the message a person sees. The generation row keeps the prompt and
the reply, the chat's live log keeps every piece the browser was sent, the message keeps its
search and routing notes, and the provider log keeps what the model answered. Those copies
exist to resume, display and diagnose a turn; nobody reads them as their conversation, and
some of them outlive it. A password, PIN or key typed into a chat has no business in them.

``chat_messages.content`` is the conversation itself and is never touched here: it keeps
exactly what was typed and what was answered. Everything written beside it goes through this
module first, which takes out

* the credentials ``credentials.find`` sees in the text itself, and
* the credentials already seen in the same conversation (``during``), wherever they turn up:
  an answer that says only "4471 it is" names no lock, and would otherwise keep the code.

Only values go; the words around them stay. What was stored before is not rewritten.

No list of patterns knows every password, so nothing is kept that need not be. The provider
log and the chat's live log never hold what was said, only that something was; the notes on
a message do not repeat the message; and a generation row, which holds a reply while it is
being written in case Neo is stopped, lets go of it once the turn has ended
(``routes.chat._told_by_messages``).

Three of the copies also carry the live answer to its reader (the generation, the provider
log and the chat's live log). ``Originals`` and ``LiveCopies`` hold what those said for as
long as someone may still be reading, in this process's memory only, so what a person sees
never changes.
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Any

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.services.memory import credentials

#: What replaces a value, the same words memory uses.
PLACEHOLDER = credentials.PLACEHOLDER
#: Shorter values are too close to ordinary words and numbers to look for elsewhere.
_SHORTEST_KNOWN = 3
_MOST_KNOWN = 200
#: The newest messages, each read together with the ones just before it.
_READ_TOGETHER = 24
#: Longer strings inside structured notes are pages Neo read, not anything a person typed:
#: only the conversation's own credentials are looked for in them.
_LONGEST_NOTE = 2_000
#: Keys whose value is always something said or searched for, however short.
_SPOKEN_KEYS = frozenset({
    "content", "detail", "error", "error_detail", "message", "objective", "original_query",
    "partial_response", "prompt", "query", "reply", "resolved_query", "search_query",
    "summary", "text", "thinking", "title",
})


class Kept(str):
    """Text this module has already been through."""

    __slots__ = ()


class _Conversation:
    """The credentials seen in one conversation, looked for beside the turn that needs them.

    A long history takes a moment to read, which must not delay the answer; a copy made
    before it is read waits instead.
    """

    def __init__(self, texts: list[str], outer: _Conversation | None) -> None:
        self._outer = outer
        self._values: frozenset[str] = frozenset()
        self._ready = threading.Event()
        if sum(map(len, texts)) <= 8_000:
            self._read(texts)
        else:
            threading.Thread(
                target=copy_context().run, args=(self._read, texts), daemon=True,
                name="neo-known-credentials",
            ).start()

    def _read(self, texts: list[str]) -> None:
        try:
            self._values = known_in(texts)
        finally:
            self._ready.set()

    def values(self) -> frozenset[str]:
        self._ready.wait(10)
        return self._values | (self._outer.values() if self._outer else frozenset())


_current: ContextVar[_Conversation | None] = ContextVar(
    "neo_conversation_credentials", default=None
)


@contextmanager
def during(*texts: str | None) -> Iterator[None]:
    """While this runs, and in the threads that copy its context, the credentials found in
    ``texts`` (this turn's message, then the ones before it, newest first) are left out of
    every copy."""

    token = _current.set(_Conversation([item for item in texts if item], _current.get()))
    try:
        yield
    finally:
        _current.reset(token)


def known_in(texts: Iterable[str | None]) -> frozenset[str]:
    """The credentials in ``texts``, newest first; each is read with the ones before it, so
    "no, make it 9934" counts after "my locker combination is 8821"."""

    said = [item for item in texts if item]
    found: set[str] = set()
    for index, item in enumerate(said):
        # What was read this way in an earlier turn is remembered; a long history opened for
        # the first time is not read four times over before its next answer.
        earlier: tuple[str, ...] = ()
        if index < _READ_TOGETHER and len(item) <= _LONGEST_NOTE:
            earlier = tuple(reversed(said[index + 1 : index + 1 + credentials.BEFORE]))
        for value in _values(item, earlier):
            if len("".join(_words(value))) >= _SHORTEST_KNOWN and value != PLACEHOLDER:
                found.add(value)
        if len(found) >= _MOST_KNOWN:
            break
    return frozenset(found)


def known() -> frozenset[str]:
    """The credentials seen in the conversation this runs for."""

    current = _current.get()
    return current.values() if current is not None else frozenset()


# ------------------------------------------------------------------------------ taking out


_cache_lock = threading.Lock()
_values_cache: OrderedDict[tuple[int, int, int], tuple[str, ...]] = OrderedDict()
_pattern_cache: OrderedDict[frozenset[str], re.Pattern[str]] = OrderedDict()


def _values(text: str, earlier: tuple[str, ...] = ()) -> tuple[str, ...]:
    """``credentials.values``, remembered: a turn asks again for every message before it."""

    if not text:
        return ()
    key = (len(text), hash(text), hash(earlier))
    with _cache_lock:
        if key in _values_cache:
            _values_cache.move_to_end(key)
            return _values_cache[key]
    found = credentials.values(text, earlier)
    with _cache_lock:
        _values_cache[key] = found
        while len(_values_cache) > 4_096:
            _values_cache.popitem(last=False)
    return found


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value))


def _pattern(values: frozenset[str]) -> re.Pattern[str]:
    with _cache_lock:
        if values in _pattern_cache:
            return _pattern_cache[values]
    parts = []
    for value in sorted(values, key=len, reverse=True):
        words = _words(value)
        joined = "".join(words)
        # A longer value is found however it is grouped ("XK 49 QZ" for "XK-49-QZ").
        pieces = list(joined) if len(joined) >= 6 else words
        gap = r"[\W_]{0,3}" if len(joined) >= 6 else r"[\W_]{1,3}"
        parts.append(gap.join(re.escape(piece) for piece in pieces))
    pattern = re.compile(rf"(?<![^\W_])(?:{'|'.join(parts)})(?![^\W_])", re.IGNORECASE)
    with _cache_lock:
        _pattern_cache[values] = pattern
        while len(_pattern_cache) > 32:
            _pattern_cache.popitem(last=False)
    return pattern


def _without_known(text: str) -> str:
    values = known()
    return _pattern(values).sub(PLACEHOLDER, text) if values else text


def text(value: Any) -> Any:
    """``value`` without the credentials in it; its layout and every other word stay."""

    if not isinstance(value, str) or not value or isinstance(value, Kept):
        return value
    folded = unicodedata.normalize("NFKC", value)
    spans = credentials.find(folded, permissions=False)
    if spans:
        pieces, cursor = [], 0
        for span in spans:
            pieces += [folded[cursor : span.start], PLACEHOLDER]
            cursor = span.end
        value = "".join([*pieces, folded[cursor:]])
    return Kept(_without_known(value))


def data(value: Any, key: str | None = None, depth: int = 0) -> Any:
    """The same for structured notes: every string in them, at any depth.

    Neo's own bookkeeping sits in the same objects (ids, addresses, route names), so a
    string without a space is judged only by the conversation's credentials, and one plain
    word that happens to be somebody's password is left where Neo wrote it as a name.
    """

    if depth > 12:
        return value
    if isinstance(value, dict):
        return {name: data(item, str(name), depth + 1) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        items = [data(item, key, depth + 1) for item in value]
        return tuple(items) if isinstance(value, tuple) else items
    if not isinstance(value, str) or not value:
        return value
    if (value[:1], value[-1:]) in (("{", "}"), ("[", "]")):
        return json_text(value, depth=depth + 1)
    spoken = (key or "").lower() in _SPOKEN_KEYS
    if spoken or (len(value) <= _LONGEST_NOTE and re.search(r"\s", value)):
        return text(value)
    if value.isalpha() and value.islower():
        return value
    return _without_known(value)


def json_text(value: Any, *, depth: int = 0) -> Any:
    """The same for a JSON document kept as text; unchanged when nothing has to go."""

    if not isinstance(value, str) or not value or isinstance(value, Kept):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return text(value)
    if not isinstance(parsed, (dict, list)):
        return text(value)
    cleaned = data(parsed, depth=depth)
    return Kept(value if cleaned == parsed else json.dumps(cleaned))


# ------------------------------------------------------------------------- database columns


class WithheldText(TypeDecorator):
    """A text column that holds a copy of the conversation: credentials never reach it."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return str(text(value)) if isinstance(value, str) else value

    def coerce_compared_value(self, op, value):
        # A comparison asks about what is stored, exactly as given.
        return Text()


class WithheldJSON(WithheldText):
    """The same for a column that holds a JSON document as text."""

    cache_ok = True

    def process_bind_param(self, value, dialect):
        return str(json_text(value)) if isinstance(value, str) else value


# --------------------------------------------------------------- what the reader still sees


class Originals:
    """What the most recent copies said before anything was taken out, in memory only.

    For the copies that are also how an answer travels to whoever is watching it. An entry
    exists only where the copy differs, and the oldest give way.
    """

    def __init__(self, most: int) -> None:
        self._most = most
        self._lock = threading.Lock()
        self._items: OrderedDict[Any, Any] = OrderedDict()

    def note(self, key: Any, original: Any) -> None:
        with self._lock:
            self._items.pop(key, None)
            self._items[key] = original
            while len(self._items) > self._most:
                self._items.popitem(last=False)

    def get(self, key: Any, default: Any = None) -> Any:
        if not self._items:  # the usual case: nothing was withheld lately
            return default
        with self._lock:
            return self._items.get(key, default)

    def forget(self, key: Any) -> None:
        with self._lock:
            self._items.pop(key, None)


class _Growing:
    """One answer being written, copied as it grows without rereading all of it each time.

    A copy is renewed twice a second, not for every piece, so a value is not stored
    half written, and what was settled a paragraph ago is not looked at again. Whoever
    stores the finished answer passes it through ``text`` once more, whole.
    """

    _EVERY = 0.5
    _TAIL = 600

    def __init__(self) -> None:
        self.original = ""
        self._settled, self._done = 0, ""
        self._copy = Kept("")
        self._at = -1.0

    def copy(self, whole: str) -> Kept:
        restarted = not whole.startswith(self.original)
        self.original = whole
        if restarted:
            self._settled, self._done = 0, ""
        elif time.monotonic() - self._at < self._EVERY:
            return self._copy
        tail = whole[self._settled :]
        if len(tail) > 2 * self._TAIL:
            cut = max(
                tail.rfind("\n\n", 0, len(tail) - self._TAIL),
                tail.rfind("\n", 0, len(tail) - 2 * self._TAIL),
            )
            if cut > 0:
                self._done += str(text(tail[:cut]))
                self._settled += cut
                tail = tail[cut:]
        self._copy = Kept(self._done + str(text(tail)))
        self._at = time.monotonic()
        return self._copy


class LiveCopies:
    """The answers being written now: what to store of each, and what it really says."""

    def __init__(self, most: int = 64) -> None:
        self._most = most
        self._lock = threading.Lock()
        self._items: OrderedDict[Any, _Growing] = OrderedDict()

    def copy(self, key: Any, whole: str) -> Kept:
        with self._lock:
            entry = self._items.pop(key, None) or _Growing()
            self._items[key] = entry
            while len(self._items) > self._most:
                self._items.popitem(last=False)
        return entry.copy(whole)

    def original(self, key: Any) -> str | None:
        entry = self._items.get(key)
        return entry.original if entry is not None else None

    def forget(self, *keys: Any) -> None:
        with self._lock:
            for key in keys:
                self._items.pop(key, None)


__all__ = [
    "Kept", "LiveCopies", "Originals", "PLACEHOLDER", "WithheldJSON", "WithheldText",
    "data", "during", "json_text", "known", "known_in", "text",
]
