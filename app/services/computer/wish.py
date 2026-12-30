"""Whether a message in an ordinary chat asks for something in the person's own apps.

Nothing starts on this alone: it only decides that the message is for the agent, which has
the tools for it and asks before it uses them.
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from app.services.disclosure import Label, public
from app.services.llm import GenerationCancelled, LLMMessage
from app.services.provider_runtime.scheduler import Preempted
from app.services.search.intent import _may_ask_model
from app.services.search.long_input import decision_text

#: What to say when apps are asked for and the switch is off.
OFFER = (
    "I can do that in your apps, but using this computer is switched off, so nothing has been "
    "done yet. Switch it on in Settings, under Your computer, and ask me again."
)

_ORDER = """You sort messages sent to an assistant that can use the apps on the user's computer.
Return exactly one JSON object and nothing else: {"kind": "order"} or {"kind": "question"} or \
{"kind": "text"}
order: the user tells the assistant to do something in an app or with a file on the computer now, \
or to show them there where to click.
question: the user asks how something is done, what something is, or why.
text: the user wants something written, translated, coded, explained or planned as an answer.
Examples:
USER: <do this in that app>
JSON: {"kind": "order"}
USER: <show me how to do this in that app>
JSON: {"kind": "order"}
USER: <how do I do this in that app?>
JSON: {"kind": "question"}
USER: <write me a message, a script or a list>
JSON: {"kind": "text"}"""

_MAKERS = {"adobe", "google", "microsoft", "mozilla"}
_FRESH_SECONDS = 600.0
_names: tuple[float, re.Pattern[str] | None] = (0.0, None)


def installed() -> set[str]:
    """The apps on this computer, by name."""

    if sys.platform.startswith("linux"):
        from app.services.computer.drivers import linux_apps

        return linux_apps.names()
    if sys.platform != "darwin":
        return set()
    found = set()
    for folder in ("/Applications", "/Applications/Utilities", "/System/Applications",
                   "/System/Applications/Utilities", str(Path.home() / "Applications")):
        try:
            found |= {name[:-4] for name in os.listdir(folder) if name.endswith(".app")}
        except OSError:
            continue
    return found


def by_a_known_maker(name: str) -> bool:
    """"Google Chrome" and "Microsoft Excel" are called by their last word."""

    return name.casefold().split()[0] in _MAKERS


def names_an_app(text: str) -> bool:
    """Whether an app that is on this computer is named, by its whole name."""

    global _names
    read, pattern = _names
    if not read or time.monotonic() - read > _FRESH_SECONDS:
        names = {name.casefold() for name in installed()}
        names |= {name.split()[-1] for name in names if by_a_known_maker(name)}
        wanted = sorted((re.escape(name) for name in names if len(name) > 2), key=len)
        pattern = re.compile(rf"(?<!\w)(?:{'|'.join(reversed(wanted))})(?!\w)") if wanted else None
        _names = (time.monotonic(), pattern)
    return bool(pattern and pattern.search(text.casefold()))


def is_an_order(text: str, *, llm: Any, label: Label) -> bool:
    """One short question to the model. Any doubt or failure means no."""

    asked = decision_text(text)
    if llm is None or not _may_ask_model(text, asked):
        return False
    try:
        said = llm.chat([
            LLMMessage(role="system", content=_ORDER, source_label=public("builtin:app_wish")),
            LLMMessage(role="user", content=asked, source_label=label),
        ], temperature=0.0)
    except (GenerationCancelled, Preempted):  # stopped, not failed: the caller's to handle
        raise
    except Exception:  # noqa: BLE001 - without an answer nothing is started
        return False
    return re.search(r'"kind"\s*:\s*"order"', said or "") is not None
