"""Neo's icon and its small window: what the server and the program with the icon tell each other.

The program (``app/desk``) starts the server and holds the two ends of a pipe to it, so there is
no address or secret that something else on the computer could use. Without that program, as when
Neo was started in a terminal, none of this is there.

The small window shows Neo as the person has it open in the browser: with that very session, so
it opens nothing for anyone who is not signed in, and signing out there ends it here.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

from app.services import chat_prefs
from app.services.computer import policy, service
from app.services.computer.client import ComputerError

_LOG = logging.getLogger(__name__)

SHORTCUT_KEY = "desk_shortcut"
TAKES_KEY = "desk_takes_selection"
#: What can be chosen, the first one being what is offered. Windows keeps Alt+Space for itself.
SHORTCUTS = {
    "darwin": ("alt+space", "ctrl+alt+space", "shift+cmd+space"),
    "win32": ("ctrl+alt+space", "ctrl+shift+space", "alt+shift+space"),
}
#: How long an address for the small window is good for. It opens once.
TICKET_SECONDS = 60.0
#: How long Neo may take to open in the browser and begin to listen.
TALK_SECONDS = 20.0
#: A longer text belongs in a file.
MOST_TEXT = 200_000
#: How long the page waits for the text. A slow app must not hold up the first words.
READ_SECONDS = 2.5

NO_RIGHT = (
    "To take along what you have selected, Neo needs to be allowed under Accessibility in your "
    "system's settings. Until then copy it and paste it here."
)


class _Asked:
    """One call for the small window: in which session, and what was selected then."""

    def __init__(self, token: str) -> None:
        self.token, self.read, self.found = token, threading.Event(), {}


class Desk:
    """The one program with the icon, seen from the server."""

    def __init__(self) -> None:
        self._write: Callable[[dict[str, Any]], None] | None = None
        self._lock = threading.Lock()
        self._token, self._still = "", lambda: False
        self._within: Callable[[], Any] | None = None
        self._tickets: dict[str, tuple[str, float]] = {}
        self._talks: dict[str, tuple[str, float]] = {}
        self._takes = False
        self._asked = _Asked("")
        #: What a second start of Neo shows to be let in (``app/desk/found.py``).
        self.key = ""
        #: Why the shortcut does not work, in words for the settings page.
        self.problem = ""

    @property
    def there(self) -> bool:
        return self._write is not None

    def attach(self, write: Callable[[dict[str, Any]], None] | None) -> None:
        self._write = write

    def tell(self, **message: Any) -> None:
        if self._write is None:
            return
        try:
            self._write(message)
        except (OSError, ValueError):
            self._write = None  # it is gone

    # -- from the page ------------------------------------------------------------------

    def here(self, token: str, still: Callable[[], bool], within: Callable[[], Any]) -> None:
        """Neo is open in the browser with this session: the one the small window shares.

        ``still``: whether it is signed in yet. ``within``: enters its profile's storage.
        """

        with self._lock:
            if token != self._token:
                self._asked = _Asked(token)  # what was selected for the one before is not for them
            self._token, self._still, self._within = token, still, within
        self._takes = takes_selection()
        self.tell(shortcut=shortcut())

    def session_for(self, ticket: str) -> str:
        """The session an address was made for, once."""

        with self._lock:
            token, until = self._tickets.pop(ticket, ("", 0.0))
        return token if time.monotonic() < until else ""

    def wants_to_talk(self, token: str) -> str:
        """The small window's microphone button. It has no microphone on a Mac, so Neo opens in the
        browser and listens there. Any website could open that address too, and so it carries
        something only the small window was given."""

        ticket, now = secrets.token_urlsafe(24), time.monotonic()
        with self._lock:
            self._talks = {key: one for key, one in self._talks.items() if one[1] > now}
            self._talks[ticket] = (token, now + TALK_SECONDS)
        return ticket

    def may_talk(self, ticket: str, token: str) -> bool:
        """Whether that was asked for just now, in this session. True once."""

        with self._lock:
            asked, until = self._talks.pop(ticket, ("", 0.0))
        return bool(token) and asked == token and time.monotonic() < until

    def taken(self, token: str) -> dict[str, str]:
        """What was selected when the small window was asked for. Told once, to its session."""

        asked = self._asked
        if not token or token != asked.token or not asked.read.wait(READ_SECONDS):
            return {}
        with self._lock:
            # Called for again, or somebody else signed in, while this was waiting.
            if asked is not self._asked or token != self._token:
                return {}
            found, asked.found = asked.found, {}
        return found

    # -- from the program with the icon ---------------------------------------------------

    def heard(self, message: dict[str, Any]) -> None:
        if message.get("ask"):
            self.ask()
        elif "shortcut" in message:
            self.problem = "" if message["shortcut"] else (
                "Another app already uses this shortcut. Choose another one."
            )

    def ask(self) -> None:
        """The person wants the small window."""

        with self._lock:
            token, still, within = self._token, self._still, self._within
            asked = self._asked = _Asked(token)
        if not token or not still():
            asked.read.set()
            self.tell(browser="/")  # to sign in there
            return
        ticket = secrets.token_urlsafe(24)
        with self._lock:
            now = time.monotonic()
            self._tickets = {key: one for key, one in self._tickets.items() if one[1] > now}
            self._tickets[ticket] = (token, now + TICKET_SECONDS)
        threading.Thread(
            target=self._look, args=(asked, within), name="neo-desk-selection", daemon=True
        ).start()
        if self._takes and sys.platform != "darwin":
            # Its window comes in front of the app there. On a Mac it leaves the app in front.
            asked.read.wait(READ_SECONDS / 2)
        self.tell(window=f"/api/desk/enter/{ticket}", who=_short(token))

    def _look(self, asked: _Asked, within: Callable[[], Any]) -> None:
        try:
            if self._takes:
                with within():
                    asked.found = selected()
        except Exception:  # noqa: BLE001 - the window works without it
            _LOG.warning("desk_selection_failed", exc_info=True)
        asked.read.set()


DESK = Desk()


def _short(token: str) -> str:
    """Tells the program whether the window still shows the same session, and nothing else."""

    return hashlib.sha256(b"desk" + token.encode()).hexdigest()[:16]


def shortcut() -> str:
    """The chosen keys, or nothing: off until the person switches it on."""

    chosen = chat_prefs.get_preference(SHORTCUT_KEY) or ""
    return chosen if chosen in _possible() else ""


def takes_selection() -> bool:
    return (chat_prefs.get_preference(TAKES_KEY) or "1") == "1" and not service.unsupported()


def _possible() -> tuple[str, ...]:
    return SHORTCUTS.get(sys.platform, ())


def _allowed() -> bool | None:
    """Whether the system lets Neo read what is selected. Unknown until somebody wants it."""

    if not DESK.there or not takes_selection() or (_possible() and not shortcut()):
        return None
    try:
        return bool(service.COMPUTER.permissions().get("control"))
    except ComputerError:
        return None


def state(*, look: bool = False) -> dict[str, Any]:
    """``look``: ask the system too, which starts the helper."""

    chosen = shortcut()
    return {
        "system": service.driver_name(), "allowed": _allowed() if look else None,
        "there": DESK.there, "shortcuts": list(_possible()), "shortcut": chosen,
        "problem": DESK.problem if chosen else "", "takes_selection": takes_selection(),
        "can_take": not service.unsupported(),
    }


def decide(*, keys: str | None = None, takes: bool | None = None) -> None:
    if keys is not None:
        if keys and keys not in _possible():
            raise ValueError("Neo does not know this shortcut.")
        chat_prefs.set_preference(SHORTCUT_KEY, keys)
        DESK.problem = ""
    if takes is not None:
        chat_prefs.set_preference(TAKES_KEY, "1" if takes else "0")


def selected() -> dict[str, str]:
    """The text that is selected in the app in front, or why there is none.

    The person asks for it by opening the small window, so it does not take the switch that lets
    Neo use the apps by itself. What is closed to Neo there is closed here too.
    """

    if service.unsupported():
        return {}
    try:
        app, read = service.COMPUTER.selected()
    except ComputerError as exc:
        return {"why": NO_RIGHT} if exc.kind == "permission" else {}
    text = str(read.get("text") or "")
    if not text.strip():
        return {}
    if why := policy.closed_page(read["address"]) if read.get("address") else "":
        return {"why": why}
    if len(text) > MOST_TEXT:
        return {"why": "What you selected is very long. Save it as a file and attach that."}
    return {"app": app, "text": text}
