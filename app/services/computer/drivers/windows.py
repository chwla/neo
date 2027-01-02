"""The apps of a Windows computer, through the UI Automation every window offers.

Reading, pressing, menus and most typing go through that service and leave the mouse and the
keyboard to the person. Some fields only take keys; then the window comes to the front for as
long as it takes. See ``mac.py`` for what each operation promises; this one keeps the same
promises. Windows itself keeps Neo away from programs that run as administrator.
"""

from __future__ import annotations

import difflib
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager

import windows_apps
import windows_com
import windows_screen as screen
import windows_uia as uia
from windows_com import ComError
from windows_uia import Node

MAX_ELEMENTS = 350
MAX_NODES = 4000


class Failed(Exception):
    """Said to the model and the person. ``kind`` as in ``client.ComputerError``."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


_system: list[uia.Automation] = []


def _windows() -> uia.Automation:
    if not _system:
        windows_com.begin()
        _system.append(uia.Automation())
    return _system[0]


# -- the apps ---------------------------------------------------------------------------

#: Windows of the desktop itself.
_DESKTOP = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd", "neosign",
            "topleveldwindowforoverflowxamlisland", "xaml_windowedpopupclass"}
_NOT_APPS = {"textinputhost.exe", "shellexperiencehost.exe", "searchhost.exe", "searchapp.exe",
             "startmenuexperiencehost.exe", "lockapp.exe", "logonui.exe"}
_FRAME = "applicationframewindow"
#: Whatever is typed into these is run.
_CONSOLES = {"consolewindowclass", "cascadia_hosting_window_class", "pseudoconsolewindow"}

_names: dict[tuple[int, int], tuple[str, str]] = {}


def _belongs_to(window: dict) -> tuple[str, str]:
    """The name and the id of the app behind a window. Remembered, because it takes a moment."""

    framed = window["class"] == _FRAME
    which = (window["pid"], window["handle"] if framed else 0)
    if which not in _names:
        name, app_id = windows_apps.name_and_id(window["pid"], window["handle"], framed)
        _names[which] = (name or window["title"], app_id or name.casefold())
    name, app_id = _names[which]
    return name, f"terminal:{app_id}" if window["class"] in _CONSOLES else app_id


def _running() -> list[dict]:
    """The apps with a window, the one in front first."""

    front, apps = screen.in_front(), {}
    for window in screen.windows():
        if window["class"] in _DESKTOP or not window["title"] and not window["owner"]:
            continue
        name, app_id = _belongs_to(window)
        if app_id in _NOT_APPS or not name:
            continue
        app = apps.setdefault((window["pid"], app_id.removeprefix("terminal:")), {
            "name": name, "id": app_id, "pid": window["pid"], "front": False, "windows": []})
        app["windows"].append(window)
        if window["handle"] == front:
            app["front"] = True
    return sorted(apps.values(), key=lambda app: not app["front"])


def _plain(app: dict) -> dict:
    return {key: app[key] for key in ("name", "id", "pid", "front") if key in app}


def running_apps() -> list[dict]:
    return [_plain(app) for app in _running()]


def _find_app(wanted: str | None) -> dict:
    apps = _running()
    if not wanted:
        found = next((app for app in apps if app["front"]), None)
        if found is None:
            raise Failed("No app is open. Open one first.", "gone")
        return found
    key_ = wanted.strip().casefold()
    for test in (
        lambda app: key_ in (app["name"].casefold(), app["id"].casefold()),
        lambda app: app["name"].casefold().startswith(key_),
        lambda app: key_ in app["name"].casefold(),
    ):
        found = next((app for app in apps if test(app)), None)
        if found:
            return found
    names = ", ".join(app["name"] for app in apps) or "nothing"
    raise Failed(f"{wanted} is not open. Open now: {names}.", "gone")


def _entry(name: str) -> dict:
    key_, apps = name.strip().casefold(), windows_apps.installed()
    for test in (
        lambda known: known == key_, lambda known: known.startswith(key_),
        lambda known: key_ in known,
    ):
        for app in apps:
            stem = app["id"].removesuffix(".exe") if app["path"] else ""
            if key_ and any(test(said) for said in (app["name"].casefold(), stem) if said):
                return app
    near = difflib.get_close_matches(name, [app["name"] for app in apps], 5, 0.5)
    raise Failed(
        f"This computer has no app called {name}."
        + (f" Close: {', '.join(near)}." if near else ""), "gone",
    )


def find(name: str) -> dict:
    """The app a person means by a name, open or not."""

    try:
        return {**_plain(_find_app(name)), "open": True}
    except Failed:
        app = _entry(name)
        return {"name": app["name"], "id": app["id"], "open": False}


def open_thing(kind: str, target: str) -> dict:
    """Open an app, a file or a web page, as a double click would."""

    running = _running()
    before = {window["handle"]: window["title"] for app in running for window in app["windows"]}
    pids = {app["pid"] for app in running}
    if kind == "app":
        try:
            app = _find_app(target)
            _to_front(app)
            return {"opened": app["name"], "app": _plain(app)}
        except Failed:
            entry = _entry(target)
    try:
        if kind == "app":
            windows_apps.start(entry["own"])
        else:
            windows_apps.show(target)
    except (OSError, TimeoutError) as exc:
        raise Failed(f"This computer could not open {target}.", "gone") from exc
    name = entry["name"] if kind == "app" else target
    app = _new_window(before, entry if kind == "app" else None, 12 if kind == "app" else 4, pids)
    return {"opened": name, "app": _plain(app) if app else None}


def _new_window(before: dict, entry: dict | None, seconds: float, pids: set[int]) -> dict | None:
    """The app that shows something new. A page opens in a window that was there already."""

    start = time.monotonic()
    while (waited := time.monotonic() - start) < seconds:
        for app in _running():
            fresh = any(before.get(one["handle"]) != one["title"] for one in app["windows"])
            # Some start another program, which has a name of its own. A program that was there
            # before is not that one: mail that comes in changes a title too.
            if fresh and (entry is None or app["id"] == entry["id"] or (
                waited > 2.5 and app["pid"] not in pids
            )):
                return app
        time.sleep(0.1)
    return None


# -- looking ----------------------------------------------------------------------------

_BUTTON, _CHECKBOX, _CHOICE, _FIELD, _LINK, _PICTURE, _LINE = (
    50000, 50002, 50003, 50004, 50005, 50006, 50007)
_MENU, _MENU_BAR, _MENU_ITEM, _RADIO, _BAR, _SLIDER, _STEPPER = (
    50009, 50010, 50011, 50013, 50014, 50015, 50016)
_TAB, _WORDS, _TREE_LINE, _CUSTOM, _GROUP, _THUMB, _TABLE_LINE, _DOCUMENT = (
    50019, 50020, 50024, 50025, 50026, 50027, 50029, 50030)
_SPLIT, _WINDOW, _PANE, _COLUMN, _TITLE, _LISTS = 50031, 50032, 50033, 50035, 50037, {50028, 50036}

_ROLES = {
    _CHECKBOX: "checkbox", _CHOICE: "menu button", _LINK: "link", _MENU_ITEM: "menu item",
    _RADIO: "option", _SLIDER: "slider", _STEPPER: "stepper", _TAB: "option", _SPLIT: "button",
}
#: What only holds a window together.
_SKIPPED = {_MENU_BAR, _TITLE, _BAR, _THUMB}
_LEAVES = {"button", "link", "checkbox", "option", "menu button", "switch", "menu item"}
#: Without a name of their own, they are called by the words inside them.
_BY_WORDS = {"row", "cell", "button", "link", "menu button", "option", "switch"}
_ENGINES = {"chrome", "gecko", "webview", "internetexplorer"}
_PAGE = re.compile(r"^(https?|file|about|edge|chrome|brave|vivaldi|opera|moz-extension|"
                   r"chrome-extension|view-source):", re.I)
_DIRECTION = re.compile("[\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069\\ufffc]")


class Element:
    """A control as it was when Neo looked, so that it can be checked before it is used."""

    def __init__(self, node: Node, kind: str, name: str, app: dict, window: int,
                 in_page: bool, scroller) -> None:
        self.element, self.role, self.kind, self.name = (
            node.element, node.fact(uia.TYPE), kind, name)
        self.app, self.window, self.in_page, self.scroller = app, window, in_page, scroller
        self.had_it = False  # whether it said that it has the cursor, when Neo put it there


_seen: dict[int, Element] = {}
_numbers: dict[tuple, tuple[int, str]] = {}
_seen_window: tuple[int, str] = (0, "")
_last_number = 0


def _number_for(before: dict, node: Node, name: str) -> int:
    """The number a control already has, or a new one. A number never means two controls."""

    global _last_number
    which = (node.ref, node.fact(uia.TYPE))
    number, called = before.get(which, (0, None))
    if not node.ref or called != name:
        _last_number += 1
        number = _last_number
    _numbers[which] = (number, name)
    return number


def _short(value, limit: int, lines: bool = False) -> str:
    text = _DIRECTION.sub("", value) if isinstance(value, str) else ""
    rows = [" ".join(row.split()) for row in (text.splitlines() if lines else [text])]
    text = "\n".join(rows).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _many_lines(node: Node) -> bool:
    place = node.fact(uia.PLACE) or [0, 0, 0, 0]
    return (
        "multiline=true" in (node.fact(uia.STATE_NOTE) or "")
        or "richedit" in (node.fact(uia.CLASS) or "").casefold()
        or place[3] > 56 * screen.scale() or "\n" in (node.fact(uia.VALUE) or "").strip()
        or screen.takes_lines(node.fact(uia.HANDLE) or 0)
    )


def _is_page(node: Node) -> bool:
    return node.fact(uia.TYPE) == _DOCUMENT and (
        (node.fact(uia.FRAMEWORK) or "").casefold() in _ENGINES)


def _kind(node: Node) -> str | None:
    role = node.fact(uia.TYPE)
    if role == _FIELD:
        if node.fact(uia.PASSWORD):
            return "password field"
        if node.fact(uia.CAN_WRITE) and node.fact(uia.READ_ONLY):
            return None
        return "text area" if _many_lines(node) else "text field"
    if role == _DOCUMENT:
        written_in = node.fact(uia.FOCUSABLE) and not _is_page(node) and not (
            node.fact(uia.CAN_WRITE) and node.fact(uia.READ_ONLY))
        return "text area" if written_in else None
    if role == _BUTTON:
        return "switch" if node.fact(uia.CAN_TOGGLE) else "button"
    if role in {_LINE, _TREE_LINE, _TABLE_LINE}:
        if role == _TABLE_LINE and node.fact(uia.CAN_WRITE):
            return "cell"
        return "row" if node.fact(uia.CAN_SELECT) or node.fact(uia.CAN_INVOKE) else None
    if role in {_CUSTOM, _GROUP, _PANE, _COLUMN, _PICTURE, _WORDS}:
        usable = node.fact(uia.CAN_INVOKE) and node.fact(uia.NAME)
        return "button" if usable and (role == _COLUMN or node.fact(uia.FOCUSABLE)) else None
    return _ROLES.get(role)


def _all(node: Node) -> Iterator[Node]:
    yield node
    for child in node.children:
        yield from _all(child)


def _own_name(node: Node) -> str:
    """Without the key that menus write behind it."""

    return (node.fact(uia.NAME) or "").split("\t", 1)[0]


def _name_of(node: Node, kind: str | None) -> str:
    for value in (_own_name(node), node.fact(uia.HELP)):
        if isinstance(value, str) and value.strip():
            return _short(value, 120)
    if kind in _BY_WORDS and node.fact(uia.TYPE) != _TAB:  # a tab holds its whole page
        words, pictures = [], []
        for part in _parts(node, 30):
            said = _own_name(part) or (
                part.fact(uia.VALUE) if part.fact(uia.TYPE) == _FIELD else "") or ""
            (pictures if part.fact(uia.TYPE) == _PICTURE else words).append(said)
        said = " ".join(filter(None, words)) or " ".join(filter(None, pictures))
        return _short(said, 120)
    return ""


def _parts(node: Node, most: int) -> list[Node]:
    found: list[Node] = []
    for part in _all(node):
        if part is not node:
            found.append(part)
        if len(found) >= most:
            break
    return found


def _asks_first(window: dict) -> bool:
    """Whether this window keeps the person from going on in the one behind it."""

    return bool(window["owner"]) and not screen.takes_input(window["owner"])


def _window_of(app: dict) -> dict | None:
    """The window to work in: a question first, then the one in front."""

    windows = [one for one in app["windows"] if not one["small"]]
    asking = next((one for one in windows if _asks_first(one)), None)
    return asking or next((one for one in windows if screen.takes_input(one["handle"])), None) or (
        next(iter(windows), None))


def _read_window(window: dict, app: dict) -> Node:
    try:
        return _windows().window(window["handle"])
    except ComError as exc:
        if windows_apps.runs_as_administrator(app["pid"]):
            raise Failed(
                f"{app['name']} runs as administrator, and Windows lets no other app use it. "
                "Tell the user.", "refused",
            ) from exc
        raise Failed(f"{app['name']} does not answer right now.", "busy") from exc


def look(app: str | None = None) -> dict:
    """What is in the front window of an app: its text, and its controls with a number."""

    global _seen_window
    found = _find_app(app)
    window = _window_of(found)
    before = dict(_numbers)
    _seen.clear()
    _numbers.clear()
    result = {"app": _plain(found), "window": None, "items": [], "cut": False, "menus": []}
    if window is None:
        return result
    top = _read_window(window, found)
    if not top.children and windows_apps.runs_as_administrator(found["pid"]):
        raise Failed(f"{found['name']} runs as administrator, and Windows lets no other app use "
                     "it. Tell the user.", "refused")
    result["window"] = _short(window["title"], 160)
    _seen_window = (window["handle"], result["window"])
    asked = _question_inside(top)
    result["question"] = _asks_first(window) or asked is not None
    pages = [node for node in _nodes(top) if _is_page(node)]
    result["address"] = _address(pages)
    bar = _menu_bar(top)
    result["menus"] = list(_choices(bar)) if bar else []
    ends = {"up": False, "down": False, "sure": False}
    _tell(asked or top, _plain(found), window["handle"], result, before, ends)
    result["more"] = (
        "both" if ends["up"] and ends["down"] else "up" if ends["up"]
        else "down" if ends["down"] else "none" if ends["sure"] and not result["cut"] else None
    )
    return result


def _address(pages: list[Node]) -> str | None:
    return next((address for page in pages if _PAGE.match(
        address := page.fact(uia.VALUE) or "")), None)


def _nodes(top: Node) -> list[Node]:
    found = []
    for node in _all(top):
        found.append(node)
        if len(found) >= MAX_NODES:
            break
    return found


def _question_inside(top: Node) -> Node | None:
    """A question that an app draws in its own window, over everything else."""

    for node in _parts(top, 400):
        if node.fact(uia.TYPE) == _WINDOW and (node.fact(uia.MODAL) or node.fact(uia.DIALOG)):
            return node
    return None


def _scrolled(node: Node, ends: dict) -> bool:
    """Whether this part can be scrolled, and where it goes on."""

    if not node.fact(uia.CAN_SCROLL):
        return False
    ends["sure"] = True
    if not node.fact(uia.SCROLLS):
        return False
    where = node.fact(uia.SCROLLED)
    if isinstance(where, float) and where >= 0:
        ends["up"] |= where > 0.5
        ends["down"] |= where < 99.5
    return True


def _tell(top: Node, app: dict, window: int, result: dict, before: dict, ends: dict) -> None:
    items, stack, looked_at = result["items"], [(top, False, None)], 0
    while stack:
        node, in_page, scroller = stack.pop()
        looked_at += 1
        if len(items) >= MAX_ELEMENTS or looked_at > MAX_NODES:
            result["cut"] = True
            return
        role = node.fact(uia.TYPE)
        if role in _SKIPPED:
            continue
        in_page = in_page or _is_page(node)
        if _scrolled(node, ends):
            scroller = node.element
        kind, children = _kind(node), node.children
        if kind:
            name = _name_of(node, kind)
            number = _number_for(before, node, name)
            _seen[number] = Element(node, kind, name, app, window, in_page, scroller)
            items.append({
                "id": number, "role": kind, "name": name,
                "value": None if kind == "password field" else _shown(node, kind),
                "off": node.fact(uia.ENABLED) is False,
                "focused": bool(node.fact(uia.FOCUSED)),
                "selected": bool(node.fact(uia.CAN_SELECT) and node.fact(uia.SELECTED)),
                "search": "search" in name.casefold() and kind == "text field",
            })
            if kind in {"password field", "text area"}:
                children = []
            elif kind in _LEAVES and role != _TAB:  # a list can hold its search field
                children = [c for c in children if any(
                    _kind(one) in {"text field", "text area"} for one in _parts(c, 40) or [c])]
            elif kind in {"row", "cell"} and name:
                children = [c for c in children if any(
                    _kind(one) in _LEAVES | {"text field"} for one in [c, *_parts(c, 40)])]
        elif role in {_WORDS, _PICTURE, _FIELD, _LINE, _TABLE_LINE, 50012, 50022, 50017}:
            words = _short(_own_name(node), 400)
            if role == _FIELD or not words:
                words = _short(f"{words} {_short(node.fact(uia.VALUE), 400)}", 400)
            if words and not (items and items[-1].get("text") == words):
                items.append({"text": words})
        stack += [(child, in_page, scroller) for child in reversed(children)]


def _shown(node: Node, kind: str) -> str | None:
    if kind in {"checkbox", "switch"}:
        return {0: "off", 1: "on"}.get(node.fact(uia.TOGGLED))
    if kind == "option":
        return "on" if node.fact(uia.SELECTED) else "off"
    if kind in {"slider", "stepper"}:
        number = node.fact(uia.NUMBER)
        return f"{number:g}" if isinstance(number, float) else None
    if kind == "text area":
        text = node.fact(uia.VALUE)
        if not text and node.fact(uia.CAN_READ):
            text = uia.read(node.element, 700)
        return _short((text or "").replace("\r\n", "\n").replace("\r", "\n"), 600, True) or None
    if kind in {"text field", "menu button", "cell"}:
        return _short(node.fact(uia.VALUE), 200) or None
    return None


# -- doing ------------------------------------------------------------------------------


def _again(number: int, careful: bool = False, to_use: bool = True) -> Element:
    """The control Neo saw under this number, if it is still that control (see ``mac.py``)."""

    window, title = _seen_window
    if careful and window and _short(screen.title_of(window), 160) != title:
        raise Failed("The window changed since Neo looked. Look again.", "changed")
    element = _seen.get(number)
    if element is None:
        raise Failed(f"There is no control {number} in the last look. Look again.", "changed")
    try:
        now = _windows().now(element.element)
        if not _own_name(now).strip() and element.kind in _BY_WORDS:
            now = _windows().now(element.element, all_of_it=True)
    except ComError as exc:
        raise Failed("That is no longer on the screen. Look again.", "changed") from exc
    if now.fact(uia.TYPE) != element.role or now.fact(uia.HIDDEN):
        raise Failed("That is no longer on the screen. Look again.", "changed")
    name = _name_of(now, element.kind)
    if name != element.name:
        raise Failed(
            f"The screen changed: that is now “{name}”, not “{element.name}”. Look again.",
            "changed",
        )
    if not to_use:
        element.element = now.element
        return element
    if element.kind == "password field" or now.fact(uia.PASSWORD):
        raise Failed("That is a password field. Only the person may fill it in.", "refused")
    if now.fact(uia.ENABLED) is False:
        raise Failed(f"“{element.name}” is switched off in the app right now.", "off")
    element.element = now.element
    return element


def frame(number: int) -> dict:
    """Where a control is on the screen now, to point at it."""

    element = _again(number, careful=True, to_use=False)
    now = _windows().now(element.element)
    place = now.fact(uia.PLACE)
    if not place or len(place) != 4 or min(place[2:]) < 1:
        raise Failed(f"“{element.name}” is not in sight. Scroll to it first.", "changed")
    hidden = element.kind == "password field" or now.fact(uia.PASSWORD)
    value = None if hidden or element.kind not in {"text field", "text area"} else (
        str(now.fact(uia.VALUE) or "")[:2000]
    )
    return {"frame": [float(one) for one in place], "value": value}


#: What to try with each kind of control, the most exact way first.
_WAYS = {
    "row": (uia.SELECT, uia.INVOKE), "cell": (uia.SELECT, uia.INVOKE),
    "checkbox": (uia.TOGGLE, uia.INVOKE), "switch": (uia.TOGGLE, uia.INVOKE),
    "option": (uia.SELECT, uia.INVOKE, uia.TOGGLE), "menu button": (uia.EXPAND, uia.INVOKE),
    "menu item": (uia.INVOKE, uia.EXPAND, uia.TOGGLE, uia.SELECT),
}


def _use(element, kind: str) -> bool:
    for pattern in (*_WAYS.get(kind, (uia.INVOKE, uia.EXPAND, uia.TOGGLE)), uia.DEFAULT):
        try:
            if uia.do(element, pattern):
                return True
        except ComError as exc:
            # A button that opens a window of its own may answer only when that is closed.
            if exc.code == windows_com.TIMED_OUT:
                return True
            if exc.code == windows_com.NOT_THERE:
                raise Failed("That is no longer on the screen. Look again.", "changed") from exc
    return False


def press(number: int, careful: bool = False) -> dict:
    element = _again(number, careful)
    done = {"pressed": element.name, "app": element.app["name"]}
    if element.kind in {"text field", "text area", "date field"}:
        _focus(element)
        return done
    if _use(element.element, element.kind):
        return done
    _click(element)
    return {**done, "clicked": True}


def _focus(element: Element) -> None:
    """Put the cursor there. The window comes forward with it, so the person's hands rest first."""

    if not _is_in_front(element.app, element.window):
        _wait_for_rest(element.app)
        _to_front(element.app, element.window)
    try:
        uia.focus(element.element)
    except ComError as exc:
        raise Failed("The cursor could not be put there.") from exc


def _click(element: Element) -> None:
    """A real click, for the few controls that take nothing else. This one moves the mouse."""

    with _in_front(element.app, element.window):
        place = _windows().now(element.element).fact(uia.PLACE)  # it may have moved in coming
        if not place or place[2] <= 0 or place[3] <= 0:
            raise Failed("That cannot be pressed.")
        x, y = place[0] + place[2] / 2, place[1] + place[3] / 2
        if screen.window_at(x, y) != element.window:
            raise Failed("Something lies over it. Look again.", "changed")
        screen.click(x, y, Failed)


def type_text(
    number: int, text: str, add: bool = False, enter: bool = False, careful: bool = False
) -> dict:
    """Put text into a field, all at once where the app allows it, else key by key."""

    element = _again(number, careful)
    done = {"typed": len(text), "app": element.app["name"], "in": element.name}
    # Pages listen for keys. Set all at once, a text is often ignored there.
    if not element.in_page and _write(element.element, text, add):
        if enter:
            with _in_front(element.app, element.window):
                uia.focus(element.element)
                element.had_it = _has_the_cursor(element)
                _strike("return", element)
        return done
    with _in_front(element.app, element.window):
        try:
            uia.focus(element.element)
        except ComError as exc:
            raise Failed("The cursor could not be put there.") from exc
        time.sleep(0.03)
        element.had_it = _has_the_cursor(element)
        _strike("ctrl+end" if add else "ctrl+a", element)
        if not text and not add:
            _strike("delete", element)
        for index, line in enumerate(text.split("\n")):
            if index:
                _strike("shift+return", element)
            screen.write(line, Failed, lambda: _still_there(element))
        if enter:
            _strike("return", element)
        time.sleep(0.05)
    return {**done, "keys": True}


def _strike(keys: str, element: Element) -> None:
    _still_there(element)
    screen.strike(keys, Failed)


def _has_the_cursor(element: Element) -> bool:
    try:
        return bool(_windows().now(element.element).fact(uia.FOCUSED))
    except ComError:
        return False


def _still_there(element: Element) -> None:
    """Keys go to whatever is in front, and the person may have changed that meanwhile: to
    another window, or to another field of this one."""

    # Some fields never say that they have the cursor.
    if screen.in_front() != element.window or element.had_it and not _has_the_cursor(element):
        raise Failed("Another window or field came to the front, so Neo stopped writing. A part of "
                     "the text may be there. Look again.", "changed")


def _same(one: str | None, other: str) -> bool:
    ends = re.compile(r"\r\n|\r")
    return one is not None and ends.sub("\n", one).rstrip("\n") == other.rstrip("\n")


def _write(element, text: str, add: bool) -> bool:
    try:
        before = uia.written(element) if add else ""
        if before is None:
            return False
        whole = re.sub(r"\r\n|\r", "\n", before) + text
        if not uia.write(element, whole.replace("\n", "\r\n")):
            return False
    except ComError:
        return False
    for _ in range(20):
        try:
            if _same(uia.written(element), whole):
                return True
        except ComError:
            return False
        time.sleep(0.03)
    # Something arrived: the app has its own way with it, and the next look shows it.
    return not _same(uia.written(element), before)


# -- keys -------------------------------------------------------------------------------


def key(keys: str, app: str | None = None) -> dict:
    found = _find_app(app)
    if windows_apps.runs_as_administrator(found["pid"]):  # it would not arrive, and nobody says so
        raise Failed(f"{found['name']} runs as administrator, and Windows lets no other app use "
                     "it. Tell the user.", "refused")
    with _in_front(found):
        screen.strike(keys, Failed)
        time.sleep(0.05)
    return {"key": keys, "app": found["name"]}


def _is_in_front(app: dict, window: int = 0) -> bool:
    """The app, or this very window of it."""

    if window and screen.in_front() != window:
        return False
    return any(one["front"] and (one["pid"], one["id"]) == (app["pid"], app["id"])
               for one in _running())


def _wait_for_rest(app: dict) -> None:
    until = time.monotonic() + 8
    while screen.persons_rest() < 1:
        if time.monotonic() > until:
            front = next((one["name"] for one in _running() if one["front"]), "another app")
            raise Failed(f"The person is busy in {front}, and this needs {app['name']} in front. "
                         "Try again later.", "busy")
        time.sleep(0.1)


@contextmanager
def _in_front(app: dict, window: int = 0) -> Iterator[None]:
    """Keys go to the app in front, whichever that is, so none is pressed until it is this one.

    Not while the person is typing or clicking somewhere else: that would land in this app.
    """

    if _is_in_front(app, window):
        yield
        return
    before = screen.in_front()
    _wait_for_rest(app)
    if not _to_front(app, window):
        raise Failed(f"{app['name']} did not come to the front, so no key was pressed.", "busy")
    try:
        yield
        time.sleep(0.25)
    finally:
        # Unless the person has gone somewhere else already.
        if before and (not screen.in_front() or _is_in_front(app)):
            screen.to_front(before)


def _to_front(app: dict, window: int = 0) -> bool:
    if not window:
        now = next((one for one in _running()
                    if (one["pid"], one["id"]) == (app["pid"], app["id"])), app)
        found = _window_of(now) or next(iter(now.get("windows", [])), None)
        window = found["handle"] if found else 0
    if not window:
        return False
    screen.to_front(window)
    for _ in range(20):
        if _is_in_front(app, window):
            time.sleep(0.05)
            return True
        time.sleep(0.05)
    return False


# -- menus and scrolling ----------------------------------------------------------------


def _menu_bar(top: Node) -> Node | None:
    """The app's own menus, not the one behind the icon in the corner of the window."""

    stack = [top]
    while stack:
        node = stack.pop(0)
        role = node.fact(uia.TYPE)
        if role == _MENU_BAR:
            return node
        if role != _TITLE and not _is_page(node):
            stack += node.children
    return None


def _choices(node: Node) -> dict[str, Node]:
    """The lines of a menu, and not those of the menus behind its lines."""

    items: dict[str, Node] = {}
    stack = list(reversed(node.children))
    while stack and len(items) < 300:
        one = stack.pop()
        name = _own_name(one).strip()
        if one.fact(uia.TYPE) == _MENU_ITEM and name:
            items.setdefault(name, one)
        else:
            stack += reversed(one.children)
    return items


def _opened(item: Node, pid: int, before: set[int]) -> dict[str, Node]:
    """The choices of a menu that was just opened: inside its own line, or in a new window."""

    until = time.monotonic() + 1.5
    while time.monotonic() < until:
        try:
            if found := _choices(_windows().now(item.element, all_of_it=True)):
                return found
            for handle in screen.menus(pid, before):
                if found := _choices(_windows().window(handle)):
                    return found
        except ComError:
            pass
        time.sleep(0.05)
    return {}


def menu(path: str, app: str | None = None) -> dict:
    """Choose from an app's menus by name, for example ``File > New``."""

    found = _find_app(app)
    window = _window_of(found)
    if window is None:
        raise Failed(f"{found['name']} has no window open.", "gone")
    bar = _menu_bar(_read_window(window, found))
    if bar is None:
        raise Failed(f"{found['name']} has no menus. Look for a menu button instead.", "gone")
    parts = [part.strip() for part in path.replace("›", ">").split(">") if part.strip()]
    choices, opened = _choices(bar), []
    try:
        for depth, part in enumerate(parts):
            key_ = part.casefold().rstrip("….")
            here = next((node for name, node in choices.items()
                         if name.casefold().rstrip("….") == key_), None)
            if here is None:
                where = " > ".join(parts[:depth]) or "the menus"
                raise Failed(f"There is no “{part}” in {where}. There is: "
                             f"{', '.join(list(choices)[:40])}.", "gone")
            if here.fact(uia.ENABLED) is False:
                raise Failed(f"“{part}” is switched off in the app right now.", "off")
            if depth == len(parts) - 1:
                if not _use(here.element, "menu item"):
                    raise Failed(f"“{part}” cannot be chosen.")
                opened.clear()
                break
            before = {one["handle"] for one in screen.windows()}
            if not _use(here.element, "menu button"):
                raise Failed(f"“{part}” cannot be opened.")
            opened.append(here.element)
            choices = _opened(here, window["pid"], before)
    finally:
        for element in reversed(opened):  # nothing was chosen: no menu stays open
            try:
                uia.close(element)
            except ComError:
                pass
    return {"pressed": " > ".join(parts), "app": found["name"]}


def scroll(number: int, direction: str = "down") -> dict:
    element = _again(number)
    done = {"scrolled": direction, "app": element.app["name"]}
    try:
        if direction == "here":
            if uia.do(element.element, uia.SHOW):
                return done
            raise Failed("That cannot be scrolled to. Scroll up or down.")
        if direction not in {"up", "down"}:
            raise Failed("Scroll up or down.")
        if element.scroller is not None and uia.scroll(element.scroller, direction == "down"):
            return done
    except ComError:
        pass
    with _in_front(element.app, element.window):
        screen.strike("pagedown" if direction == "down" else "pageup", Failed)
    return done


def picture(folder: str, app: str | None = None) -> dict:
    raise Failed("Neo cannot take pictures of the screen on Windows yet.", "permission")


# -- the person -------------------------------------------------------------------------


def idle() -> dict:
    """Seconds since the person last touched the mouse or the keyboard, and what is in front."""

    front = next((app for app in _running() if app["front"]), None)
    return {"seconds": screen.persons_rest(), "front": _plain(front) if front else None}


def status() -> dict:
    return {"control": True, "pictures": False, "locked": screen.locked(), "keys": True}


def ask(what: str) -> dict:
    """Windows asks nobody for this. The switch in Neo's Settings is the permission."""

    return status()


def locked() -> bool:
    return screen.locked()


#: ``locked`` can be asked while something else is being done.
LOOKS_BESIDE = True


def _still_in_front(app: dict) -> bool:
    return any(one["front"] and (one["pid"], one["id"]) == (app["pid"], app["id"])
               for one in _running())


def selection(app: str | None = None) -> dict:
    """The text the person has selected in an app, and the address of the page it is on
    (see ``mac.py``)."""

    found = _find_app(app)
    spot = _windows().focused()
    if spot is None or spot.fact(uia.PASSWORD) or not _still_in_front(found):
        return {"text": "", "address": None}  # of another app nobody asked whether Neo may read it
    text = uia.selected(spot.element, 250_000)
    window = _window_of(found) if text.strip() else None
    top = _read_window(window, found) if window else None
    pages = [node for node in _nodes(top) if _is_page(node)] if top else []
    return {"text": text, "address": _address(pages)}


OPERATIONS = {
    "apps": running_apps, "find": find, "open": open_thing, "look": look, "press": press,
    "type": type_text, "key": key, "menu": menu, "scroll": scroll, "picture": picture, "idle": idle,
    "status": status, "ask": ask, "frame": frame, "selection": selection,
}


def sign(stopped):
    from windows_sign import Sign

    return Sign(stopped, Failed)
