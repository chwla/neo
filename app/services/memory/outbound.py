"""Memory that leaves this computer: what a model elsewhere is sent of it.

Recall already leaves out sensitive memories and anything holding a credential or a standing
permission. This is the last check before a request goes to a model that does not run here:
any ``<memory>`` block that is sensitive or still holds such a value (stored before Neo knew
to refuse it, or written by a path that missed it) is taken out, and the model is told that
some details were withheld, so it neither invents them nor claims to know them.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from typing import Any

from app.services.memory import credentials

_BLOCK = re.compile(r"<memory(?P<attrs>\s[^>]*)?>\n(?P<body>.*?)\n</memory>\n?", re.DOTALL)
_SENSITIVE_DISPLAY = "[sensitive memory]"
WITHHELD_NOTE = (
    "Some remembered details were withheld from this model. Do not guess them; "
    "the person can tell you if they are needed."
)


def _withheld(attrs: str, body: str) -> bool:
    text = html.unescape(body).strip()
    if 'sensitivity="sensitive"' in (attrs or "") or text == _SENSITIVE_DISPLAY:
        return True
    return bool(credentials.PLACEHOLDER in text or credentials.find(text))


def filter_text(text: str) -> tuple[str, int]:
    """``text`` without the memory blocks a remote model may not see, and how many went."""

    if "<memory" not in text:
        return text, 0
    removed = 0

    def drop(match: re.Match[str]) -> str:
        nonlocal removed
        if _withheld(match.group("attrs") or "", match.group("body")):
            removed += 1
            return ""
        return match.group(0)

    filtered = _BLOCK.sub(drop, text)
    if removed:
        filtered = filtered.rstrip("\n") + "\n" + WITHHELD_NOTE
    return filtered, removed


def _content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def for_remote(messages: Sequence[Any]) -> list[Any]:
    """``messages`` as a model that does not run on this computer may be sent them; the
    same objects when nothing needed to change."""

    out: list[Any] = []
    changed = False
    for message in messages:
        content = _content(message)
        if isinstance(content, str) and "<memory" in content:
            filtered, removed = filter_text(content)
            if removed:
                changed = True
                if isinstance(message, dict):
                    message = {**message, "content": filtered}
                else:
                    message = message.model_copy(update={"content": filtered})
        out.append(message)
    return out if changed else list(messages)
