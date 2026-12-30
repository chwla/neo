"""What the person decided about Neo using their apps, kept per profile.

* Which AIs may: one on this computer always, once the switch is on. Online ones and each
  coding app only after a yes, because what an app shows goes to them.
* Apps and websites: never, or without being asked first. Everything else is asked for.
* Whether Neo asks once for an app in a task, or before each step in it.
* Whether Neo may read the words in a picture of a window that does not name its buttons.
* A pause, and how long the steps are kept.

None of it widens what ``policy.py`` allows: an app for passwords stays closed whatever stands
here, and sending, deleting and buying are asked for every time. An answer that cannot be read
is the careful one.
"""

from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from app.core.config import active_profile_database_url
from app.services import chat_prefs

_LOG = logging.getLogger("neo.computer.choices")

ONLINE_KEY = "computer_online_models"
PLANS_KEY = "computer_plans"
PLACES_KEY = "computer_places"
EACH_STEP_KEY = "computer_ask_each_step"
WORDS_KEY = "computer_read_words"
PAUSE_KEY = "computer_paused_until"
KEEP_KEY = "computer_keep_days"

#: The coding apps that can be lent the tools, and who gets what they read.
PLANS = {
    "claude_code": ("Claude Code", "Anthropic"), "codex": ("Codex", "OpenAI"),
    "antigravity": ("Antigravity", "Google"),
}
#: How long the steps of a task are kept, in days. None: as long as its chat.
KEEP = (None, 0, 1, 7, 30)
MOST_PLACES = 200

Rule = Literal["never", "always"]
_SITE = re.compile(r"^[\w-]+(?:\.[\w-]+)+$")

#: Read many times in one step. A profile's answers are read again after this long.
_FRESH_SECONDS = 1.0
_known: dict[tuple[str | None, str], tuple[float, str | None]] = {}


class Unreadable(Exception):
    """What was decided cannot be read just now."""


def _read(key: str) -> str | None:
    where = (active_profile_database_url.get(), key)
    read_at, value = _known.get(where, (float("-inf"), None))
    if time.monotonic() - read_at > _FRESH_SECONDS:
        try:
            value = chat_prefs.get_preference(key)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning("computer_choice_unreadable: %s", key)
            raise Unreadable from exc
        _known[where] = (time.monotonic(), value)
    return value


def _write(key: str, value: str) -> None:
    chat_prefs.set_preference(key, value)
    _known.pop((active_profile_database_url.get(), key), None)


def _yes(key: str) -> bool:
    try:
        return _read(key) == "1"
    except Unreadable:
        return False


# -- who ------------------------------------------------------------------------------------


def with_online_models() -> bool:
    return _yes(ONLINE_KEY)


def with_plan(executor: str) -> bool:
    return executor in PLANS and executor in _plans()


def _plans() -> list[str]:
    try:
        kept = json.loads(_read(PLANS_KEY) or "[]")
    except (Unreadable, ValueError):
        return []
    return [one for one in PLANS if one in kept] if isinstance(kept, list) else []


# -- where ----------------------------------------------------------------------------------


def tidied(name: str) -> str:
    """A name without what nobody sees or says. WhatsApp's starts with an invisible mark."""

    seen = "".join(one for one in name if unicodedata.category(one) != "Cf")
    return re.sub(r"\.(?:app|exe)$", "", " ".join(seen.split()), flags=re.IGNORECASE)


def plain(name: str) -> str:
    """A name as it is compared."""

    return tidied(name).casefold()


def site(text: str) -> str:
    """The website a text names, such as a pasted address, or nothing."""

    text = text.strip()
    try:
        host = (urlsplit(text).hostname or "") if "://" in text else text.split("/")[0]
    except ValueError:
        return ""
    host = host.lower().removeprefix("www.")
    return host if _SITE.match(host) else ""


def places() -> list[dict[str, str]]:
    """The apps and websites with a rule of their own, by name."""

    try:
        kept = json.loads(_read(PLACES_KEY) or "[]")
    except ValueError:
        kept = []
    return [one for one in kept if isinstance(one, dict) and one.get("name")] if (
        isinstance(kept, list)
    ) else []


def _rule(*, name: str = "", app_id: str = "", host: str = "") -> str:
    """The rule for one app or website. "never" wins where two of them fit."""

    found = set()
    for one in places():
        if one.get("kind") == "site":
            fits = bool(host) and (host == one["name"] or host.endswith(f".{one['name']}"))
        else:
            fits = (bool(name) and plain(one["name"]) == plain(name)) or (
                bool(app_id) and one.get("id") == app_id
            )
        if fits:
            found.add(one.get("rule"))
    return "never" if "never" in found else "always" if "always" in found else ""


def closed(name: str = "", app_id: str = "", host: str = "") -> str:
    """Why Neo stays out of this app or website, if the person said so."""

    try:
        never = _rule(name=name, app_id=app_id, host=host.lower().removeprefix("www.")) == "never"
    except Unreadable:
        return "Neo could not read which apps you closed to it, so it used none."
    return f"You told Neo never to use {host or name}." if never else ""


def unasked(place: str) -> bool:
    """Whether ordinary steps there need no question. ``place`` as ``Screen.place`` says it."""

    host, _, app = place.rpartition(" in ")
    try:
        if site(host):
            return _rule(host=host) == "always"
        return _rule(name=app or place) == "always"
    except Unreadable:
        return False


def keep_rule(name: str, rule: Rule | None, *, app_id: str = "", kind: str = "app") -> None:
    """``None`` takes the rule away, and Neo asks again."""

    kept = [
        one for one in places()
        if one.get("kind", "app") != kind or plain(one["name"]) != plain(name)
    ]
    if rule is not None:
        if len(kept) >= MOST_PLACES:
            raise ValueError("That is the most apps and websites Neo can keep a rule for.")
        kept.append({"name": name, "kind": kind, "id": app_id, "rule": rule})
    kept.sort(key=lambda one: plain(one["name"]))
    _write(PLACES_KEY, json.dumps(kept))


# -- how ------------------------------------------------------------------------------------


def each_step() -> bool:
    try:
        return _read(EACH_STEP_KEY) == "1"
    except Unreadable:
        return True


def reads_words() -> bool:
    return _yes(WORDS_KEY)


def paused_until() -> datetime | None:
    try:
        until = datetime.fromisoformat(_read(PAUSE_KEY) or "")
    except ValueError:
        return None
    except Unreadable:
        return datetime.now(UTC) + timedelta(minutes=1)
    return until if until > datetime.now(UTC) else None


def pause(minutes: int) -> None:
    """Nothing for so long. 0 ends the pause."""

    until = datetime.now(UTC) + timedelta(minutes=minutes)
    _write(PAUSE_KEY, until.isoformat() if minutes > 0 else "")


def days_kept() -> int | None:
    try:
        value = _read(KEEP_KEY)
        return int(value) if value else None
    except (Unreadable, ValueError):
        return None


def decide(
    *, online: bool | None = None, plans: dict[str, bool] | None = None,
    each_step: bool | None = None, words: bool | None = None, keep_days: int | None = None,
    keep_with_chat: bool = False,
) -> None:
    """Keep the answers that were given and leave the others as they are."""

    if online is not None:
        _write(ONLINE_KEY, "1" if online else "0")
    if plans is not None:
        now = {**{one: True for one in _plans()}, **plans}
        _write(PLANS_KEY, json.dumps([one for one in PLANS if now.get(one)]))
    if each_step is not None:
        _write(EACH_STEP_KEY, "1" if each_step else "0")
    if words is not None:
        _write(WORDS_KEY, "1" if words else "0")
    if keep_with_chat:
        _write(KEEP_KEY, "")
    elif keep_days is not None:
        if keep_days not in KEEP:
            raise ValueError("Choose one of the times that are offered.")
        _write(KEEP_KEY, str(keep_days))


def everything() -> dict[str, Any]:
    """All of it, for the screen."""

    from app.services.external_agents import own_sandbox

    allowed = _plans()
    until = paused_until()
    return {
        "online": with_online_models(),
        "plans": [
            {"id": one, "name": name, "maker": maker, "allowed": one in allowed}
            for one, (name, maker) in PLANS.items() if own_sandbox.supports(one)
        ],
        "places": places(), "each_step": each_step(), "words": reads_words(),
        "keep_days": days_kept(),
        "paused_until": until.isoformat() if until else None,
    }
