"""What leaves this computer for a model elsewhere: memory, and the messages around it.

No memory goes along at all unless the person allowed it (``choices``): not the remembered
facts, not the preferences they saved for every answer. The rest is for when they did.

Recall leaves out anything holding a credential or a standing permission, and marks what is
sensitive to stay here. This is the last check before a request goes to a model that does not
run here: any ``<memory>`` block that is to stay, or still holds such a value (stored before
Neo knew to refuse it, or written by a path that missed it), is taken out, and the model is told
that some details were withheld, so it neither invents them nor claims to know them.

The same goes for the messages themselves: a likely credential in what any message says, or in
the arguments of a tool call, is replaced in the copy that is sent. The conversation keeps its
own words. Detection is ``memory.credentials``, read as ``search.query_guard`` reads a query. A
permission is no secret and stays.

What cannot be checked, or not be made safe, is left out and a fixed sentence stands in its
place. Nothing here logs, raises or repeats what it was given.
"""

from __future__ import annotations

import html
import json
import logging
import re
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from pydantic import BaseModel

from app.services.memory import choices, credentials
from app.services.memory.prompt import STAYS_HERE
from app.services.memory.syntax import CodeText

_LOG = logging.getLogger("neo.memory.outbound")

_BLOCK = re.compile(r"<memory(?P<attrs>\s[^>]*)?>\n(?P<body>.*?)\n</memory>\n?", re.DOTALL)
_SENSITIVE_DISPLAY = "[sensitive memory]"


def holds_memory(text: str) -> bool:
    return re.search(r"<memory[\s>]", text) is not None


WITHHELD_NOTE = (
    "Some remembered details were withheld from this model. Do not guess them; "
    "the person can tell you if they are needed."
)
KEPT_PRIVATE_NOTE = (
    "The person keeps what Neo remembers about them on this computer, so you do not see it. If "
    "they ask what you remember, say that, and that Neo's Memory page lets them share it."
)
#: Neo's own line at the end of a message (``chat._saved_preferences``).
_WISHES = re.compile(r"^\(Follow my saved preferences?: .*\)$", re.MULTILINE)
#: The same for wishes the person keeps on this computer: a line of their own, above it.
_WISHES_HERE = re.compile(
    r"^\(Follow my private saved preferences?: .*\)"
    r"(?P<more>\n(?=\(Follow my saved preferences?: ))?",
    re.MULTILINE,
)
_NO_WISHES = "(Follow my saved preference: none for this message.)"
#: Stands in for a text that could not be checked, or not be made safe to send.
OMITTED = "[Left out: Neo could not check this text for passwords or other credentials.]"

#: Names of a tool argument or JSON field whose whole value is a secret, as words. A bare
#: "code" is not one: it is as often a program, a postcode or an error.
_SECRET_KEY = re.compile(
    r"(?:.*\s)?(?:pass(?:word|wd|code|phrase|wort)|pgpassword|authorization"
    r"|pwd|pin|secret|otp|cvv2?|cvc|kennwort"
    r"|wachtwoord|contraseña|(?:api|access|secret|private|signing|encryption|recovery)\s?key"
    r"|(?:door|gate|lock|locker|safe|alarm|entry|access|security|verification|unlock|recovery)"
    r"\s?code)"
    # "next page token" is no secret
    r"|(?:(?:access|auth|bearer|refresh|api|session|bot)\s?)?token"
)
#: "my wifi password is marmalade": a word that someone calls their password.
_CALLED_PASSWORD = (
    r"(?<!\w)(?:pass(?:word|code|phrase|wort)|pin|kennwort|wachtwoord|contraseña|mot\s+de\s+passe)"
    r"(?!\w)[^.!?:=\n]{0,60}?(?<!\w)"
)
_PICTURE = re.compile(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\s]*")
#: What pairs a tool call with its result.
_PAIRING = ("id", "type", "name", "index")
_DEEPEST = 24
#: Taking a value out can show the detector another one; past this the text is left out.
_PASSES = 3

#: Text and the name it is filed under ("" for none) -> the text to use instead.
_Clean = Callable[[str, str], str]


def _withheld(attrs: str, body: str, leaves: bool = True) -> bool:
    text = html.unescape(body).strip()
    if 'sensitivity="sensitive"' in (attrs or "") or text == _SENSITIVE_DISPLAY:
        return True
    if leaves and STAYS_HERE in (attrs or ""):
        return True
    return credentials.PLACEHOLDER in text or len(_checked(credentials.find(text))) > 0


def filter_text(text: str, *, leaves: bool = True) -> tuple[str, int]:
    """``text`` without the memory blocks a remote model may not see, and how many went.

    ``leaves=False``: it stays on this computer, so what the person keeps here may stay in.
    """

    if leaves:
        text = _without_private_wishes(text)
    if "<memory" not in text:
        return text, 0
    removed = 0

    def drop(match: re.Match[str]) -> str:
        nonlocal removed
        if _withheld(match.group("attrs") or "", match.group("body"), leaves):
            removed += 1
            return ""
        return match.group(0)

    filtered = _BLOCK.sub(drop, text)
    if removed:
        filtered = filtered.rstrip("\n") + "\n" + WITHHELD_NOTE
    return filtered, removed


def _without_private_wishes(text: str) -> str:
    return _WISHES_HERE.sub(lambda line: "" if line["more"] else _NO_WISHES, text)


def without_memory(text: str, _name: str = "") -> str:
    """``text`` without anything Neo remembers: for a model the person did not allow to see it."""

    text = _WISHES.sub(_NO_WISHES, _without_private_wishes(text))
    if "<memory" not in text:
        return text
    kept = _BLOCK.sub("", text)
    return text if kept == text else kept.rstrip("\n") + "\n" + KEPT_PRIVATE_NOTE


# --------------------------------------------------------------------------- detection


def _checked(spans: Any) -> list[credentials.Span]:
    """The detector's answer, if it is one. Anything else says nothing about the text."""

    if type(spans) is not list or any(type(span) is not credentials.Span for span in spans):
        raise TypeError("the credential detector gave no usable answer")
    return spans


def _reading(text: str) -> str:
    """``text`` as it is checked: compatibility forms folded, invisible characters taken out."""

    # Imported late: the search package reaches the model clients, which reach this module.
    from app.services.search import query_guard

    return unicodedata.normalize("NFKC", query_guard._plain(text))


def _written(text: str) -> str:
    """``text`` as ``_reading`` gives it, but with its quotation marks, which it blanks: in code
    they tell a value from a name."""

    folded = unicodedata.normalize("NFKC", text)
    folded = "".join(char for char in folded if unicodedata.category(char) != "Cf")
    return unicodedata.normalize("NFKC", folded)


def _source(text: str) -> str:
    """Read a pasted file's escaped quotes and line breaks before looking for bindings."""

    parsed = _json(text)
    if isinstance(parsed, dict) and len(parsed) == 1:
        key, content = next(iter(parsed.items()))
        if isinstance(content, str) and not _names_secret(key):
            text = content
    elif parsed is not None:
        text = text.replace("\\n", "\n")
    elif text.startswith('"') and text.endswith('"') and "\\" in text:
        try:
            text = json.loads(text)
        except ValueError:
            pass
    if "\\u" in text:
        text = re.sub(r"\\u([a-fA-F0-9]{4})", lambda m: chr(int(m[1], 16)), text)
    if "\\'" in text:
        text = re.sub(r"(?<=\w)\\'(?=\w)", "’", text).replace("\\'", "'")
    return text.replace('\\"', '"')


def _pieces(text: str) -> Iterator[str]:
    """A text with a very long line in parts the detectors can read quickly. Each overlaps the
    one before it by half, so that no secret of up to 4,000 characters is seen only in parts."""

    for start in range(0, max(1, len(text) - 4000), 4000):
        yield text[start : start + 8000]


def _values(read: str, written: str = "") -> list[str]:
    """The likely credentials in text that went through ``_reading`` (and ``_written``)."""

    from app.services.search import query_guard

    if len(read) < 4 or (len(read) < 14 and read.isalpha()):
        return []  # one plain word is a credential only beside another
    text = _source(written if len(written) == len(read) else read)
    if text != written:
        text = _written(text)
        read = _reading(text)
    if len(text) > 8192:
        # Long runs of layout can stall the shared prose detector. It already splits at 30.
        if re.search(r"[ \t]{31}", text):
            text = re.sub(r"[ \t]{31,}", " " * 30, text)
            read = _reading(text)
        if any(len(line) > 8192 for line in text.split("\n")):
            pieces = [_values(_reading(piece), piece) for piece in _pieces(text)]
            return list(dict.fromkeys(value for values in pieces for value in values))
    code = CodeText(text)
    shapes = list(query_guard._SHAPES.finditer(read))
    literals = code.settings({m.start("assigned") for m in shapes if m.lastgroup == "assigned"})
    found: list[str] = []

    def consider(start: int, end: int) -> None:
        if code.explains(start, end):
            return
        value = read[start:end].strip(query_guard._EDGES)
        before = read[max(0, start - 120) : start]
        if value.casefold() not in query_guard._TECHNICAL or query_guard._GIVEN.search(before):
            found.append(value)

    for span in _checked(credentials.find(read, permissions=False)):
        consider(span.start, span.end)
    for a, b in code.talk():
        for span in _checked(credentials.find(read[a:b], permissions=False)):
            consider(a + span.start, a + span.end)
    for match in shapes:
        if match.lastgroup == "assigned" and code.explains(*match.span("assigned"), assigned=True):
            continue
        literals.append(match[match.lastgroup or 0].strip(query_guard._EDGES))
    values = [v for v in literals if not _says_nothing(v)] + [
        value
        for value in found
        if not _says_nothing(value)
        # 'password' in {'password': …} is the name of one.
        and credentials._NOUN_RE.fullmatch(re.sub(r"[_-]+", " ", value)) is None
    ]
    return list(dict.fromkeys(values))


def _says_nothing(value: str) -> bool:
    """Whether a value is only marks ("***"), or one that was withheld already."""

    return re.sub(r"[\W_]+", "", value).casefold() in ("", "withheld")


def _distinct(value: str, read: str) -> bool:
    """Whether a value found in ``read`` is looked for in every other message too. An ordinary
    word is only where someone calls it their password, or ``token: str`` would take every
    "str" out of a conversation about code."""

    if len(value) < 4:
        return False
    return any(char.isdigit() for char in value) or (
        re.search(_CALLED_PASSWORD + re.escape(value), read, re.IGNORECASE) is not None
    )


def _pattern(value: str) -> str:
    """A value wherever it is repeated: a longer one however it is spaced or joined."""

    core = [char for char in value if char.isalnum()]
    if 6 <= len(core) <= 200:
        lead = re.escape(value[: value.index(core[0])])
        tail = re.escape(value[value.rindex(core[-1]) + 1 :])
        return (
            (f"(?:{lead})?" if lead else "")
            + r"[\W_]*".join(re.escape(char) for char in core)
            + (f"(?:{tail})?" if tail else "")
        )
    before = r"(?<!\d)" if value[0].isdigit() else r"(?<!\w)"
    after = r"(?!\d)" if value[-1].isdigit() else r"(?!\w)"
    return before + re.escape(value) + after


def _without(text: str, patterns: set[str]) -> str:
    if not patterns:
        return text
    rule = re.compile("|".join(sorted(patterns, key=len, reverse=True)), re.IGNORECASE)
    out = rule.sub(credentials.PLACEHOLDER, text)
    read = _reading(out)
    # Written in characters that only read like the value: the text goes as it was read.
    return rule.sub(credentials.PLACEHOLDER, read) if rule.search(read) else out


def _names_secret(key: str) -> bool:
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key)
    words = re.sub(r"[\W_]+", " ", words).strip().casefold()
    words = re.sub(r" (?:dev|test|staging|prod|production)$", "", words)
    return _SECRET_KEY.fullmatch(words) is not None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a repeated name hides a value")
    return out


def _json(text: str) -> Any:
    """The object or list that ``text`` is, or None: then it is read as plain text."""

    stripped = text.strip()
    if (stripped[:1], stripped[-1:]) not in (("{", "}"), ("[", "]")):
        return None
    try:
        return json.loads(stripped, object_pairs_hook=_unique)
    except ValueError:
        return None


class _Check:
    """One request's texts: all read first (``note``), then copied without what was found
    (``clean``), since a value named in one message can be repeated bare in another."""

    def __init__(self) -> None:
        self._own: dict[str, set[str]] = {}
        self._shared: set[str] = set()

    def note(self, text: str, key: str) -> str:
        if _names_secret(key):
            value = text.strip()
            if _distinct(value, "") and not _says_nothing(value):
                self._shared.add(_pattern(value))
            return text
        parsed = _json(text)
        if parsed is not None:
            _copy(parsed, self.note, key)
        elif _PICTURE.fullmatch(text) is None:
            read = _reading(text)
            values = _values(read, _written(text))
            self._own[text] = {_pattern(value) for value in values}
            self._shared |= {_pattern(value) for value in values if _distinct(value, read)}
        return text

    def clean(self, text: str, key: str) -> str:
        if _names_secret(key):
            return text if _says_nothing(text) else credentials.PLACEHOLDER
        parsed = _json(text)
        if parsed is not None:
            cleaned = _copy(parsed, self.clean, key)
            return text if cleaned is parsed else json.dumps(cleaned, ensure_ascii=False)
        if _PICTURE.fullmatch(text) is not None:
            return text
        own = self._own[text]
        patterns = self._shared | own
        out, _removed = filter_text(text)
        for _ in range(_PASSES):
            out = _without(out, patterns)
            if out == text:
                return OMITTED if own else text
            fresh = {_pattern(value) for value in _values(_reading(out), _written(out))}
            if not fresh:
                return out
            patterns = patterns | fresh
        return OMITTED


# --------------------------------------------------------------------------- copies


def _copy(value: Any, clean: _Clean, key: str = "", depth: int = 0) -> Any:
    """``value`` with ``clean`` applied to every text in it, names included; the same object
    when nothing changed. What is not JSON-like is left out."""

    kind = type(value)
    if value is None or kind is bool:
        return value
    if issubclass(kind, str):
        return clean(value, key)
    if kind in (int, float):
        text = str(value)
        cleaned = clean(text, key)
        return value if cleaned == text else cleaned
    if depth < _DEEPEST and issubclass(kind, (list, tuple)):
        items = [_copy(item, clean, key, depth + 1) for item in value]
        return value if all(map(_is, items, value)) else items
    if depth < _DEEPEST and issubclass(kind, dict):
        out: dict[Any, Any] = {}
        for name, item in value.items():
            said = str(name)
            label = clean(said, "")
            out[name if label == said else label] = _copy(item, clean, said, depth + 1)
        same = out.keys() == value.keys() and all(out[name] is value[name] for name in value)
        return value if same else out
    return OMITTED


def _is(one: Any, other: Any) -> bool:
    return one is other


def _calls(calls: Any, change: Callable[[Any, str], Any]) -> Any:
    """Tool calls with ``change`` applied to all but what pairs them with their results."""

    if type(calls) not in (list, tuple):
        return change(calls, "")
    out = [_call(call, change) for call in calls]
    return calls if all(map(_is, out, calls)) else out


def _call(call: Any, change: Callable[[Any, str], Any]) -> Any:
    if not issubclass(type(call), dict):
        return change(call, "")
    out = {}
    for name, item in call.items():
        if name == "function":
            out[name] = _call(item, change)
        else:
            out[name] = item if name in _PAIRING else change(item, name)
    return call if all(out[name] is call[name] for name in call) else out


def _field(message: Any, name: str) -> Any:
    return message.get(name) if issubclass(type(message), dict) else getattr(message, name, None)


def _supported(message: Any) -> bool:
    # By type and not isinstance, which a stand-in object can answer as it likes.
    return issubclass(type(message), (dict, BaseModel))


def _updated(message: Any, update: dict[str, Any]) -> Any:
    if not update:
        return message
    if issubclass(type(message), dict):
        return {**message, **update}
    return message.model_copy(update=update)


def _message(message: Any, clean: _Clean) -> Any:
    if not _supported(message):
        return _omitted(message)
    update: dict[str, Any] = {}
    content, calls = _field(message, "content"), _field(message, "tool_calls")
    said = _copy(content, clean, "content")
    if said is not content:
        update["content"] = said
    if calls is not None:
        asked = _calls(calls, lambda item, name: _copy(item, clean, name))
        if asked is not calls:
            update["tool_calls"] = asked
    return _updated(message, update)


def _omitted(message: Any) -> Any:
    """``message`` with nothing it says: its role, label and the pairing of its calls stay."""

    if not _supported(message):
        from app.services.llm import LLMMessage

        return LLMMessage(role="user", content=OMITTED)
    update: dict[str, Any] = {"content": OMITTED}
    calls = _field(message, "tool_calls")
    if calls is not None:
        update["tool_calls"] = _calls(
            calls, lambda item, _name: "{}" if issubclass(type(item), str) else {}
        )
    return _updated(message, update)


def for_remote(messages: Sequence[Any]) -> list[Any]:
    """``messages`` as a model that does not run on this computer may be sent them; the
    same objects when nothing needed to change.

    Never raises. If the check itself fails, no message is known to be safe (a value it would
    have found in one can stand bare in another), so each is sent without what it says.
    """

    messages = list(messages)
    try:
        if not choices.with_online_models():
            messages = [_message(message, without_memory) for message in messages]
        check = _Check()
        for message in messages:
            _message(message, check.note)
        return [_message(message, check.clean) for message in messages]
    except Exception:  # noqa: BLE001 - and not logged with it: an error can quote the text
        _LOG.warning("outbound_check_failed: every message was sent without its text")
    return [_omitted(message) for message in messages]
