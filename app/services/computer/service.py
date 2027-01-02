"""Neo using the person's computer: one task at a time, visible, and stoppable.

The tools of the agent (``agent_core/tools/computer.py``) call this. Whether a step may be
taken has been settled before, by the permission resolver with the rules in ``policy.py``.
"""

from __future__ import annotations

import contextvars
import logging
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.core.paths import in_container
from app.services import chat_prefs
from app.services.computer import choices, policy
from app.services.computer.client import STOPPED, ComputerError, Helper
from app.services.computer.screen import (
    Screen,
    answers,
    changes,
    only_the_cursor,
    settled,
    told,
)

_LOG = logging.getLogger(__name__)
ENABLED_KEY = "computer_control_enabled"

#: The person is at the mouse or the keyboard if they touched either this recently.
HANDS_ON_SECONDS = 1.5
#: How long Neo waits for them to finish in the app it needs.
PATIENCE_SECONDS = 120
#: How long Neo points at something.
SHOW_SECONDS = 120

_HANDS_OFF: contextvars.ContextVar[bool] = contextvars.ContextVar("hands_off", default=False)
_ASKING: contextvars.ContextVar[str] = contextvars.ContextVar("asking", default="")
_ENGINE: contextvars.ContextVar[str] = contextvars.ContextVar("engine", default="")


@contextmanager
def asked_by(session_id: str, engine: str = "") -> Iterator[None]:
    """For which task a call is judged, described or carried out: what Neo saw for another one
    is not there for it. ``engine``: the coding app that does it, if it is not Neo's own AI."""

    before, by = _ASKING.set(session_id), _ENGINE.set(engine)
    try:
        yield
    finally:
        _ASKING.reset(before)
        _ENGINE.reset(by)


CHANGED = "Nothing was done: this looks different now from a moment ago. Look again."
NOT_ON = (
    "Using this computer is switched off. The person can switch it on in Settings, "
    "under Your computer."
)

_NOT_FOR = (
    "{who} does this, so what your apps show would go to {maker}. You have not allowed that. You "
    "can in Settings, under Your computer, or choose an AI that runs on this computer."
)


def unsupported() -> str:
    """Why this installation cannot use the computer, or nothing."""

    if in_container():
        return "Neo runs in Docker here, and from there it cannot reach the computer's apps."
    if not (Path(__file__).parent / "drivers" / f"{driver_name()}.py").exists():
        return "Neo cannot use the apps of this kind of computer yet."
    return ""


def driver_name() -> str:
    return {"darwin": "mac", "win32": "windows"}.get(sys.platform, "linux")


def enabled() -> bool:
    """Off until the person switches it on, for each profile."""

    return not unsupported() and chat_prefs.get_preference(ENABLED_KEY) == "1"


def blocked(engine: str | None = None) -> str:
    """Why this AI may do nothing in the person's apps now, or nothing.

    ``engine``: a coding app, "" for Neo's own AI, None for whoever does the task at hand.
    """

    if why := unsupported():
        return why
    if not enabled():
        return NOT_ON
    if until := choices.paused_until():
        return (
            f"Using this computer is paused until {until.astimezone():%H:%M}. The person can end "
            "the pause in Settings, under Your computer."
        )
    engine = _ENGINE.get() if engine is None else engine
    if engine:
        name, maker = choices.PLANS.get(engine, ("", ""))
        if not name:
            return "This coding app cannot use the apps on this computer. Neo's own AI can."
        return "" if choices.with_plan(engine) else _NOT_FOR.format(who=name, maker=maker)
    from app.services.llm_registry.privacy import model_elsewhere

    maker = model_elsewhere("agent")
    if not maker or choices.with_online_models():
        return ""
    return _NOT_FOR.format(who="An online AI", maker=maker)


def set_enabled(value: bool) -> bool:
    chat_prefs.set_preference(ENABLED_KEY, "1" if value else "0")
    if not value:
        COMPUTER.stop()
    return enabled()


def _said_in(session_id: str) -> list[str]:
    from app.services.agent_core import store

    row = store.get_session(session_id) or {}
    return store.said_by_the_person(session_id) or [str(row.get("objective") or "")]


def to_be_shown(session_id: str) -> bool:
    """Whether the person asked to be shown how, and does the steps with their own hands."""

    from app.services.computer import plain

    return plain.to_be_shown(_said_in(session_id)[-1])


#: Wayland lets no app bring another one forward.
BEHIND = (
    "behind other windows. This desktop does not let Neo bring it to the front: the person can "
    "click it."
)


class Computer:
    """The one computer, so there is one of these. Every task that uses it holds it."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._helper: Helper | None = None
        self._owner: str | None = None
        self._context: contextvars.Context | None = None
        self._screens: dict[str, Screen] = {}
        #: Where the last look was, which is what the numbers in a call mean.
        self._screen: Screen | None = None
        #: What each task has read so far, to notice when it is carried somewhere else.
        self._read: dict[str, set[str]] = {}
        self._apps: dict[str, dict[str, Any]] = {}
        #: Whether the task at work was told what Return does (``tools/computer.py``).
        self.told_about_return = False
        #: Whether it was told that a text of the person's is where it is about to write.
        self.told_about_text = False
        #: How often it was told which lists of a form it left alone.
        self.told_about_choices = 0
        #: Whether it was told that what it is about to send has no text.
        self.told_about_empty = False
        #: Whether the person is to press for themselves, because they said so or because Neo
        #: has pointed at something, and whether the task was told that the steps are theirs.
        self.showing = self.told_about_showing = False
        #: Whether it was told to do the steps itself when it began to point unasked.
        self.told_to_do_it = False
        #: Texts this task saw that give orders to AI assistants.
        self._strangers: list[str] = []
        #: Plain texts this task saw, to tell the person where the words of a message come from.
        self.texts: list[str] = []
        self.borrowed: list[str] = []
        #: What this task did, one line a step, as the results say it.
        self.did: list[str] = []
        #: What stands in the fields this task wrote in, by number.
        self.wrote: dict[int, str | None] = {}
        #: How risky each call was found when it was settled whether it may run.
        self.judged: dict[str, str] = {}

    # -- the helper --------------------------------------------------------------------

    def _running(self) -> Helper:
        with self._lock:
            if self._helper is None or not self._helper.alive:
                # Its numbers went with it.
                self.screen, self._screens = None, {}
                self._helper = Helper(self._stop_pressed)
            return self._helper

    def _call(self, do: str, **details: Any) -> Any:
        return self._running().call(do, **details)

    @property
    def screen(self) -> Screen | None:
        """What this task saw last."""

        return None if _ASKING.get() not in ("", self._owner) else self._screen

    @screen.setter
    def screen(self, seen: Screen | None) -> None:
        self._screen = seen

    @property
    def strangers(self) -> list[str]:
        """The orders to AI assistants this task saw."""

        return [] if _ASKING.get() not in ("", self._owner) else self._strangers

    def permissions(self) -> dict[str, bool]:
        return self._call("status")

    def ask_permission(self, what: str) -> dict[str, bool]:
        return self._call("ask", what=what)

    # -- whose turn it is --------------------------------------------------------------

    def _hold(self, session_id: str) -> None:
        from app.services.agent_core import store
        from app.services.agent_core.types import ACTIVE_STATUSES

        with self._lock:
            if self._owner not in (None, session_id):
                context = self._context or contextvars.copy_context()
                row = context.copy().run(store.get_session, self._owner)
                if row is not None and row["status"] in ACTIVE_STATUSES:
                    raise ComputerError(
                        "Another task is using the computer right now. Try again when it is "
                        "done.", "busy",
                    )
                self._forget(self._owner)
            if self._owner != session_id:
                self._owner, self._context = session_id, contextvars.copy_context()
                self._blank()
                self.told_about_return = self.told_about_text = False
                self.told_about_empty = self.told_about_showing = self.told_to_do_it = False
                self.told_about_choices = 0
                self.showing = to_be_shown(session_id)

    def orders_in(self, session_id: str) -> str:
        """The last text with orders to AI assistants that this task came across, or ""."""

        return self._strangers[-1] if self._owner == session_id and self._strangers else ""

    def request(self) -> str:
        """All that the person said in the task that has the computer."""

        return "\n".join(_said_in(self._owner)) if self._owner else ""

    def _forget(self, session_id: str) -> None:
        self._read.pop(session_id, None)
        if self._owner == session_id:
            self._owner, self._context = None, None
            self._blank()

    def _blank(self) -> None:
        self.screen, self._screens = None, {}
        self.wrote, self.did, self.judged = {}, [], {}
        self._strangers, self.texts, self.borrowed = [], [], []

    def release(self, session_id: str, *, finished: bool = True) -> None:
        """The task ended or is waiting for the person: the sign goes, at once."""

        with self._lock:
            if self._owner != session_id:
                self._read.pop(session_id, None)
                return
            helper = self._helper
            if finished:
                self._forget(session_id)
        if helper is not None and helper.alive:
            try:
                helper.call("sign", seconds=3, text="")
            except ComputerError:
                helper.end()

    def stop(self, session_id: str | None = None) -> None:
        """Ends the helper in the middle of whatever it does. Does not wait for a turn."""

        if session_id is not None and self._owner != session_id:
            return
        helper = self._helper
        if helper is not None:
            helper.end()

    def _stop_pressed(self) -> None:
        """Stop on the sign, or Esc twice: the task ends, not only this step."""

        owner, context = self._owner, self._context
        self.stop()
        if owner is None or context is None:
            return
        from app.services.agent_core.service import AgentCoreService

        try:
            context.copy().run(AgentCoreService().cancel, owner)
        except Exception:
            _LOG.warning("computer_stop_failed session=%s", owner, exc_info=True)

    # -- before a step -----------------------------------------------------------------

    def app(self, name: str) -> dict[str, Any]:
        """The app a name means, as the computer knows it."""

        key = name.strip().casefold()
        if key not in self._apps:
            self._apps[key] = self._call("find", name=name)
        return self._apps[key]

    def selected(self) -> tuple[str, dict[str, Any]]:
        """The app in front and what the person has selected there, if it is not closed to Neo."""

        front = self._call("idle").get("front") or {}
        name, app_id = front.get("name") or "", front.get("id") or ""
        if not name or policy.closed_app(name, app_id):
            return name, {}
        return name, self._running().call("selection", seconds=4, app=app_id or name)

    def item(self, number: Any) -> dict[str, Any] | None:
        if self.screen is None or isinstance(number, bool):
            return None
        try:
            return self.screen.controls.get(int(number))
        except (TypeError, ValueError):
            return None

    def other_screens(self) -> list[Screen]:
        """What this task saw last in the apps that it is not in now."""

        return [seen for seen in self._screens.values()
                if self.screen is None or seen.app != self.screen.app]

    def places(self, session_id: str | None = None) -> set[str]:
        return set(self._read.get(session_id or self._owner or "", ()))

    def _ready(self, session_id: str, app: str, comes_forward: bool = False) -> Helper:
        """Hold the computer, wait for the person's hands, and say on the screen what is on.

        The person may go on in another app, unless a window is about to open over it: what
        they are typing would land there.

        The step has to be done with the helper this returns. Stop ends that one, and a new
        one would do what was stopped.
        """

        if why := blocked():
            raise ComputerError(why, "off")
        self._hold(session_id)
        helper = self._running()
        _not_stopped(session_id)
        helper.call("sign", text=f"Neo is using {app}" if app else "Neo is using this computer")
        until = time.monotonic() + PATIENCE_SECONDS
        waited = False
        while True:
            state = helper.call("idle")
            front = (state.get("front") or {}).get("name")
            if state["seconds"] >= HANDS_ON_SECONDS or (front != app and not comes_forward):
                break
            busy = front or "this computer"
            if time.monotonic() > until:
                raise ComputerError(
                    f"The person is using {busy}. Neo did not want to get in the way.", "busy"
                )
            if not waited:
                helper.call("sign", text=f"Neo waits while you use {busy}")
                waited = True
            time.sleep(0.3)
        if waited:
            helper.call("sign", text=f"Neo is using {app or 'this computer'}")
        return helper

    # -- the steps ---------------------------------------------------------------------

    def look(self, session_id: str, app: str, find: str = "") -> str:
        name = self.app(app)["name"]
        return told(self._see(session_id, name, self._ready(session_id, name)), find)

    def _glance(self, app: str, helper: Helper) -> Screen:
        """What an app shows, before anybody is told."""

        # A browser says what its page shows and whose it is. A picture would not say whose.
        words = choices.reads_words() and driver_name() == "mac" and not policy.is_browser(app)
        screen = Screen.read(helper.call("look", app=app, **({"pictures": True} if words else {})))
        if why := policy.closed(screen):
            self.screen = None
            raise ComputerError(why, "refused")
        return screen

    def _see(self, session_id: str, app: str, helper: Helper) -> Screen:
        return self._saw(session_id, self._glance(app, helper))

    def _saw(self, session_id: str, screen: Screen) -> Screen:
        last = self._screens.get(screen.app)
        if screen.question and last is not None and last.window == screen.window:
            screen = replace(screen, behind=last.behind if last.question else last.items)
        self.screen = screen
        self._screens[screen.app] = screen
        self._read.setdefault(session_id, set()).add(screen.place)
        texts = [str(item["text"]) for item in screen.items if item.get("text")] + [*screen.orders]
        self.texts = list(dict.fromkeys([*self.texts, *texts]))[-300:]
        self._strangers += [text for text in screen.orders if text not in self._strangers]
        return screen

    def _after(self, session_id: str, app: str, before: Screen | None, helper: Helper) -> str:
        """What a step changed. Apps take a moment to show it, some longer than others."""

        for pause in (0.15, 0.35, 0.7):
            time.sleep(pause)
            screen = self._see(session_id, app, helper)
            if before is None or screen.window != before.window or settled(before, screen):
                break
        return changes(before, screen)

    def apps(self) -> str:
        if why := blocked():
            raise ComputerError(why, "off")
        names = [app["name"] for app in self._call("apps") if not policy.closed_app(
            app["name"], app["id"]
        )]
        return f"Open now: {', '.join(names)}. Name one to look at it, or open another."

    @contextmanager
    def hands_off(self, on: bool) -> Iterator[None]:
        """While this holds, nothing is opened, pressed or written."""

        before = _HANDS_OFF.set(on)
        try:
            yield
        finally:
            _HANDS_OFF.reset(before)

    def _may_act(self) -> None:
        if _HANDS_OFF.get():
            raise ComputerError(CHANGED, "changed")

    def open(self, session_id: str, kind: str, target: str) -> str:
        wanted = self.app(target) if kind == "app" else {}
        target = wanted.get("name", target)
        self._may_act()
        helper = self._ready(session_id, wanted.get("name", ""), comes_forward=True)
        done = helper.call("open", kind=kind, target=target, seconds=30)
        self._apps.clear()  # it is running now
        front = done.get("app") or {}
        app, said = front.get("name"), f"Opened {done['opened']}."
        if done.get("behind"):
            said = f"{done['opened']} was open already, {BEHIND}"
        if not app or policy.closed_app(app, front.get("id", "")):
            return said
        # Only what was asked for is told. Another window may have come up at that moment, and
        # nobody was asked whether Neo may read that one.
        if kind != "app":
            shown = self._shown(session_id, kind, target, app, helper)
        elif app.casefold() == target.casefold() or front.get("id") == wanted.get("id"):
            shown = self._after(session_id, app, None, helper)
        else:
            shown = ""
        return f"{said}\n{shown}" if shown else (
            f"{said} It cannot be seen yet. Look at the app it opened in, with computer_look."
        )

    def _shown(self, session_id: str, kind: str, target: str, app: str, helper: Helper) -> str:
        """The page or file that was opened, once ``app`` shows it. A page comes up in a window
        that was there already, and for a moment that still shows the page before."""

        for pause in (0.15, 0.35, 0.7, 1.0, 1.5):
            time.sleep(pause)
            try:
                screen = self._glance(app, helper)
            except ComputerError as exc:
                if exc.kind == "stopped":
                    raise
                continue
            if policy.is_it(screen, kind, target):
                return changes(None, self._saw(session_id, screen))
        return ""

    def act(
        self, session_id: str, do: str, did: str, *, app: str = "", shown: str | None = None,
        **details: Any,
    ) -> str:
        """One step in an app: ``did`` says it in words, and then follows what it changed.

        A model that only sees the window afterwards does not know that its message went out,
        and sends it again. ``shown``: what the person was told would go out with this step.
        """

        name = self.app(app)["name"] if app else self.screen.app
        self._may_act()
        helper = self._ready(session_id, name)
        before = self._screens.get(name)
        if app:
            details["app"] = name
            self._check_place(name, details.get("keys"), details.get("path"), helper)
        elif do == "type" and details.get("enter"):
            self._check_place(name, "return", None, helper)
        if shown is not None and (goes := policy.what_goes(now := self._glance(name, helper))) != (
            shown
        ):
            self._saw(session_id, now)
            other = [line for line in goes.split("\n") if line and line not in shown.split("\n")]
            raise ComputerError(
                f"Nothing was sent: what stands in {name} now is not what the person was shown"
                f" ({'; '.join(other)[:300] or 'something is gone'}). Do the same again if it "
                "should go like this.", "changed"
            )
        helper.call(do, seconds=60 if do == "type" else 15, **details)
        self.did.append(did)
        try:
            said = f"{did}\n{self._after(session_id, name, before, helper)}"
        except ComputerError as exc:
            if exc.kind == "stopped":
                raise
            return f"{did}\nWhat the app shows now could not be read: {exc}"  # it was done
        if do == "type" and (item := self.item(details["number"])):
            stood = before.controls.get(item["id"]) if before is not None else None
            if not (stood and stood.get("value")) or stood["value"] != item.get("value"):
                self.wrote[item["id"]] = item.get("value")  # else nothing of it arrived
        return said


    def show(self, session_id: str, number: int, name: str, note: str) -> str:
        """Point at a control and wait until the person has used it. Presses nothing."""

        self.showing = True
        app, before = self.screen.app, self.screen
        field = self.item(number)["role"] in {"text field", "text area", "search field"}
        helper = self._ready(session_id, app, comes_forward=True)
        helper.call("open", kind="app", target=app, seconds=30)
        do = "write into" if field else "press"
        helper.call("sign", text=f"Your turn: {do} {name}")
        until = time.monotonic() + SHOW_SECONDS
        looked = time.monotonic()
        try:
            state = helper.call("mark", number=number, note=note, fresh=True)
            stood = state.get("value")
            while time.monotonic() < until:
                time.sleep(0.25)
                _not_stopped(session_id)
                state = helper.call("mark", number=number, note=note)
                if not state["there"]:
                    break
                if field:
                    if state["value"] != stood and helper.call("idle")["seconds"] >= 1.5:
                        break
                elif state["pressed"]:
                    break
                elif state["pressed"] is None and time.monotonic() - looked > 1.5:
                    looked = time.monotonic()  # nobody saw the press, so by what it changed
                    if not only_the_cursor(before, self._glance(app, helper)):
                        break
            else:
                return (
                    f"You pointed at {name} in {app}. The person has not used it yet. Stop here "
                    "and tell them in one sentence what to do, or point at it again to go on "
                    "waiting."
                )
        finally:
            if helper.alive:
                helper.call("mark")
        did = f"The person was shown {name} in {app}" + (
            ", and it is no longer there." if not state["there"]
            else " and wrote into it." if field
            else " and pressed it." if state["pressed"] else ", and the window changed."
        )
        self.did.append(did)
        return f"{did}\n{self._after(session_id, app, before, self._ready(session_id, app))}"

    def _check_place(self, app: str, keys: str | None, path: str | None, helper: Helper) -> None:
        """A key or a menu goes to whatever is in the app now, which may be a page that Neo does
        not use, a field for a password, or a question that came up a moment ago."""

        if keys and policy.only_moves(keys) and not policy.is_browser(app):
            return
        seen = self._screens.get(app)
        try:
            now = self._glance(app, helper)
        except ComputerError as exc:
            if exc.kind in {"refused", "stopped", "locked", "permission"}:
                raise
            return  # it has no window, and a menu can open one
        if policy.writes(keys, path) and any(
            item["role"] == "password field" and item.get("focused")
            for item in now.controls.values()
        ):
            raise ComputerError(
                "The cursor is in a field for a password. Only the person fills that in.", "refused"
            )
        # Return presses the first button of a question. That was judged on what Neo saw last.
        if keys and not policy.only_moves(keys) and now.question and not (
            seen and seen.question and answers(seen) == answers(now)
        ):
            raise ComputerError(CHANGED, "changed")


def _not_stopped(session_id: str) -> None:
    from app.services.agent_core import store

    row = store.get_session(session_id)
    if row is not None and row["status"] == "cancelled":
        raise ComputerError(STOPPED, "stopped")


COMPUTER = Computer()
