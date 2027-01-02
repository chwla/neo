"""The apps of a Linux desktop, through the accessibility service (AT-SPI) they speak to.

Reading, pressing, menus and most typing go through that service, so they work on X11 and on
Wayland alike and leave the mouse and the keyboard to the person. Keys and clicks as such only
exist on X11: Wayland lets no app press them in another. See ``mac.py`` for what each
operation promises; this one keeps the same promises.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import linux_apps
import linux_x11
from linux_bus import Bus, BusError

MAX_ELEMENTS = 350
#: Boxes and panels count here, so there are far more than controls.
MAX_NODES = 2500
MAX_CHILDREN = 200
MAX_SECONDS = 2.5

Ref = tuple[str, str]
_ATSPI = "org.a11y.atspi."
_PROPERTIES = "org.freedesktop.DBus.Properties"
_ROOT = "/org/a11y/atspi/accessible/root"
_NOTHING = "/org/a11y/atspi/null"


class Failed(Exception):
    """Said to the model and the person. ``kind`` as in ``client.ComputerError``."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


# -- the message services ---------------------------------------------------------------

class _Own(threading.local):
    """Each thread's own connections: one is used by one thread at a time (``linux_bus``), and
    whether the screen is locked is asked in the middle of a step too."""

    def __init__(self) -> None:
        self.buses: dict[str, Bus] = {}


_own = _Own()


def _connect(which: str) -> Bus:
    if which in _own.buses:
        return _own.buses[which]
    if which == "system":
        address = os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") or (
            "unix:path=/run/dbus/system_bus_socket")
    elif which == "session":
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or (
            f"unix:path=/run/user/{os.getuid()}/bus")
    else:
        address = _talk("session", "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress")[0]
    _own.buses[which] = Bus(address)
    return _own.buses[which]


def _talk(which: str, *call, **how) -> list:
    """A call, on a new connection if the old one was closed."""

    for again in (False, True):
        try:
            return _connect(which).call(*call, **how)
        except BusError as exc:
            if exc.name != "Gone":
                raise
            _own.buses.pop(which, None)
            if again:
                raise
    return []


def _get(ref: Ref, interface: str, name: str):
    return _talk("apps", *ref, _PROPERTIES, "Get", "ss", _ATSPI + interface, name)[0]


def _ask(ref: Ref, interface: str, member: str, signature: str = "", *values, seconds: float = 2):
    answer = _talk("apps", *ref, _ATSPI + interface, member, signature, *values, seconds=seconds)
    return answer[0] if answer else None


def _try(function, *arguments, **how):
    """What it says, or nothing where the app does not offer it."""

    try:
        return function(*arguments, **how)
    except BusError:
        return None


def _describes_itself() -> bool:
    return _try(_talk, "session", "org.a11y.Bus", "/org/a11y/bus", _PROPERTIES, "Get", "ss",
                "org.a11y.Status", "IsEnabled") == [True]


def _allowed(doing: str) -> None:
    if not _describes_itself():
        raise Failed(
            f"Neo is not allowed to {doing} yet: the person has to switch on “Let apps describe "
            "themselves” in Neo's Settings, under Your computer.", "permission",
        )


# -- the apps ---------------------------------------------------------------------------

_FRAME, _DIALOG, _WINDOW, _ALERT, _CHOOSER = 23, 16, 69, 2, 19
_TOPS = {_FRAME, _DIALOG, _WINDOW, _ALERT, _CHOOSER}
_ACTIVE, _MODAL, _SHOWING, _ICONIFIED = 1, 16, 25, 15
#: The desktop itself, which draws its panels as windows of an app.
_DESKTOP = {
    "gnome-shell", "plasmashell", "mutter-x11-frames", "kwin_x11", "kwin_wayland", "xfce4-panel",
    "xfdesktop", "mate-panel", "marco", "cinnamon", "ibus-extension-gtk3", "ibus-ui-gtk3",
    "gsd-xsettings", "xdg-desktop-portal-gtk", "xdg-desktop-portal-gnome", "budgie-panel",
}
_started: dict[int, dict] = {}


def _states(numbers) -> set[int]:
    return {index + 32 * place for place, bits in enumerate(numbers or [])
            for index in range(32) if bits >> index & 1}


def _program(pid: int) -> set[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            words = handle.read(4000).split(b"\0")[:3]
    except OSError:
        return set()
    return {os.path.basename(word.decode("utf-8", "replace")).casefold()
            for word in words if word and not word.startswith(b"-")}


def _describe(name: str, pid: int, known: list[dict]) -> dict:
    """The app as the menu calls it. What it calls itself may be ``org.gnome.TextEditor``."""

    if pid in _started:
        entry = _started[pid]
        return {"name": entry["name"], "id": entry["id"], "pid": pid}
    said, ran = name.casefold(), _program(pid)
    for test in (
        lambda app, own: said in (own.casefold(), app["window_class"].casefold()),
        lambda app, own: said in (app["name"].casefold(), own.split(".")[-1].casefold()),
        lambda app, own: os.path.basename(linux_apps.command(app)[0]).casefold() in ran | {said},
    ):
        for app in known:
            if test(app, app["id"].removeprefix("terminal:")):
                return {"name": app["name"], "id": app["id"], "pid": pid}
    return {"name": name, "id": name, "pid": pid}


def _tops(app: Ref) -> list[dict]:
    """An app's windows that are on the screen."""

    found = []
    for facts in _facts(_try(_ask, app, "Accessible", "GetChildren") or []):
        if facts["role"] in _TOPS and _SHOWING in facts["states"]:
            found.append(facts)
    return found


def _running() -> list[dict]:
    listed = _try(_ask, ("org.a11y.atspi.Registry", _ROOT), "Accessible", "GetChildren") or []
    known, apps = linux_apps.installed(), []
    for ref in listed:
        ref = tuple(ref)
        name = _try(_get, ref, "Accessible", "Name") or ""
        pid = (_try(_talk, "apps", "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "GetConnectionUnixProcessID", "s", ref[0]) or [0])[0]
        if not name or name.casefold() in _DESKTOP or _program(pid) & _DESKTOP:
            continue
        windows = _tops(ref)
        if windows:
            apps.append({
                **_describe(name, pid, known), "ref": ref, "windows": windows,
                "front": any(_ACTIVE in window["states"] for window in windows),
            })
    return apps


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
    raise Failed(
        f"{wanted} is not open, or it does not say what it shows. Open now: {names}.", "gone"
    )


def _entry(name: str) -> dict:
    key_, apps = name.strip().casefold(), linux_apps.installed()
    for test in (
        lambda known: known == key_, lambda known: known.startswith(key_),
        lambda known: key_ in known,
    ):
        for app in apps:
            if key_ and any(test(said.casefold()) for said in (app["name"], *app["also"])):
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
    except (Failed, BusError):
        app = _entry(name)
        return {"name": app["name"], "id": app["id"], "open": False}


#: What an app needs to find the desktop. What else Neo was started with stays with Neo.
_PASSED_ON = re.compile(
    r"^(HOME|USER|LOGNAME|PATH|SHELL|LANG|LANGUAGE|LC_\w+|TZ|TMPDIR|DISPLAY|WAYLAND_DISPLAY|"
    r"XAUTHORITY|DBUS_SESSION_BUS_ADDRESS|DESKTOP_SESSION|GDMSESSION|SSH_AUTH_SOCK|XMODIFIERS|"
    r"SESSION_MANAGER|(XDG|GTK|GDK|QT|KDE|GNOME|MOZ)_\w+)$"
)


def _start(command: list[str]) -> int:
    environment = {key: value for key, value in os.environ.items() if _PASSED_ON.match(key)}
    # Some apps only describe themselves when they are started with one of these.
    environment |= {"QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1", "GNOME_ACCESSIBILITY": "1",
                    "ACCESSIBILITY_ENABLED": "1"}
    try:
        return subprocess.Popen(
            command, env=environment, cwd=os.path.expanduser("~"), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).pid
    except OSError as exc:
        raise Failed(f"This computer could not open {command[0]}.", "gone") from exc


def open_thing(kind: str, target: str) -> dict:
    """Open an app, a file or a web page, as a double click would."""

    running = _running()
    before = {(app["pid"], tuple(window["ref"])) for app in running for window in app["windows"]}
    if kind != "app":
        _start(["xdg-open", target])
        app = _new_window(before, None, 4)
        return {"opened": target, "app": _plain(app) if app else None}
    try:
        app = _find_app(target)
        # Wayland lets no app bring another one forward.
        return {"opened": app["name"], "app": _plain(app),
                "behind": not _to_front(app) and not app["front"]}
    except Failed:
        entry = _entry(target)
    app = _new_window(before, entry, 12, _start(linux_apps.command(entry)))
    if app is None:
        return {"opened": entry["name"], "app": None}
    if app["id"] != entry["id"]:  # one program can be several apps: LibreOffice is one
        _started[app["pid"]] = entry
    return {"opened": entry["name"], "app": {**_plain(app), "name": entry["name"],
                                             "id": entry["id"]}}


def _new_window(
    before: set, entry: dict | None, seconds: float, started: int = 0
) -> dict | None:
    start = time.monotonic()
    while (waited := time.monotonic() - start) < seconds:
        for app in _running():
            fresh = any((app["pid"], tuple(one["ref"])) not in before for one in app["windows"])
            # Some start another program, and one program can be several apps. A window of
            # something else, that the person opened meanwhile, is not what was asked for: it
            # would be read and used under the name of this one.
            if fresh and (entry is None or app["id"] == entry["id"] or (
                waited > 2.5 and (
                    _came_from(app["pid"], started) or _akin(app["name"], entry["name"]))
            )):
                return app
        time.sleep(0.1)
    return None


def _came_from(pid: int, started: int) -> bool:
    """Whether a program was started by the one Neo started, or is that one."""

    for _ in range(12):
        if pid == started:
            return True
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
                facts = handle.read().rpartition(")")[2].split()
        except OSError:
            return False
        parent, session = int(facts[1]), int(facts[3])
        if session == started:  # the first one may have ended already
            return True
        if parent <= 1:
            return False
        pid = parent
    return False


def _akin(one: str, other: str) -> bool:
    """LibreOffice and LibreOffice Writer."""

    words = [set(re.findall(r"\w{4,}", name.casefold())) for name in (one, other)]
    return bool(words[0] & words[1])


# -- looking ----------------------------------------------------------------------------

_ROLES = {
    7: "checkbox", 8: "menu item", 11: "menu button", 12: "date field", 15: "slider",
    33: "menu", 35: "menu item", 37: "option", 40: "password field", 43: "button", 44: "option",
    45: "menu item", 51: "slider", 52: "stepper", 62: "switch", 76: "text field", 79: "text field",
    88: "link", 90: "row", 91: "row", 129: "menu button", 130: "switch", 9: "colour",
}
_PASSWORD, _MENU_BAR, _TAB, _SCROLL_BAR, _WEB = 40, 34, 37, 48, {82, 95}
_ACROSS = 14
_TABLES = {31, 55, 65, 66, 98}
#: Something to choose in an app, and plain text on a page.
_CHOICES = {32: "row", 56: "cell", 26: "row"}
#: Fields, where they can be written in: a text box, or a paragraph of a document.
_TEXTS = {61, 73, 85, 94, 60}
#: Worth reading but nothing to press.
_WORDS = {10, 26, 27, 29, 32, 42, 56, 57, 61, 73, 81, 83, 85, 105, 109, 116, 117}
_CHECKED, _EDITABLE, _ENABLED, _FOCUSABLE, _FOCUSED, _MULTI = 4, 7, 8, 11, 12, 17
_PRESSED, _SELECTABLE, _SELECTED, _SENSITIVE = 20, 22, 23, 24
_LEAVES = {"button", "link", "checkbox", "option", "menu button", "switch", "menu"}
#: Without a name of their own, they are called by the words inside them.
_BY_WORDS = {"row", "cell", "button", "link", "menu button", "option", "switch"}
_DIRECTION = re.compile("[\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069\\ufffc]")


class Element:
    """A control as it was when Neo looked, so that it can be checked before it is used."""

    def __init__(self, ref: Ref, role: int, kind: str, name: str, app: dict) -> None:
        self.ref, self.role, self.kind, self.name, self.app = ref, role, kind, name, app
        self.text = self.now = None  # what stood there when Neo looked, and what stands there now


_seen: dict[int, Element] = {}
_seen_window: tuple[Ref | None, str] = (None, "")
_last_number = 0


def _number_for(before: dict[Ref, tuple[int, Element]], ref: Ref, role: int, name: str) -> int:
    """The number a control already has, or a new one. A number never means two controls."""

    global _last_number
    number, element = before.get(ref, (0, None))
    if element is not None and (element.role, element.name) == (role, name):
        return number
    _last_number += 1
    return _last_number


def _short(value, limit: int, lines: bool = False) -> str:
    text = _DIRECTION.sub("", value) if isinstance(value, str) else ""
    rows = [" ".join(row.split()) for row in (text.splitlines() if lines else [text])]
    text = "\n".join(rows).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _many(calls: list[tuple]) -> list:
    """Each answer's first value, or nothing."""

    if not calls:
        return []
    answers = _connect("apps").many(calls, 2.0)
    return [None if isinstance(one, BusError) or not one else one[0] for one in answers]


def _of(ref: Ref, name: str, interface: str = "Accessible") -> tuple:
    return (*ref, _PROPERTIES, "Get", "ss", _ATSPI + interface, name)


def _facts(refs) -> list[dict]:
    """What the controls are, all asked for at once."""

    refs = [tuple(ref) for ref in refs if ref[1] != _NOTHING]
    accessible = _ATSPI + "Accessible"
    said = _many([call for ref in refs for call in (
        (*ref, accessible, "GetRole"), (*ref, accessible, "GetState"), _of(ref, "Name"),
        _of(ref, "ChildCount"),
    )])
    return [{
        "ref": ref, "role": said[at], "states": _states(said[at + 1]),
        "name": said[at + 2] if isinstance(said[at + 2], str) else "",
        "count": said[at + 3] or 0, "children": [],
    } for at, ref in zip(range(0, len(said), 4), refs, strict=True) if said[at] is not None]


def _tree(top: dict, deadline: float) -> bool:
    """Everything under a window that can be seen, a level at a time. Whether that was all."""

    level, total, whole = [top], 0, True
    while level:
        calls, owners = [], []
        for node in level:
            if not node["count"] or node["role"] == _MENU_BAR:
                continue
            if node["count"] <= MAX_CHILDREN:
                calls.append((*node["ref"], _ATSPI + "Accessible", "GetChildren"))
                owners.append(node)
            else:
                whole = False
                calls += [(*node["ref"], _ATSPI + "Accessible", "GetChildAtIndex", "i", index)
                          for index in range(MAX_CHILDREN)]
                owners += [node] * MAX_CHILDREN
        wanted = []
        for node, answer in zip(owners, _many(calls), strict=True):
            for ref in (answer or []) if isinstance(answer, list) else [answer]:
                if ref:
                    wanted.append((node, tuple(ref)))
        total += len(wanted)
        if total > MAX_NODES or time.monotonic() > deadline:
            return False
        parents = {ref: node for node, ref in wanted}
        level = []
        for child in _facts([ref for _, ref in wanted]):
            if _SHOWING in child["states"]:
                parents[child["ref"]]["children"].append(child)
                level.append(child)
    return whole


def _kind(node: dict) -> str | None:
    role, states = node["role"], node["states"]
    if role in _TEXTS:
        if not {_EDITABLE, _FOCUSABLE} <= states:
            return None
        return "text area" if _MULTI in states or role != 61 else "text field"
    if role in _CHOICES:
        return _CHOICES[role] if _SELECTABLE in states else None
    if role == 11 and _EDITABLE in states:
        return "text field"
    return _ROLES.get(role)


def _all(node: dict) -> Iterator[dict]:
    yield node
    for child in node["children"]:
        yield from _all(child)


def _read_more(nodes: list[dict]) -> None:
    """What only some kinds of control have: their text, their number, another name."""

    calls, places = [], []
    for node in nodes:
        kind, ref = node["kind"], node["ref"]
        if kind in {"text field", "text area", "date field"} or (
            node["role"] in _WORDS and not node["name"]
        ):
            calls.append((*ref, _ATSPI + "Text", "GetText", "ii", 0, 700))
            places.append((node, "text"))
        if kind in {"slider", "stepper"}:
            calls.append(_of(ref, "CurrentValue", "Value"))
            places.append((node, "number"))
        if kind and not node["name"]:
            calls += [_of(ref, "Description"), (*ref, _ATSPI + "Accessible", "GetRelationSet"),
                      (*ref, _ATSPI + "Accessible", "GetAttributes")]
            places += [(node, "description"), (node, "relations"), (node, "attributes")]
    for (node, what), answer in zip(places, _many(calls), strict=True):
        node[what] = answer
    labels = [(node, tuple(targets[0])) for node in nodes
              for kind, targets in node.get("relations") or [] if kind == 2 and targets]
    for (node, _), name in zip(labels, _many([_of(ref, "Name") for _, ref in labels]), strict=True):
        node["label"] = name


def _name_of(node: dict) -> str:
    attributes = node.get("attributes")
    hint = attributes.get("placeholder-text", "") if isinstance(attributes, dict) else ""
    for value in (node["name"], node.get("label"), hint, node.get("description")):
        if isinstance(value, str) and value.strip():
            return _short(value, 120)
    if node["kind"] in _BY_WORDS and node["role"] != _TAB:  # a tab holds its whole page
        words, pictures = [], []
        for part in list(_all(node))[1:30]:
            said = part["name"] or part.get("text") or ""
            (pictures if part["role"] in {26, 27} else words).append(said)
        said = node.get("text") or " ".join(filter(None, words)) or " ".join(filter(None, pictures))
        return _short(said, 120)
    return ""


def _window_of(app: dict) -> dict | None:
    """The window to work in: a question first, then the one in front."""

    windows = [one for one in app["windows"] if _ICONIFIED not in one["states"]]
    for wanted in (_MODAL, _ACTIVE):
        for window in windows:
            if wanted in window["states"]:
                return window
    # An open menu is a window of its own, and never the one that is meant.
    return next((one for one in windows if one["role"] != _WINDOW), None) or next(
        iter(windows), None)


def look(app: str | None = None) -> dict:
    """What is in the front window of an app: its text, and its controls with a number."""

    global _seen_window
    _allowed("look at apps")
    found = _find_app(app)
    window = _window_of(found)
    before = {element.ref: (number, element) for number, element in _seen.items()}
    _seen.clear()
    result = {"app": _plain(found), "window": None, "items": [], "cut": False, "menus": []}
    if window is None:
        return result
    deadline = time.monotonic() + MAX_SECONDS
    result["cut"] = not _tree(window, deadline)
    result["window"] = _short(window["name"], 160)
    _seen_window = (window["ref"], result["window"])
    result["question"] = _MODAL in window["states"]
    nodes = list(_all(window))
    for node in nodes:
        node["kind"] = _kind(node)
    _read_more(nodes)
    page = next((node for node in nodes if node["role"] in _WEB), None)
    result["address"] = _address(page["ref"]) if page else None
    bar = next((node for node in nodes if node["role"] == _MENU_BAR), None)
    if bar:
        result["menus"] = list(_choices(bar["ref"]))
    _tell(window, _plain(found), result, before)
    result["more"] = _more(nodes, result["cut"])
    return result


def _more(nodes: list[dict], cut: bool) -> str | None:
    """Whether the window goes on above or below what it shows, as its scroll bars have it."""

    bars = [node for node in nodes if node["role"] == _SCROLL_BAR and _ACROSS not in node["states"]]
    said = _many([_of(bar["ref"], name, "Value") for bar in bars
                  for name in ("CurrentValue", "MinimumValue", "MaximumValue")])
    up = down = False
    for now, low, high in zip(said[::3], said[1::3], said[2::3], strict=True):
        if None not in (now, low, high) and high - low > 1:
            up |= now > low + 1
            down |= now < high - 1
    if up or down:
        return "both" if up and down else "up" if up else "down"
    return "none" if bars and not cut else None


def _address(page: Ref) -> str | None:
    """The page a browser shows. Neo must not use its own page (see ``policy``)."""

    said = _many([(*page, _ATSPI + "Document", "GetAttributeValue", "s", name)
                  for name in ("DocURL", "URI")])
    return next((one for one in said if one), None)


def _tell(top: dict, app: dict, result: dict, before: dict) -> None:
    items, stack = result["items"], [top]
    while stack:
        if len(items) >= MAX_ELEMENTS:
            result["cut"] = True
            return
        node = stack.pop()
        role, kind, states = node["role"], node["kind"], node["states"]
        children = node["children"]
        if role == _MENU_BAR:
            continue
        if kind:
            name, secret = _name_of(node), role == _PASSWORD
            number = _number_for(before, node["ref"], role, name)
            _seen[number] = Element(node["ref"], role, kind, name, app)
            _seen[number].text = node.get("text")
            items.append({
                "id": number, "role": kind, "name": name,
                "value": None if secret else _shown(node),
                "off": not states & {_ENABLED, _SENSITIVE},
                "focused": _FOCUSED in states, "selected": _SELECTED in states,
                "search": "search" in name.casefold() and kind == "text field",
            })
            if secret:
                children = []
            elif kind in _LEAVES and role != _TAB:  # a list can hold its search field
                children = [c for c in children if any(
                    one["kind"] in {"text field", "text area"} for one in _all(c))]
            elif kind in {"row", "cell"} and name:
                children = [c for c in children if any(
                    one["kind"] in _LEAVES | {"text field"} for one in _all(c))]
        elif role in _WORDS:
            words = _short(node["name"] or node.get("text"), 400)
            if words and not (items and items[-1].get("text") == words):
                items.append({"text": words})
        stack += reversed(children)


def _shown(node: dict) -> str | None:
    kind, states = node["kind"], node["states"]
    if kind in {"checkbox", "option", "switch"}:
        return "on" if states & {_CHECKED, _PRESSED, _SELECTED} else "off"
    if kind in {"slider", "stepper"}:
        return f"{node['number']:g}" if isinstance(node.get("number"), float) else None
    if kind == "text area":
        return _short(node.get("text"), 600, lines=True) or None
    return _short(node.get("text"), 200) or None if kind in {"text field", "date field"} else None


# -- doing ------------------------------------------------------------------------------


def _again(number: int, careful: bool = False, to_use: bool = True) -> Element:
    """The control Neo saw under this number, if it is still that control (see ``mac.py``)."""

    window, title = _seen_window
    if careful and window and _short(_try(_get, window, "Accessible", "Name"), 160) != title:
        raise Failed("The window changed since Neo looked. Look again.", "changed")
    element = _seen.get(number)
    if element is None:
        raise Failed(f"There is no control {number} in the last look. Look again.", "changed")
    now = _facts([element.ref])
    if not now or now[0]["role"] != element.role or _SHOWING not in now[0]["states"]:
        raise Failed("That is no longer on the screen. Look again.", "changed")
    node = now[0]
    if not node["name"] and element.kind in _BY_WORDS and element.role != _TAB:
        _tree(node, time.monotonic() + 1)
    nodes = list(_all(node))
    for one in nodes:
        one["kind"] = _kind(one)
    _read_more(nodes)
    name = _name_of(node)
    if name != element.name:
        raise Failed(
            f"The screen changed: that is now “{name}”, not “{element.name}”. Look again.",
            "changed",
        )
    if not to_use:
        element.now = node.get("text")
        return element
    if element.role == _PASSWORD:
        raise Failed("That is a password field. Only the person may fill it in.", "refused")
    if not node["states"] & {_ENABLED, _SENSITIVE}:
        raise Failed(f"“{element.name}” is switched off in the app right now.", "off")
    element.now = node.get("text")
    return element


def frame(number: int) -> dict:
    """Whether a control is still there, to name it for the person. Nothing is drawn over other
    windows here: under Wayland no program may, so the sign says it in words."""

    element = _again(number, careful=True, to_use=False)
    writes = element.role != _PASSWORD and element.kind in {"text field", "text area"}
    return {"frame": None, "value": str(element.now or "")[:2000] if writes else None}


#: What apps call the one thing a control does.
_DOES = ("click", "press", "activate", "jump", "toggle", "open", "switch", "dodefault", "check",
         "uncheck", "select", "showmenu", "expand or contract")


def _actions(ref: Ref) -> list[str]:
    """What a control can do, by the names meant for programs. The list has the ones meant for
    people, in their language."""

    said = [str(one[0]) for one in _try(_ask, ref, "Action", "GetActions") or []]
    names = [_try(_ask, ref, "Action", "GetName", "i", index) for index in range(len(said))]
    return [str(name or shown).casefold() for name, shown in zip(names, said, strict=True)]


def _do(ref: Ref) -> bool:
    actions = _actions(ref)
    index = next((actions.index(name) for name in _DOES if name in actions), None)
    if index is None:
        return False
    try:
        return _ask(ref, "Action", "DoAction", "i", index, seconds=1.5) is not False
    except BusError as exc:
        # A button that opens a window of its own may answer only when that is closed.
        if exc.name == "NoAnswer":
            return True
        raise Failed(f"The app would not press it: {exc}") from exc


def _choose(ref: Ref) -> bool:
    parent, index = _try(_get, ref, "Accessible", "Parent"), _try(
        _ask, ref, "Accessible", "GetIndexInParent")
    if not parent or index is None or index < 0:
        return False
    parent = tuple(parent)
    row = _try(_ask, parent, "Table", "GetRowAtIndex", "i", index)
    if isinstance(row, int) and row >= 0 and _try(_ask, parent, "Table", "AddRowSelection", "i",
                                                  row):
        return True
    return bool(_try(_ask, parent, "Selection", "SelectChild", "i", index))


def press(number: int, careful: bool = False) -> dict:
    element = _again(number, careful)
    done = {"pressed": element.name, "app": element.app["name"]}
    if element.kind in {"text field", "text area", "date field"}:
        _focus(element)
        return done
    if element.kind in {"row", "cell"} and _choose(element.ref):
        return done
    if _do(element.ref):
        return done
    _click(element)
    return {**done, "clicked": True}


def _focus(element: Element) -> None:
    """Put the cursor there. The window comes forward with it, so the person's hands rest first."""

    before = _front()
    if not before or before["pid"] != element.app["pid"]:
        _wait_for_rest(element.app, before)
    if not _try(_ask, element.ref, "Component", "GrabFocus"):
        raise Failed(
            "The cursor could not be put there. Writing into it with computer_type needs no cursor."
        )


def _click(element: Element) -> None:
    """A real click, for the few controls that take nothing else. This one moves the mouse."""

    place = _try(_ask, element.ref, "Component", "GetExtents", "u", 0)
    # GTK 4 does not know where its windows are and says 0, 0: the click would land in the corner
    # of the screen, on something else.
    if not place or place[:2] == (0, 0) or place[2] <= 0 or place[3] <= 0 or _screen() is None:
        raise Failed("That cannot be pressed.")
    with _in_front(element.app):
        x, y = place[0] + place[2] // 2, place[1] + place[3] // 2
        _event("GenerateMouseEvent", "iis", x, y, "b1c")


#: Letters pressed in one go, before Neo looks again whether they still land in the right app.
_AT_ONCE = 60


def type_text(
    number: int, text: str, add: bool = False, enter: bool = False, careful: bool = False
) -> dict:
    """Put text into a field, all at once where the app allows it, else key by key."""

    element = _again(number, careful)
    ref, done = element.ref, {
        "typed": len(text), "app": element.app["name"], "in": element.name}
    if not add and element.now != element.text:  # not every desktop says that somebody is typing
        raise Failed("The text there changed since Neo looked. Look again.", "changed")
    # Pages listen for keys. Set all at once, a text is often ignored there.
    if _in_page(ref) and _screen() is not None:
        written = False
    else:
        written = _write(ref, text, add)
    if not written:
        if _screen() is None:
            raise Failed(
                "This field only takes keys, and this desktop (Wayland) lets no app press keys "
                "in another. The person has to type this.",
            )
        with _in_front(element.app):
            _try(_ask, ref, "Component", "GrabFocus")
            begun = _cursor(ref)
            length = _try(_get, ref, "Text", "CharacterCount") or 0
            if add:
                # Something may be selected, and the first letter would replace it.
                _try(_ask, ref, "Text", "SetCaretOffset", "i", length)
            elif length:
                _strike("ctrl+a")
            for index, line in enumerate(text.split("\n")):
                if index:
                    _still_there(element.app, ref, begun)
                    _strike("shift+return")
                for start in range(0, len(line), _AT_ONCE):
                    _still_there(element.app, ref, begun)
                    _event("GenerateKeyboardEvent", "isu", 0, line[start:start + _AT_ONCE], 4)
            if enter:
                _still_there(element.app, ref, begun)
                _strike("return")
            time.sleep(0.05)
        return {**done, "keys": True}
    if enter:
        actions = _actions(ref)
        if "activate" in actions:  # what Return does in a field
            _ask(ref, "Action", "DoAction", "i", actions.index("activate"))
        else:
            _combine(element.app, "return")
    return done


def _write(ref: Ref, text: str, add: bool) -> bool:
    before = _try(_get, ref, "Text", "CharacterCount")
    if before is None:
        return False
    if add:
        # The length is counted in bytes, and the place in letters.
        said = _try(_ask, ref, "EditableText", "InsertText", "isi", before, text,
                    len(text.encode("utf-8")))
    else:
        said = _try(_ask, ref, "EditableText", "SetTextContents", "s", text)
    if not said:
        return False
    start = before if add else 0
    for _ in range(20):
        now = _try(_ask, ref, "Text", "GetText", "ii", start, start + len(text))
        if now == text:
            return True
        time.sleep(0.05)
    # Something arrived: the app has its own way with it, and the next look shows it.
    return _try(_get, ref, "Text", "CharacterCount") != before


def _in_page(ref: Ref) -> bool:
    for _ in range(40):
        parent = _try(_get, ref, "Accessible", "Parent")
        if not parent or parent[1] == _NOTHING:
            return False
        ref = tuple(parent)
        if _try(_ask, ref, "Accessible", "GetRole") in _WEB:
            return True
    return False


# -- keys, which only X11 has -----------------------------------------------------------

_x11: list = []


def _screen():
    if not _x11:
        _x11.append(linux_x11.connect())
    return _x11[0]


#: Keys that are held: what they are, and where they are when nobody moved them.
_CTRL, _SHIFT, _ALT = (0xFFE3, 37), (0xFFE1, 50), (0xFFE9, 64)
_HELD = {"ctrl": _CTRL, "control": _CTRL, "cmd": _CTRL, "command": _CTRL, "shift": _SHIFT,
         "alt": _ALT, "option": _ALT}
_KEYS = {
    "return": 0xFF0D, "enter": 0xFF0D, "tab": 0xFF09, "space": 0x20, "backspace": 0xFF08,
    "delete": 0xFFFF, "forwarddelete": 0xFFFF, "escape": 0xFF1B, "esc": 0xFF1B, "left": 0xFF51,
    "up": 0xFF52, "right": 0xFF53, "down": 0xFF54, "pageup": 0xFF55, "pagedown": 0xFF56,
    "end": 0xFF57, "home": 0xFF50, **{f"f{number}": 0xFFBD + number for number in range(1, 13)},
    **{letter: ord(letter) for letter in "abcdefghijklmnopqrstuvwxyz0123456789-=[];,./"},
}
_own_last, _person_last = -1000.0, None


def _event(member: str, signature: str, *values) -> None:
    global _own_last
    _persons_rest()
    _talk("apps", "org.a11y.atspi.Registry", "/org/a11y/atspi/registry/deviceeventcontroller",
          _ATSPI + "DeviceEventController", member, signature, *values)
    _own_last = time.monotonic()


def _strike(keys: str) -> None:
    parts = [part.strip().lower() for part in keys.replace(" ", "").split("+") if part.strip()]
    held, key_ = [_HELD[part] for part in parts if part in _HELD], None
    for part in parts:
        if part in _HELD:
            continue
        if part not in _KEYS or key_ is not None:
            raise Failed(f"Neo does not know the key “{part}”.")
        key_ = _KEYS[part]
    if key_ is None:
        raise Failed("Name one key, such as escape or ctrl+n.")
    screen, pressed = _screen(), []
    try:
        for key_name, usual in held:
            # Some have Ctrl where Caps Lock is on the keyboard.
            code = (screen.place(key_name) if screen else 0) or usual
            pressed.append(code)
            _event("GenerateKeyboardEvent", "isu", code, "", 0)
        _event("GenerateKeyboardEvent", "isu", key_, "", 3)
    finally:
        for code in reversed(pressed):  # a key that stays down would spoil what the person types
            _event("GenerateKeyboardEvent", "isu", code, "", 1)


def key(keys: str, app: str | None = None) -> dict:
    _allowed("press a key")
    found = _find_app(app)
    _combine(found, keys)
    return {"key": keys, "app": found["name"]}


def _combine(app: dict, keys: str) -> None:
    if _screen() is None:
        raise Failed(
            "This desktop (Wayland) lets no app press keys in another. Use a button or a menu.",
        )
    with _in_front(app):
        _strike(keys)
        time.sleep(0.05)


def _front() -> dict | None:
    return next((app for app in _running() if app["front"]), None)


def _wait_for_rest(app: dict, front: dict | None) -> None:
    until = time.monotonic() + 8
    while (rest := _persons_rest()) is not None and rest < 1:
        if time.monotonic() > until:
            raise Failed(f"The person is busy in {front['name'] if front else 'another app'}, "
                         f"and this needs {app['name']} in front. Try again later.", "busy")
        time.sleep(0.1)


@contextmanager
def _in_front(app: dict) -> Iterator[None]:
    """Keys go to the app in front, whichever that is, so none is pressed until it is this one.

    Not while the person is typing or clicking somewhere else: that would land in this app.
    """

    before = _front()
    if before and before["pid"] == app["pid"]:
        yield
        return
    _wait_for_rest(app, before)
    if not _to_front(app):
        raise Failed(f"{app['name']} did not come to the front, so no key was pressed.", "busy")
    try:
        yield
        time.sleep(0.25)
    finally:
        now = _front()  # unless the person has gone somewhere else already
        if before and (now is None or now["pid"] == app["pid"]):
            _to_front(before)


def _cursor(ref: Ref) -> tuple[Ref | None, bool]:
    """The window that is in front, and whether this field says that it has the cursor."""

    front, facts = _front(), _facts([ref])
    window = next((one["ref"] for one in (front["windows"] if front else [])
                   if _ACTIVE in one["states"]), None)
    return window, bool(facts) and _FOCUSED in facts[0]["states"]


def _still_there(app: dict, ref: Ref, begun: tuple[Ref | None, bool]) -> None:
    """Keys go to whatever is in front, and the person may have changed that meanwhile: to
    another app, another window of this one, or another field."""

    front, (window, has_it) = _front(), _cursor(ref)
    # Some fields never say that they have the cursor.
    if front is None or front["pid"] != app["pid"] or window != begun[0] or begun[1] > has_it:
        raise Failed("Another window or field came to the front, so Neo stopped writing. A part of "
                     "the text may be there. Look again.", "changed")


def _to_front(app: dict) -> bool:
    screen = _screen()
    if screen is None:
        return False
    screen.to_front(app["pid"])
    for _ in range(20):
        now = _front()
        if now and now["pid"] == app["pid"]:
            time.sleep(0.05)
            return True
        time.sleep(0.05)
    return False


# -- menus and scrolling ----------------------------------------------------------------


def _choices(ref: Ref) -> dict[str, Ref]:
    items: dict[str, Ref] = {}
    for child in _facts(_try(_ask, ref, "Accessible", "GetChildren") or []):
        if child["name"].strip():
            items.setdefault(child["name"].strip(), child["ref"])
        elif child["role"] in {33, 41}:  # a menu inside its own line, as some apps have it
            items |= _choices(child["ref"])
    return items


def menu(path: str, app: str | None = None) -> dict:
    """Choose from an app's menus by name, for example ``File > New``."""

    _allowed("use a menu")
    found = _find_app(app)
    window = _window_of(found)
    if window is None:
        raise Failed(f"{found['name']} has no window open.", "gone")
    _tree(window, time.monotonic() + MAX_SECONDS)
    bar = next((node for node in _all(window) if node["role"] == _MENU_BAR), None)
    if bar is None:
        raise Failed(f"{found['name']} has no menus. Look for a menu button instead.", "gone")
    here, parts = bar["ref"], [
        part.strip() for part in path.replace("›", ">").split(">") if part.strip()]
    for depth, part in enumerate(parts):
        choices = _choices(here)
        key_ = part.casefold().rstrip("….")
        here = next((ref for name, ref in choices.items()
                     if name.casefold().rstrip("….") == key_), None)
        if here is None:
            where = " > ".join(parts[:depth]) or "the menus"
            raise Failed(f"There is no “{part}” in {where}. There is: "
                         f"{', '.join(list(choices)[:40])}.", "gone")
    now = _facts([here])
    if not now or not now[0]["states"] & {_ENABLED, _SENSITIVE}:
        raise Failed(f"“{parts[-1]}” is switched off in the app right now.", "off")
    if not _do(here):
        raise Failed(f"“{parts[-1]}” cannot be chosen.")
    return {"pressed": " > ".join(parts), "app": found["name"]}


def scroll(number: int, direction: str = "down") -> dict:
    element = _again(number)
    done = {"scrolled": direction, "app": element.app["name"]}
    if direction == "here":
        if _try(_ask, element.ref, "Component", "ScrollTo", "u", 6):
            return done
        raise Failed("That cannot be scrolled to. Scroll up or down.")
    if direction not in {"up", "down"}:
        raise Failed("Scroll up or down.")
    ref = element.ref
    for _ in range(12):  # the bar belongs to one of the boxes around it
        height = (_try(_ask, ref, "Component", "GetExtents", "u", 1) or (0, 0, 0, 0))[3]
        for child in _facts(_try(_ask, ref, "Accessible", "GetChildren") or [])[:60]:
            if child["role"] == _SCROLL_BAR and _ACROSS not in child["states"]:
                now = _get(child["ref"], "Value", "CurrentValue")
                step = max(height * 0.8, 50) * (1 if direction == "down" else -1)
                low, high = (_get(child["ref"], "Value", f"{edge}Value")
                             for edge in ("Minimum", "Maximum"))
                _talk("apps", *child["ref"], _PROPERTIES, "Set", "ssv", _ATSPI + "Value",
                      "CurrentValue", ("d", min(max(now + step, low), high)))
                return done
        parent = _try(_get, ref, "Accessible", "Parent")
        if not parent or parent[1] == _NOTHING:
            break
        ref = tuple(parent)
    _combine(element.app, "pagedown" if direction == "down" else "pageup")
    return done


def picture(folder: str, app: str | None = None) -> dict:
    raise Failed("Neo cannot take pictures of the screen on Linux yet.", "permission")


# -- the person -------------------------------------------------------------------------

_LOCKERS = (
    ("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver"),
    ("org.freedesktop.ScreenSaver", "/ScreenSaver"),
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver"),
    ("org.cinnamon.ScreenSaver", "/org/cinnamon/ScreenSaver"),
    ("org.mate.ScreenSaver", "/org/mate/ScreenSaver"),
    ("org.xfce.ScreenSaver", "/org/xfce/ScreenSaver"),
)


def locked() -> bool:
    """Whether the lock screen covers everything, or another person is using the computer."""

    said = []
    for name in ("LockedHint", "Active"):
        answer = _try(_talk, "system", "org.freedesktop.login1",
                      "/org/freedesktop/login1/session/auto", _PROPERTIES, "Get", "ss",
                      "org.freedesktop.login1.Session", name, start=False)
        if answer:
            said.append(answer[0] if name == "LockedHint" else not answer[0])
    for who, where in _LOCKERS:
        answer = _try(_talk, "session", who, where, who, "GetActive", start=False)
        if answer:
            said.append(answer[0])
    if not said:
        raise Failed(
            "This desktop does not say whether it is locked, and Neo uses no app while nobody "
            "can see it. Tell the user.", "locked",
        )
    return any(said)


def _raw_rest() -> float | None:
    screen = _screen()
    seconds = screen.idle() if screen else None
    if seconds is None:
        answer = _try(_talk, "session", "org.gnome.Mutter.IdleMonitor",
                      "/org/gnome/Mutter/IdleMonitor/Core", "org.gnome.Mutter.IdleMonitor",
                      "GetIdletime", start=False)
        seconds = answer[0] / 1000 if answer else None
    return seconds


def _persons_rest() -> float | None:
    """Seconds since the person last touched anything. Neo's own keys are counted as input too."""

    global _person_last
    seconds, now = _raw_rest(), time.monotonic()
    if seconds is None:
        return None
    if _person_last is None or now - seconds > _own_last + 0.3:
        _person_last = now - seconds
    return now - _person_last


def idle() -> dict:
    """Seconds since the person last touched the mouse or the keyboard, and what is in front.

    Some Wayland desktops do not say. There a window that opens does not take the keyboard from
    another by itself, and Neo cannot press keys at all, so nobody is disturbed.
    """

    front, rest = _front(), _persons_rest()
    return {"seconds": 3600.0 if rest is None else rest, "front": _plain(front) if front else None}


def status() -> dict:
    try:
        shut = locked()
    except Failed:
        shut = True
    return {"control": _describes_itself(), "pictures": False, "locked": shut,
            "keys": _screen() is not None}


def ask(what: str) -> dict:
    """The person pressed the button for it: apps describe themselves from now on."""

    if what == "control":
        try:
            _talk("session", "org.a11y.Bus", "/org/a11y/bus", _PROPERTIES, "Set", "ssv",
                  "org.a11y.Status", "IsEnabled", ("b", True))
        except BusError as exc:
            raise Failed(
                "This desktop has no accessibility service. It is in the package at-spi2-core.",
                "permission",
            ) from exc
    return status()


#: Whether ``locked`` can be asked while a step is going on. It has its own connection there.
LOOKS_BESIDE = True

def selection(app: str | None = None) -> dict:
    """The text the person has selected in an app, and the address of the page it is on
    (see ``mac.py``). Every part of a page has its own piece of what is selected."""

    _allowed("read what you have selected")
    window = _window_of(_find_app(app))
    if window is None:
        return {"text": "", "address": None}
    _tree(window, time.monotonic() + 2)
    nodes = [node for node in _all(window) if node["role"] != _PASSWORD]
    many = _many([(*node["ref"], _ATSPI + "Text", "GetNSelections") for node in nodes])
    parts = []
    for node, number in zip(nodes, many, strict=True):
        ends = _try(_talk, "apps", *node["ref"], _ATSPI + "Text", "GetSelection", "i", 0) if (
            number) else None
        if ends:
            said = _try(_ask, node["ref"], "Text", "GetText", "ii", *ends[:2])
            # What stands for a part inside this one, which gives its own piece.
            parts.append(str(said or "").replace("\ufffc", ""))
    page = next((node for node in nodes if node["role"] in _WEB), None)
    return {"text": "\n".join(part for part in parts if part.strip()),
            "address": _address(page["ref"]) if page else None}


OPERATIONS = {
    "apps": running_apps, "find": find, "open": open_thing, "look": look, "press": press,
    "type": type_text, "key": key, "menu": menu, "scroll": scroll, "picture": picture, "idle": idle,
    "status": status, "ask": ask, "frame": frame, "selection": selection,
}


def sign(stopped):
    from linux_sign import Sign

    return Sign(stopped, Failed)
