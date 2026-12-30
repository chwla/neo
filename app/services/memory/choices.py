"""What the person decided about their memory, kept per profile.

* Whether Neo remembers at all. Off saves nothing and uses nothing, and deletes nothing.
* How something new is saved: by itself, after a yes, or only when they ask for it.
* Who may read it: models on this computer always; models elsewhere, and the coding apps
  (Claude Code, Codex and the like), only after a yes.
* Whether a coding app may read what it is told for memories, which uses the person's plan.

The last three are no whenever the answer cannot be read. What a model may not read is taken out
where a request leaves Neo (``outbound.for_remote``), so no feature can forget to ask.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum

from app.core.config import active_profile_database_url
from app.services import chat_prefs

_LOG = logging.getLogger("neo.memory.choices")

ON_KEY = "memory_on"
SAVING_KEY = "memory_saving"
ONLINE_KEY = "memory_share_online"
CODING_APPS_KEY = "memory_share_coding_apps"
PLAN_KEY = "memory_read_with_plan"


#: ``on`` is part of the settings, which one message reads many times over. A profile's answer
#: is read again after this many seconds, for a database that was replaced meanwhile.
_FRESH_SECONDS = 2.0
_on: dict[str | None, tuple[float, bool]] = {}


_managing: ContextVar[bool] = ContextVar("memory_managed_by_its_owner", default=False)


class Saving(StrEnum):
    BY_ITSELF = "by_itself"
    AFTER_YES = "after_yes"
    WHEN_ASKED = "when_asked"


def on() -> bool:
    """Remembering is on until the person turns it off."""

    if _managing.get():
        return True
    profile = active_profile_database_url.get()
    read_at, answer = _on.get(profile, (float("-inf"), False))
    if time.monotonic() - read_at > _FRESH_SECONDS:
        answer = _read(ON_KEY, unreadable="0") != "0"
        _on[profile] = (time.monotonic(), answer)
    return answer


@contextmanager
def managed_by_owner() -> Iterator[None]:
    """For what the person does to their memory themselves: looking, changing, deleting.

    Off means that Neo saves and uses nothing, not that they are shut out of what it holds.
    """

    token = _managing.set(True)
    try:
        yield
    finally:
        _managing.reset(token)


def saving() -> Saving:
    try:
        return Saving(_read(SAVING_KEY, unreadable=Saving.WHEN_ASKED) or Saving.BY_ITSELF)
    except ValueError:
        return Saving.WHEN_ASKED


def with_online_models() -> bool:
    return _read(ONLINE_KEY) == "1"


def with_coding_apps() -> bool:
    return _read(CODING_APPS_KEY) == "1"


def with_plan() -> bool:
    """Whether a coding app may read what it was told for memories, out of the person's plan."""

    return _read(PLAN_KEY) == "1"


def everything() -> dict[str, object]:
    """All of it for the screen; None for a question that was never answered."""

    def answer(key: str) -> bool | None:
        value = _read(key)
        return None if value is None else value == "1"

    return {
        "on": on(), "saving": saving().value,
        "share_online": answer(ONLINE_KEY), "share_coding_apps": answer(CODING_APPS_KEY),
        "read_with_plan": answer(PLAN_KEY),
    }


def decide(
    *, on: bool | None = None, saving: Saving | None = None,
    share_online: bool | None = None, share_coding_apps: bool | None = None,
    read_with_plan: bool | None = None,
) -> None:
    """Keep the answers that were given and leave the others as they are."""

    for key, value in (
        (ON_KEY, on), (ONLINE_KEY, share_online), (CODING_APPS_KEY, share_coding_apps),
        (PLAN_KEY, read_with_plan),
    ):
        if value is not None:
            chat_prefs.set_preference(key, "1" if value else "0")
    if saving is not None:
        chat_prefs.set_preference(SAVING_KEY, Saving(saving).value)
    _on.pop(active_profile_database_url.get(), None)


def _read(key: str, *, unreadable: str | None = None) -> str | None:
    try:
        return chat_prefs.get_preference(key)
    except Exception:  # noqa: BLE001 - an answer that cannot be read is no yes
        _LOG.warning("memory_choice_unreadable: %s", key)
        return unreadable
