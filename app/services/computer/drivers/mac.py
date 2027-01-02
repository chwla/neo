"""Seeing and using the apps on a Mac, through the accessibility interface macOS has for it.

Runs in a small process of its own (``host.py``), with nothing but Python and macOS: no
package, no compiled helper. An app is read as a list of named controls and used by name, the
way a screen reader does it. That works without a picture, so with any model, and it does not
move the mouse. An app comes to the front for a menu or a shortcut only, and only for that
moment, so the person can go on working meanwhile.
"""

from __future__ import annotations

import ctypes
import difflib
import plistlib
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from ctypes import POINTER, byref, c_bool, c_double, c_int32, c_long, c_uint32, c_void_p
from functools import lru_cache
from pathlib import Path

_FRAMEWORKS = "/System/Library/Frameworks/{0}.framework/{0}"
CF = ctypes.CDLL(_FRAMEWORKS.format("CoreFoundation"))
AS = ctypes.CDLL(_FRAMEWORKS.format("ApplicationServices"))
CG = ctypes.CDLL(_FRAMEWORKS.format("CoreGraphics"))
AK = ctypes.CDLL(_FRAMEWORKS.format("AppKit"))
OBJC = ctypes.CDLL("/usr/lib/libobjc.A.dylib")

UTF8 = 0x08000100
MAX_ELEMENTS = 350
MAX_SECONDS = 2.5


class Point(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class Size(ctypes.Structure):
    _fields_ = [("w", c_double), ("h", c_double)]


class Range(ctypes.Structure):
    _fields_ = [("start", c_long), ("length", c_long)]


def _declare(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype, function.argtypes = result, list(arguments)
    return function


_release = _declare(CF, "CFRelease", None, c_void_p)
_retain = _declare(CF, "CFRetain", c_void_p, c_void_p)
_type_of = _declare(CF, "CFGetTypeID", ctypes.c_ulong, c_void_p)
_hash = _declare(CF, "CFHash", ctypes.c_ulong, c_void_p)
_equal = _declare(CF, "CFEqual", c_bool, c_void_p, c_void_p)
_make_string = _declare(
    CF, "CFStringCreateWithCString", c_void_p, c_void_p, ctypes.c_char_p, c_uint32
)
_string_length = _declare(CF, "CFStringGetLength", c_long, c_void_p)
_string_get = _declare(
    CF, "CFStringGetCString", c_bool, c_void_p, ctypes.c_char_p, c_long, c_uint32
)
_number_get = _declare(CF, "CFNumberGetValue", c_bool, c_void_p, c_long, c_void_p)
_boolean_get = _declare(CF, "CFBooleanGetValue", c_bool, c_void_p)
_array_count = _declare(CF, "CFArrayGetCount", c_long, c_void_p)
_array_at = _declare(CF, "CFArrayGetValueAtIndex", c_void_p, c_void_p, c_long)
_make_array = _declare(
    CF, "CFArrayCreate", c_void_p, c_void_p, POINTER(c_void_p), c_long, c_void_p
)
_make_dictionary = _declare(
    CF, "CFDictionaryCreate", c_void_p, c_void_p, POINTER(c_void_p), POINTER(c_void_p), c_long,
    c_void_p, c_void_p,
)
_dictionary_get = _declare(CF, "CFDictionaryGetValue", c_void_p, c_void_p, c_void_p)
_url_string = _declare(CF, "CFURLGetString", c_void_p, c_void_p)
_run_loop = _declare(CF, "CFRunLoopRunInMode", c_int32, c_void_p, c_double, c_bool)

_ax_app = _declare(AS, "AXUIElementCreateApplication", c_void_p, c_int32)
_ax_get = _declare(
    AS, "AXUIElementCopyAttributeValue", c_int32, c_void_p, c_void_p, POINTER(c_void_p)
)
_ax_get_many = _declare(
    AS, "AXUIElementCopyMultipleAttributeValues", c_int32, c_void_p, c_void_p, c_uint32,
    POINTER(c_void_p),
)
_ax_ask_about = _declare(
    AS, "AXUIElementCopyParameterizedAttributeValue", c_int32, c_void_p, c_void_p, c_void_p,
    POINTER(c_void_p),
)
_ax_set = _declare(AS, "AXUIElementSetAttributeValue", c_int32, c_void_p, c_void_p, c_void_p)
_ax_settable = _declare(
    AS, "AXUIElementIsAttributeSettable", c_int32, c_void_p, c_void_p, POINTER(c_bool)
)
_ax_actions = _declare(AS, "AXUIElementCopyActionNames", c_int32, c_void_p, POINTER(c_void_p))
_ax_do = _declare(AS, "AXUIElementPerformAction", c_int32, c_void_p, c_void_p)
_ax_timeout = _declare(AS, "AXUIElementSetMessagingTimeout", c_int32, c_void_p, ctypes.c_float)
_ax_value = _declare(AS, "AXValueGetValue", c_bool, c_void_p, c_uint32, c_void_p)
_ax_make_value = _declare(AS, "AXValueCreate", c_void_p, c_uint32, c_void_p)
_ax_value_type = _declare(AS, "AXValueGetType", c_uint32, c_void_p)
_ax_trusted = _declare(AS, "AXIsProcessTrusted", c_bool)
_ax_ask = _declare(AS, "AXIsProcessTrustedWithOptions", c_bool, c_void_p)

_screen_allowed = _declare(CG, "CGPreflightScreenCaptureAccess", c_bool)
_screen_ask = _declare(CG, "CGRequestScreenCaptureAccess", c_bool)
_windows = _declare(CG, "CGWindowListCopyWindowInfo", c_void_p, c_uint32, c_uint32)
_session = _declare(CG, "CGSessionCopyCurrentDictionary", c_void_p)
_since_input = _declare(
    CG, "CGEventSourceSecondsSinceLastEventType", c_double, c_int32, c_uint32
)
_key_event = _declare(
    CG, "CGEventCreateKeyboardEvent", c_void_p, c_void_p, ctypes.c_uint16, c_bool
)
_event_flags = _declare(CG, "CGEventSetFlags", None, c_void_p, ctypes.c_uint64)
_event_text = _declare(
    CG, "CGEventKeyboardSetUnicodeString", None, c_void_p, ctypes.c_ulong, c_void_p
)
_event_to_app = _declare(CG, "CGEventPostToPid", None, c_int32, c_void_p)
_event_post = _declare(CG, "CGEventPost", None, c_uint32, c_void_p)
_mouse_event = _declare(
    CG, "CGEventCreateMouseEvent", c_void_p, c_void_p, c_uint32, Point, c_uint32
)
_scroll_event = _declare(
    CG, "CGEventCreateScrollWheelEvent2", c_void_p, c_void_p, c_uint32, c_uint32, c_int32,
    c_int32, c_int32,
)
_event_place = _declare(CG, "CGEventSetLocation", None, c_void_p, Point)
_event_now = _declare(CG, "CGEventCreate", c_void_p, c_void_p)
_event_at = _declare(CG, "CGEventGetLocation", Point, c_void_p)

_TYPES = {
    name: _declare(library, f"{name}GetTypeID", ctypes.c_ulong)()
    for name, library in (
        ("CFString", CF), ("CFNumber", CF), ("CFBoolean", CF), ("CFArray", CF), ("CFURL", CF),
        ("AXValue", AS), ("AXUIElement", AS),
    )
}
_ARRAY_CALLBACKS = ctypes.addressof(c_void_p.in_dll(CF, "kCFTypeArrayCallBacks"))
_KEY_CALLBACKS = ctypes.addressof(c_void_p.in_dll(CF, "kCFTypeDictionaryKeyCallBacks"))
_VALUE_CALLBACKS = ctypes.addressof(c_void_p.in_dll(CF, "kCFTypeDictionaryValueCallBacks"))
_TRUE = c_void_p.in_dll(CF, "kCFBooleanTrue")
_FALSE = c_void_p.in_dll(CF, "kCFBooleanFalse")
_DEFAULT_MODE = c_void_p.in_dll(CF, "kCFRunLoopDefaultMode")

_strings: dict[str, int] = {}


def _cf(text: str) -> int:
    """A constant name as macOS wants it. Kept: the same few dozen are used all the time."""

    if text not in _strings:
        _strings[text] = _make_string(None, text.encode(), UTF8)
    return _strings[text]


class Failed(Exception):
    """An action that could not be done, in words for the model. ``kind`` is for Neo."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


class Ref:
    """One of macOS's own objects, let go of when Python is done with it."""

    __slots__ = ("pointer",)

    def __init__(self, pointer: int, *, owned: bool = True) -> None:
        self.pointer = pointer if owned else _retain(pointer)

    def __del__(self) -> None:
        if self.pointer:
            _release(self.pointer)
            self.pointer = 0


def _text(pointer: int) -> str:
    room = _string_length(pointer) * 4 + 1
    buffer = ctypes.create_string_buffer(room)
    return buffer.value.decode("utf-8", "replace") if _string_get(
        pointer, buffer, room, UTF8
    ) else ""


def _python(pointer: int | None):
    """What a value macOS returned means, or None for "not there"."""

    if not pointer:
        return None
    kind = _type_of(pointer)
    if kind == _TYPES["CFString"]:
        return _text(pointer)
    if kind == _TYPES["CFBoolean"]:
        return bool(_boolean_get(pointer))
    if kind == _TYPES["CFNumber"]:
        number = c_double()
        return number.value if _number_get(pointer, 13, byref(number)) else None
    if kind == _TYPES["CFArray"]:
        return [_python(_array_at(pointer, i)) for i in range(_array_count(pointer))]
    if kind == _TYPES["AXUIElement"]:
        return Ref(pointer, owned=False)
    if kind == _TYPES["CFURL"]:
        return _text(_url_string(pointer))
    if kind == _TYPES["AXValue"]:
        place = {1: Point, 2: Size}.get(_ax_value_type(pointer))
        if place is None:
            return None
        value = place()
        _ax_value(pointer, 1 if place is Point else 2, byref(value))
        return value
    return None


_ERRORS = {
    -25211: ("Neo is not allowed to use other apps on this Mac yet.", "permission"),
    -25202: ("That is no longer on the screen. Look again.", "changed"),
    -25204: ("The app is not answering right now. Wait a moment and look again.", "busy"),
}


def _check(code: int, doing: str) -> None:
    if code == 0:
        return
    message, kind = _ERRORS.get(code, (f"The app did not let Neo {doing}.", "failed"))
    raise Failed(message, kind)


def get(element: Ref, name: str):
    value = c_void_p()
    code = _ax_get(element.pointer, _cf(name), byref(value))
    if code in (-25211, -25204):
        _check(code, "read it")
    if code or not value.value:
        return None
    holder = Ref(value.value)
    return _python(holder.pointer)


_NAMES = (
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPosition", "AXSize",
    "AXEnabled", "AXFocused", "AXChildren", "AXPlaceholderValue", "AXTitleUIElement",
    "AXVisibleChildren", "AXHelp", "AXURL", "AXSelected",
)
_names_array = None


def _all(element: Ref) -> dict:
    """The attributes a look needs, in one question to the app instead of sixteen."""

    global _names_array
    if _names_array is None:
        pointers = (c_void_p * len(_NAMES))(*[_cf(name) for name in _NAMES])
        _names_array = _make_array(None, pointers, len(_NAMES), _ARRAY_CALLBACKS)
    values = c_void_p()
    code = _ax_get_many(element.pointer, _names_array, 0, byref(values))
    if code in (-25211, -25204):
        _check(code, "read it")
    if code or not values.value:
        return {}
    holder = Ref(values.value)
    return dict(zip(_NAMES, _python(holder.pointer), strict=False))


# -- the apps ---------------------------------------------------------------------------


def _send(target, selector: str, *arguments, result=c_void_p, types=()):
    call = ctypes.CFUNCTYPE(result, c_void_p, c_void_p, *types)(("objc_msgSend", OBJC))
    return call(target, OBJC.sel_registerName(selector.encode()), *arguments)


OBJC.sel_registerName.restype = c_void_p
OBJC.objc_getClass.restype = c_void_p


def _objc_text(pointer) -> str:
    raw = _send(pointer, "UTF8String", result=ctypes.c_char_p) if pointer else None
    return raw.decode("utf-8", "replace") if raw else ""


def _workspace():
    # macOS only tells a process about started and closed apps while it listens.
    _run_loop(_DEFAULT_MODE, 0.02, False)
    return _send(OBJC.objc_getClass(b"NSWorkspace"), "sharedWorkspace")


def _app_of(running) -> dict:
    return {
        "name": _objc_text(_send(running, "localizedName")),
        "id": _objc_text(_send(running, "bundleIdentifier")),
        "pid": _send(running, "processIdentifier", result=c_int32),
    }


def running_apps() -> list[dict]:
    pool = _send(_send(OBJC.objc_getClass(b"NSAutoreleasePool"), "alloc"), "init")
    try:
        workspace = _workspace()
        front = _send(workspace, "frontmostApplication")
        front_pid = _send(front, "processIdentifier", result=c_int32) if front else 0
        listed = _send(workspace, "runningApplications")
        apps = []
        for index in range(_send(listed, "count", result=ctypes.c_ulong)):
            running = _send(listed, "objectAtIndex:", index, types=(ctypes.c_ulong,))
            # The ones a person would call open: those with a place in the Dock.
            if _send(running, "activationPolicy", result=c_long) == 0:
                app = _app_of(running)
                apps.append({**app, "front": app["pid"] == front_pid})
        return apps
    finally:
        _send(pool, "drain", result=None)


def _find_app(wanted: str | None) -> dict:
    apps = running_apps()
    if not wanted:
        found = next((app for app in apps if app["front"]), None)
        if found is None:
            raise Failed("No app is open. Open one first.", "gone")
        return found
    key = wanted.strip().casefold().removesuffix(".app")
    for test in (
        lambda app: key in (app["name"].casefold(), app["id"].casefold()),
        lambda app: app["name"].casefold().startswith(key),
        lambda app: key in app["name"].casefold(),
    ):
        found = next((app for app in apps if test(app)), None)
        if found:
            return found
    names = ", ".join(app["name"] for app in apps)
    raise Failed(f"{wanted} is not open. Open now: {names}.", "gone")


_FOLDERS = (
    "/Applications", "/Applications/Utilities", "/System/Applications",
    "/System/Applications/Utilities", "~/Applications",
)


def installed() -> list[dict]:
    """Every app a person would find in the Applications folder."""

    found = [{"name": "Finder", "path": "/System/Library/CoreServices/Finder.app"}]
    for folder in _FOLDERS:
        for path in sorted(Path(folder).expanduser().glob("*.app")):
            found.append({"name": path.stem, "path": str(path)})
    return found


def _bundle_id(path: str) -> str:
    try:
        with open(Path(path) / "Contents" / "Info.plist", "rb") as handle:
            return str(plistlib.load(handle).get("CFBundleIdentifier") or "")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return ""


def find(name: str) -> dict:
    """The app a person means by a name, open or not. ``chrome`` is Google Chrome."""

    try:
        return {**_find_app(name), "open": True}
    except Failed:
        pass
    key_ = name.strip().casefold().removesuffix(".app")
    apps = installed()
    for test in (
        lambda known: known == key_, lambda known: known.startswith(key_),
        lambda known: key_ in known,
    ):
        for app in apps:
            if key_ and test(app["name"].casefold()):
                return {**app, "id": _bundle_id(app["path"]), "open": False}
    near = difflib.get_close_matches(name, [app["name"] for app in apps], 5, 0.5)
    raise Failed(
        f"This Mac has no app called {name}." + (f" Close: {', '.join(near)}." if near else ""),
        "gone",
    )


def open_thing(kind: str, target: str) -> dict:
    """Open an app, a file or a web page, as a double click would."""

    app = find(target) if kind == "app" else None
    command = ["/usr/bin/open", target]
    if app:
        command = ["/usr/bin/open", *(["-b", app["id"]] if app["id"] else ["-a", app["name"]])]
    done = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)
    if done.returncode:
        raise Failed(f"This Mac could not open {target}.", "gone")
    if app is None:
        time.sleep(0.6)
        front = next((one for one in running_apps() if one["front"]), None)
        return {"opened": target, "app": front}
    for _ in range(80):
        try:
            started = _find_app(app["id"] or app["name"])
            if app["open"] or _has_window(started["pid"]):
                return {"opened": started["name"], "app": started}
        except Failed:
            pass
        time.sleep(0.1)
    return {"opened": app["name"], "app": None}


def _window_list() -> list[dict]:
    from mac_words import bounds

    pointer = _windows(1 | 16, 0)  # on the screen, without the desktop itself
    if not pointer:
        return []
    holder = Ref(pointer)
    found = []
    for index in range(_array_count(holder.pointer)):
        row = _array_at(holder.pointer, index)
        found.append({
            "pid": int(_python(_dictionary_get(row, _cf("kCGWindowOwnerPID"))) or 0),
            "layer": int(_python(_dictionary_get(row, _cf("kCGWindowLayer"))) or 0),
            "number": int(_python(_dictionary_get(row, _cf("kCGWindowNumber"))) or 0),
            "place": bounds(_dictionary_get(row, _cf("kCGWindowBounds"))),
        })
    return found


def _has_window(pid: int) -> bool:
    return any(row["pid"] == pid and row["layer"] == 0 for row in _window_list())


# -- looking ----------------------------------------------------------------------------

_ROLES = {
    "AXButton": "button", "AXTextField": "text field", "AXTextArea": "text area",
    "AXCheckBox": "checkbox", "AXRadioButton": "option", "AXPopUpButton": "menu button",
    "AXMenuButton": "menu button", "AXComboBox": "text field", "AXLink": "link",
    "AXSlider": "slider", "AXTabGroup": "tabs", "AXRow": "row", "AXMenuItem": "menu item",
    "AXDisclosureTriangle": "disclosure", "AXIncrementor": "stepper", "AXCell": "cell",
    "AXMenuBarItem": "menu", "AXDateField": "date field", "AXTimeField": "time field",
    "AXColorWell": "colour", "AXSwitch": "switch", "AXDockItem": "dock item",
}
#: Worth reading but nothing to press.
_WORDS = {"AXStaticText", "AXHeading", "AXImage", "AXProgressIndicator", "AXValueIndicator"}
#: The buttons every window has in its corner. cmd+w closes a window.
_FRAME = {"AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"}
#: Marks that say which way a text runs. They cannot be seen, and a number with them in it is
#: no longer the number. The joiners that Hindi and many emoji need are not among them.
_DIRECTION = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


class Element:
    """A control as it was when Neo looked, so that it can be checked before it is used."""

    def __init__(self, ref: Ref | None, role: str, name: str, app: dict, place) -> None:
        self.ref, self.role, self.name, self.app, self.place = ref, role, name, app, place
        #: Words that were read in a picture of the window have no ``ref``, only a place.
        self.box: tuple[float, float, float, float] | None = None


#: The controls of the last look, by number.
_seen: dict[int, Element] = {}
_seen_window: tuple[Ref | None, str] = (None, "")
_last_number = 0


def _number_for(before: dict[int, list[tuple[int, Element]]], ref: Ref, role: str, name: str):
    """The number a control already has, or a new one. A number never means two controls.

    Keeping it lets Neo tell a model only what changed after a step, which is most of the
    difference between a second and a minute on a slow computer.
    """

    global _last_number
    for number, element in before.get(_hash(ref.pointer), ()):
        if (element.role, element.name) == (role, name) and _equal(
            element.ref.pointer, ref.pointer
        ):
            return number
    _last_number += 1
    return _last_number


def _short(value, limit: int, lines: bool = False) -> str:
    text = _DIRECTION.sub("", value) if isinstance(value, str) else ""
    rows = [" ".join(row.split()) for row in (text.splitlines() if lines else [text])]
    text = "\n".join(rows).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _name_of(facts: dict) -> str:
    title = facts.get("AXTitleUIElement")
    linked = get(title, "AXValue") or get(title, "AXTitle") if isinstance(title, Ref) else None
    for value in (
        facts.get("AXTitle"), facts.get("AXDescription"), linked,
        facts.get("AXPlaceholderValue"), facts.get("AXHelp"),
    ):
        if isinstance(value, str) and value.strip():
            return _short(value, 120)
    return ""


def _words_below(ref: Ref, depth: int = 0) -> str:
    """The text inside a row or a button that has no name of its own."""

    if depth > 4:
        return ""
    words, pictures = [], []
    for child in (get(ref, "AXChildren") or [])[:12]:
        if not isinstance(child, Ref):
            continue
        role = get(child, "AXRole")
        said = get(child, "AXValue") if role == "AXStaticText" else None
        said = said or get(child, "AXTitle") or get(child, "AXDescription")
        said = said if isinstance(said, str) and said else _words_below(child, depth + 1)
        (pictures if role == "AXImage" else words).append(said)
    # What a picture is called counts only where there are no words: "Downloads", not
    # "Downloads arrow down circle".
    return _short(" ".join(word for word in words if word), 120) or _short(
        " ".join(word for word in pictures if word), 120
    )


#: With fewer names than this, an app does not say what its window shows.
_FEW = 4


def _read_words(app: dict, window: Ref | None) -> list[tuple[str, tuple]]:
    """The words in a picture of the app's window, each with its place on the screen."""

    import mac_words

    rows = [row for row in _window_list() if row["pid"] == app["pid"] and row["layer"] == 0]
    corner = get(window, "AXPosition") if window else None
    row = next((row for row in rows if corner and abs(row["place"][0] - corner.x) < 3
                and abs(row["place"][1] - corner.y) < 3), rows[0] if rows else None)
    if row is None:
        return []
    x, y, wide, high = row["place"]
    return [(_short(text, 160), (x + left * wide, y + top * high, w * wide, h * high))
            for text, left, top, w, h in mac_words.read(row["number"])]


def _add_words(app: dict, window: Ref | None, result: dict, before: list) -> None:
    global _last_number
    for text, box in _read_words(app, window)[:MAX_ELEMENTS]:
        centre = (box[0] + box[2] / 2, box[1] + box[3] / 2)
        number = next((number for number, old in before if old.name == text
                       and max(abs(a - b) for a, b in zip(old.place, centre, strict=True)) < 12),
                      None)
        if number is None or number in _seen:
            _last_number += 1
            number = _last_number
        _seen[number] = element = Element(None, "words", text, app, centre)
        element.box = box
        result["items"].append({"id": number, "role": "words", "name": text, "value": None})


def look(app: str | None = None, pictures: bool = False) -> dict:
    """What is in the front window of an app: its text, and its controls with a number.

    ``pictures``: where the app does not say it, read the words in a picture of the window."""

    global _seen_window
    if not _ax_trusted():
        _check(-25211, "look")
    found = _find_app(app)
    root = Ref(_ax_app(found["pid"]))
    _ax_timeout(root.pointer, 2.0)
    browser = _wake(root, found)
    # Without a window some apps name themselves as one, and then hold themselves for ever.
    window = next(
        (one for one in (
            get(root, "AXFocusedWindow"), get(root, "AXMainWindow"),
            *(get(root, "AXWindows") or []),
        ) if isinstance(one, Ref) and get(one, "AXRole") != "AXApplication"),
        None,
    )
    before: dict[int, list[tuple[int, Element]]] = {}
    words = [(number, element) for number, element in _seen.items() if element.ref is None]
    for number, element in _seen.items():
        if element.ref is not None:
            before.setdefault(_hash(element.ref.pointer), []).append((number, element))
    _seen.clear()
    result = {"app": found, "window": None, "items": [], "cut": False, "menus": []}
    bar = get(root, "AXMenuBar")
    if isinstance(bar, Ref):
        result["menus"] = [
            title for item in (get(bar, "AXChildren") or [])[1:]
            if isinstance(item, Ref) and (title := get(item, "AXTitle"))
        ]
    if window is None:
        _seen_window = (None, "")
        _where_unnamed(found, None, result, pictures, words)
        return result
    result["window"] = _short(get(window, "AXTitle") or "", 160)
    _seen_window = (window, result["window"])
    page = _page(window)
    until = time.monotonic() + (3 if browser else 0)
    while (page is None or not get(page, "AXChildren")) and time.monotonic() < until:
        time.sleep(0.05)  # it only now begins to describe its pages
        page = _page(window)
    result["no_page"] = browser and page is None  # its buttons are there, its page is not
    url = get(page, "AXURL") if page else None
    result["address"] = url if isinstance(url, str) else None
    # A question the app asks first (save changes?) covers the rest, so it is all there is.
    sheets = [
        child for child in get(window, "AXChildren") or []
        if isinstance(child, Ref) and get(child, "AXRole") == "AXSheet"
    ]
    result["question"] = bool(sheets) or get(window, "AXRole") == "AXSheet" or (
        get(window, "AXModal") is True
    )
    deadline = time.monotonic() + MAX_SECONDS
    _walk(sheets[0] if sheets else window, found, result, deadline, before)
    if not browser and not result["cut"]:
        _where_unnamed(found, window, result, pictures, words)
    return result


def _where_unnamed(
    app: dict, window: Ref | None, result: dict, pictures: bool, before: list
) -> None:
    named = sum(1 for item in result["items"] if item.get("name") or item.get("text"))
    if named >= _FEW or not (window or _has_window(app["pid"])):
        return
    if not pictures or not _screen_allowed():
        result["unnamed"] = "not allowed" if pictures else "not read"
        return
    _add_words(app, window, result, before)
    result["unnamed"] = "read"
    result["window"] = result["window"] or ""


def _wake(root: Ref, app: dict) -> bool:
    """Apps built on a browser only describe their pages once something asks for it.

    Most have a switch for programs like this one. Chrome, Edge and Brave do not know it: they
    begin, within half a second, when they are asked what kind of thing they are. Whether this
    is one of those.
    """

    _ax_set(root.pointer, _cf("AXManualAccessibility"), _TRUE)
    if not _is_chromium(app["name"]):
        return False
    get(root, "AXRole")
    _let_press(root, app["pid"])
    return True


#: The browsers whose full description Neo switched on, and when (by process).
_described: dict[int, float] = {}
_TAKES_SECONDS = 4.0


def _let_press(root: Ref, pid: int) -> None:
    """What is on a page can only be pressed while the browser describes it in full.

    Without that Edge lists no way to press a button on a page, and says it worked when asked to.
    The switch works two seconds after it was asked for, and asking again starts them anew.
    """

    if get(root, "AXEnhancedUserInterface") is True:
        return
    now = time.monotonic()
    if now - _described.get(pid, -_TAKES_SECONDS) >= _TAKES_SECONDS:
        _described[pid] = now
        _ax_set(root.pointer, _cf("AXEnhancedUserInterface"), _TRUE)


def leave() -> None:
    """Neo needs the browsers no longer: the full description costs them time on large pages."""

    for pid in _described:
        _ax_set(_ax_app(pid), _cf("AXEnhancedUserInterface"), _FALSE)
    _described.clear()


@lru_cache(maxsize=64)
def _is_chromium(name: str) -> bool:
    path = next((one["path"] for one in installed() if one["name"] == name), "")
    return bool(path) and any(
        not one.parents[3].name.startswith("Electron ")
        for one in (Path(path) / "Contents" / "Frameworks").glob(
            "*Framework.framework/Versions/*/Helpers/*crashpad*")
    )


def _page(window: Ref) -> Ref | None:
    """The page a browser window shows. Neo must not use its own page (see ``policy``)."""

    queue, until = [window], time.monotonic() + 1
    while queue and time.monotonic() < until:
        ref = queue.pop(0)
        if get(ref, "AXRole") == "AXWebArea":
            return ref
        queue += [c for c in (get(ref, "AXChildren") or [])[:40] if isinstance(c, Ref)]
    return None


def _walk(top: Ref, app: dict, result: dict, deadline: float, before: dict) -> None:
    ends = {"up": False, "down": False, "sure": True}
    _walk_through(top, app, result, deadline, before, ends)
    result["more"] = (
        "both" if ends["up"] and ends["down"] else "up" if ends["up"]
        else "down" if ends["down"] else "none" if ends["sure"] and not result["cut"] else None
    )


def _scrolled(area: Ref, ends: dict) -> None:
    """Whether a part of the window goes on above or below what it shows."""

    bar = get(area, "AXVerticalScrollBar")
    where = get(bar, "AXValue") if isinstance(bar, Ref) else None
    if isinstance(where, (int, float)) and get(bar, "AXEnabled") is not False:
        ends["up"] |= where > 0.001
        ends["down"] |= where < 0.999


def _walk_through(
    top: Ref, app: dict, result: dict, deadline: float, before: dict, ends: dict
) -> None:
    items, stack = result["items"], [(top, 0)]
    frame = _all(top)
    corner, extent = frame.get("AXPosition"), frame.get("AXSize")
    while stack:
        if len(items) >= MAX_ELEMENTS or time.monotonic() > deadline:
            result["cut"] = True
            return
        ref, depth = stack.pop()
        facts = _all(ref)
        role = facts.get("AXRole") or ""
        place, size = facts.get("AXPosition"), facts.get("AXSize")
        if isinstance(place, Point) and isinstance(size, Size) and isinstance(corner, Point):
            outside = (
                place.x > corner.x + extent.w or place.y > corner.y + extent.h
                or place.x + size.w < corner.x or place.y + size.h < corner.y
            )
            if size.w * size.h > 0 and outside:
                if place.y > corner.y + extent.h:
                    ends["down"] = True
                elif place.y + size.h < corner.y:
                    ends["up"] = True
                continue
        if facts.get("AXSubrole") in _FRAME:
            continue
        children = facts.get("AXVisibleChildren") or facts.get("AXChildren") or []
        if role == "AXScrollArea":
            _scrolled(ref, ends)
        elif role == "AXWebArea":
            ends["sure"] = False  # a page may only make its rows once they are scrolled to
        if len(children) > 200:
            ends["down"] = True
        kind = _ROLES.get(role)
        secret = facts.get("AXSubrole") == "AXSecureTextField"
        name, value = _name_of(facts), facts.get("AXValue")
        if kind or secret:
            if not name and kind in {"row", "cell", "button", "link"}:
                name = _words_below(ref)
            number = _number_for(before, ref, role, name)
            centre = (
                (place.x + size.w / 2, place.y + size.h / 2)
                if isinstance(place, Point) and isinstance(size, Size) else None
            )
            _seen[number] = Element(ref, role, name, app, centre)
            items.append({
                "id": number, "role": "password field" if secret else kind, "name": name,
                "value": None if secret else _shown(kind, value),
                "off": facts.get("AXEnabled") is False,
                "focused": facts.get("AXFocused") is True,
                "selected": facts.get("AXSelected") is True,
                "search": facts.get("AXSubrole") == "AXSearchField",
            })
            if secret or kind in {"button", "link", "checkbox", "option", "menu button", "row"}:
                if kind != "row" or name:
                    # Its words are its name already; controls inside a row still count.
                    children = [] if kind != "row" else [
                        c for c in children if isinstance(c, Ref) and _has_controls(c)
                    ]
        elif role in _WORDS:
            words = _short(value, 400) or name
            if words and not (items and items[-1].get("text") == words):
                items.append({"text": words})
        stack += [(c, depth + 1) for c in reversed(children) if isinstance(c, Ref)][:200]


def _shown(kind: str, value) -> str | None:
    if kind in {"checkbox", "option", "switch"}:
        return "on" if value == 1 or value is True else "off"
    if isinstance(value, str):
        if kind == "text area":
            return _short(value, 600, lines=True) or None
        return _short(value, 200) or None
    return f"{value:g}" if isinstance(value, float) and kind in {"slider", "stepper"} else None


def _has_controls(ref: Ref, depth: int = 0) -> bool:
    if get(ref, "AXRole") in {"AXButton", "AXCheckBox", "AXTextField", "AXPopUpButton", "AXLink"}:
        return True
    return depth < 2 and any(
        _has_controls(c, depth + 1)
        for c in (get(ref, "AXChildren") or [])[:8] if isinstance(c, Ref)
    )


# -- doing ------------------------------------------------------------------------------


def _again(number: int, careful: bool = False, to_use: bool = True) -> Element:
    """The control Neo saw under this number, if it is still that control.

    For a step the person was asked about, the window has to be the one they were shown too:
    between the question and the answer another message may have been opened.
    """

    window, title = _seen_window
    if careful and window and _short(get(window, "AXTitle") or "", 160) != title:
        raise Failed("The window changed since Neo looked. Look again.", "changed")
    element = _seen.get(number)
    if element is None:
        raise Failed(f"There is no control {number} in the last look. Look again.", "changed")
    if element.ref is None:
        return _words_again(element, window)
    facts = _all(element.ref)
    if facts.get("AXRole") != element.role:
        raise Failed("That is no longer on the screen. Look again.", "changed")
    name = _name_of(facts) or (
        _words_below(element.ref) if element.role in {"AXRow", "AXCell", "AXButton", "AXLink"}
        else ""
    )
    if name != element.name:
        raise Failed(
            f"The screen changed: that is now “{name}”, not “{element.name}”. Look again.",
            "changed",
        )
    if not to_use:
        return element
    if facts.get("AXEnabled") is False:
        raise Failed(f"“{element.name}” is switched off in the app right now.", "off")
    if facts.get("AXSubrole") == "AXSecureTextField":
        raise Failed("That is a password field. Only the person may fill it in.", "refused")
    return element


def _words_again(element: Element, window: Ref | None) -> Element:
    """Words are pressed by their place, so they have to stand there still."""

    for text, box in _read_words(element.app, window):
        centre = (box[0] + box[2] / 2, box[1] + box[3] / 2)
        if text == element.name and max(
            abs(a - b) for a, b in zip(element.place, centre, strict=True)
        ) < 12:
            element.place, element.box = centre, box
            return element
    raise Failed(f"“{element.name}” is no longer there. Look again.", "changed")


def frame(number: int) -> dict:
    """Where a control is on the screen now, to point at it."""

    element = _again(number, careful=True, to_use=False)
    if element.box is not None:
        return {"frame": list(element.box), "value": None}
    place, size = get(element.ref, "AXPosition"), get(element.ref, "AXSize")
    if not place or not size or min(size.w, size.h) < 1:
        raise Failed(f"“{element.name}” is not in sight. Scroll to it first.", "changed")
    value = None
    if element.role in {"AXTextField", "AXTextArea", "AXComboBox"} and (
        get(element.ref, "AXSubrole") != "AXSecureTextField"
    ):
        value = _short(get(element.ref, "AXValue"), 2000, lines=True)
    return {"frame": [place.x, place.y, size.w, size.h], "value": value}


def _can(element: Ref) -> list[str]:
    names = c_void_p()
    if _ax_actions(element.pointer, byref(names)) or not names.value:
        return []
    holder = Ref(names.value)
    return _python(holder.pointer) or []


def press(number: int, careful: bool = False) -> dict:
    element = _again(number, careful)
    if element.ref is None:
        _click(element)
        return {"pressed": element.name, "app": element.app["name"], "clicked": True}
    actions = _can(element.ref)
    if element.role in {"AXRow", "AXCell"} and "AXPress" not in actions:
        if _settable(element.ref, "AXSelected"):
            _check(_ax_set(element.ref.pointer, _cf("AXSelected"), _TRUE), "choose it")
            return {"pressed": element.name, "app": element.app["name"]}
    until = _described.get(element.app["pid"], -_TAKES_SECONDS) + _TAKES_SECONDS
    while "AXPress" not in actions and time.monotonic() < until and _in_page(element.ref):
        time.sleep(0.05)
        actions = _can(element.ref)
    ways = ["AXPress", "AXOpen", "AXPick", "AXConfirm"]
    if element.role in {"AXMenuButton", "AXPopUpButton", "AXComboBox"}:
        ways.append("AXShowMenu")  # of anything else that is the menu of the right mouse button
    if element.role in {"AXTextField", "AXTextArea"}:
        ways = []  # "confirm" would send off what is in it
    for action in ways:
        if action in actions:
            code = _ax_do(element.ref.pointer, _cf(action))
            # A button that opens a window of its own answers only when that is closed.
            if code != -25204:
                _check(code, "press it")
            return {"pressed": element.name, "app": element.app["name"]}
    if element.role in {"AXTextField", "AXTextArea", "AXComboBox"}:
        _check(_ax_set(element.ref.pointer, _cf("AXFocused"), _TRUE), "put the cursor there")
        return {"pressed": element.name, "app": element.app["name"]}
    _click(element)
    return {"pressed": element.name, "app": element.app["name"], "clicked": True}


def _click(element: Element) -> None:
    """A real click, for the few controls that take nothing else. This one moves the mouse."""

    if element.place is None:
        raise Failed("That cannot be pressed.", "failed")
    subprocess.run(
        ["/usr/bin/open", "-b", element.app["id"]], capture_output=True, timeout=10, check=False
    )
    time.sleep(0.25)
    now = Ref(_event_now(None))
    before = _event_at(now.pointer)
    for kind, spot in (*((kind, Point(*element.place)) for kind in (5, 1, 2)), (5, before)):
        event = Ref(_mouse_event(None, kind, spot, 0))  # move, down, up, and back again
        _event_post(0, event.pointer)
        time.sleep(0.03)


def _settable(element: Ref, name: str) -> bool:
    answer = c_bool()
    code = _ax_settable(element.pointer, _cf(name), byref(answer))
    return code == 0 and answer.value


def type_text(
    number: int, text: str, add: bool = False, enter: bool = False, careful: bool = False
) -> dict:
    """Put text into a field, all at once where the app allows it, else key by key."""

    element = _again(number, careful)
    if element.ref is None:
        raise Failed("Neo reads this window from a picture and cannot tell its fields apart, so "
                     "it does not write here. Ask the person to do that part.", "refused")
    before = get(element.ref, "AXValue")
    before = before if isinstance(before, str) else ""
    wanted = before + text if add else text
    _ax_set(element.ref.pointer, _cf("AXFocused"), _TRUE)
    done = {"typed": len(text), "app": element.app["name"], "in": element.name}
    # Pages listen for keys, so there the text is typed: set all at once, it is often ignored.
    if not _in_page(element.ref):
        put = _write(element, before, text, wanted, add)
        if put:
            if enter:
                _strike(element.app["pid"], *_combination("return"))
            return done
    if add:
        # Something may be selected, and the first letter would replace it.
        end = Range(len(before.encode("utf-16-le")) // 2, 0)
        chosen = Ref(_ax_make_value(4, byref(end)))
        _ax_set(element.ref.pointer, _cf("AXSelectedTextRange"), chosen.pointer)
    elif get(element.ref, "AXValue"):
        _combine(element.app, "cmd+a")
    begun = _cursor(element)
    for index, line in enumerate(text.split("\n")):
        if index:
            # Return alone sends the message in most chat apps. With Shift it is a new line.
            _still_there(element, begun)
            _strike(element.app["pid"], *_combination("shift+return"))
        for start in range(0, len(line), 16):
            _still_there(element, begun)
            _strike_text(element.app["pid"], line[start : start + 16])
            time.sleep(0.01)
    if enter:
        _still_there(element, begun)
        _strike(element.app["pid"], *_combination("return"))
    return {**done, "keys": True}


def _cursor(element: Element) -> tuple[int | None, bool]:
    """The app's own window in front, and whether this control says that it has the cursor."""

    window = get(Ref(_ax_app(element.app["pid"])), "AXFocusedWindow")
    return (
        _hash(window.pointer) if isinstance(window, Ref) else None,
        get(element.ref, "AXFocused") is True,
    )


def _still_there(element: Element, begun: tuple[int | None, bool]) -> None:
    """Keys go to one app, but there to whatever has the cursor, and the person may have moved it
    meanwhile. Some controls never say that they have it."""

    window, has_it = _cursor(element)
    if window != begun[0] or begun[1] and not has_it:
        raise Failed("Another window or field came to the front, so Neo stopped writing. A part of "
                     "the text may be there. Look again.", "changed")


def _write(element: Element, before: str, text: str, wanted: str, add: bool) -> bool:
    """The whole text at once, as a paste does. False when nothing arrived."""

    # A page that is only written to this way does not know it was changed, and is closed
    # without a question and with the text gone. So the last thing that happens to it is a
    # real key: the one that takes away a letter too many. (Typing all of it would let the
    # app correct words and quotation marks on the way.)
    page = element.role == "AXTextArea"
    if _insert(element.ref, before, f"{text}." if page else text, add):
        if page:
            _strike(element.app["pid"], *_combination("backspace"))
        for _ in range(20):
            now = get(element.ref, "AXValue")
            if now == wanted:
                return True
            time.sleep(0.05)
        if now != before:
            return True  # the app has its own way with it, and the next look shows it
    if page or not _settable(element.ref, "AXValue"):
        return False
    value = Ref(_make_string(None, wanted.encode(), UTF8))
    code = _ax_set(element.ref.pointer, _cf("AXValue"), value.pointer)
    return code == 0 and get(element.ref, "AXValue") == wanted


def _insert(ref: Ref, before: str, text: str, add: bool) -> bool:
    """Write over what is chosen, with the whole text or its end chosen."""

    length = len(before.encode("utf-16-le")) // 2
    place = Range(length, 0) if add else Range(0, length)
    chosen = Ref(_ax_make_value(4, byref(place)))
    if _ax_set(ref.pointer, _cf("AXSelectedTextRange"), chosen.pointer):
        return False
    value = Ref(_make_string(None, text.encode(), UTF8))
    return _ax_set(ref.pointer, _cf("AXSelectedText"), value.pointer) == 0


def _in_page(ref: Ref) -> bool:
    for _ in range(40):
        parent = get(ref, "AXParent")
        if not isinstance(parent, Ref):
            return False
        if get(parent, "AXRole") == "AXWebArea":
            return True
        ref = parent
    return False


_FLAGS = {
    "cmd": 1 << 20, "command": 1 << 20, "shift": 1 << 17, "alt": 1 << 19, "option": 1 << 19,
    "ctrl": 1 << 18, "control": 1 << 18,
}
_KEYS = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115,
    "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    **{letter: code for letter, code in zip(
        "asdfhgzxcvbqweryt123465=97-80]ou[ip", (
            0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24,
            25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35), strict=True)},
    "l": 37, "j": 38, "k": 40, ";": 41, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47,
}


def _combination(keys: str) -> tuple[int, int]:
    parts = [part.strip().lower() for part in keys.replace(" ", "").split("+") if part.strip()]
    flags, code = 0, None
    for part in parts:
        if part in _FLAGS:
            flags |= _FLAGS[part]
        elif part in _KEYS and code is None:
            code = _KEYS[part]
        else:
            raise Failed(f"Neo does not know the key “{part}”.", "failed")
    if code is None:
        raise Failed("Name one key, such as escape or cmd+n.", "failed")
    return code, flags


def _strike(pid: int, code: int, flags: int) -> None:
    for down in (True, False):
        event = Ref(_key_event(None, code, down))
        _event_flags(event.pointer, flags)
        _event_to_app(pid, event.pointer)
        time.sleep(0.01)


def _strike_text(pid: int, text: str) -> None:
    units = text.encode("utf-16-le")
    buffer = ctypes.create_string_buffer(units)
    for down in (True, False):
        event = Ref(_key_event(None, 0, down))
        _event_text(event.pointer, len(units) // 2, buffer)
        _event_to_app(pid, event.pointer)


def key(keys: str, app: str | None = None) -> dict:
    if not _ax_trusted():
        _check(-25211, "press a key")
    found = _find_app(app)
    _combine(found, keys)
    return {"key": keys, "app": found["name"]}


def _combine(app: dict, keys: str) -> None:
    code, flags = _combination(keys)
    # Shortcuts are only heard by the app in front. Other keys reach any app.
    with _in_front(app) if flags & _FLAGS["cmd"] else nullcontext():
        _strike(app["pid"], code, flags)


#: Clicks, movement, dragging, keys and scrolling. "Any input" also counts an app being opened,
#: and after opening one Neo took its own step for the person's hands and waited for them.
_HANDS = (1, 3, 5, 6, 10, 12, 22)


def _hands_at_rest() -> float:
    """Seconds since the person last touched the mouse or the keyboard."""

    return min(_since_input(1, kind) for kind in _HANDS)


@contextmanager
def _in_front(app: dict) -> Iterator[None]:
    """Bring an app forward for one step, and give the place back afterwards.

    Not while the person is typing or clicking somewhere else: that would land in this app.
    """

    before = next((one for one in running_apps() if one["front"]), None)
    if before and before["pid"] == app["pid"]:
        yield
        return
    until = time.monotonic() + 8
    while _hands_at_rest() < 1:
        if time.monotonic() > until:
            raise Failed(f"The person is busy in {before['name'] if before else 'another app'}, "
                         f"and this needs {app['name']} in front. Try again later.", "busy")
        time.sleep(0.1)
    _to_front(app)
    try:
        yield
        time.sleep(0.25)  # it takes the key when it gets to it, not at once
    finally:
        if before:
            _to_front(before)


def _to_front(app: dict) -> None:
    root = Ref(_ax_app(app["pid"]))
    _ax_timeout(root.pointer, 2.0)
    _ax_set(root.pointer, _cf("AXFrontmost"), _TRUE)
    for _ in range(40):
        if any(one["front"] and one["pid"] == app["pid"] for one in running_apps()):
            time.sleep(0.05)
            return
        time.sleep(0.025)


def menu(path: str, app: str | None = None) -> dict:
    """Choose from an app's menus by name, for example ``File > New``."""

    if not _ax_trusted():
        _check(-25211, "use a menu")
    found = _find_app(app)
    root = Ref(_ax_app(found["pid"]))
    _ax_timeout(root.pointer, 2.0)
    here = get(root, "AXMenuBar")
    parts = [part.strip() for part in path.replace("›", ">").split(">") if part.strip()]
    for depth, part in enumerate(parts):
        choices = _menu_items(here) if isinstance(here, Ref) else {}
        key_ = part.casefold().rstrip("….")
        here = next((ref for name, ref in choices.items() if name.casefold().rstrip("….") == key_),
                    None)
        if here is None:
            where = " > ".join(parts[:depth]) or "the menus"
            raise Failed(f"There is no “{part}” in {where}. There is: "
                         f"{', '.join(list(choices)[:40])}.", "gone")
    if get(here, "AXEnabled") is not False:
        _check(_ax_do(here.pointer, _cf("AXPress")), "choose it")
    else:
        with _in_front(found):  # many lines are switched off in an app that is not in front
            for _ in range(12):  # and the app takes a moment to switch them on
                if get(here, "AXEnabled") is not False:
                    break
                time.sleep(0.05)
            else:
                raise Failed(f"“{parts[-1]}” is switched off in the app right now.", "off")
            _check(_ax_do(here.pointer, _cf("AXPress")), "choose it")
    return {"pressed": " > ".join(parts), "app": found["name"]}


def _menu_items(ref: Ref) -> dict[str, Ref]:
    items: dict[str, Ref] = {}
    for child in get(ref, "AXChildren") or []:
        if not isinstance(child, Ref):
            continue
        if get(child, "AXRole") == "AXMenu":
            items |= _menu_items(child)
        elif title := get(child, "AXTitle"):
            items.setdefault(title, child)
    return items


def scroll(number: int, direction: str = "down") -> dict:
    element = _again(number)
    if direction == "here" and element.ref and "AXScrollToVisible" in _can(element.ref):
        _check(_ax_do(element.ref.pointer, _cf("AXScrollToVisible")), "scroll there")
        return {"scrolled": direction, "app": element.app["name"]}
    lines = {"down": -8, "up": 8}.get(direction)
    if lines is None or element.place is None:
        raise Failed("Scroll up or down.", "failed")
    event = Ref(_scroll_event(None, 1, 1, lines, 0, 0))
    _event_place(event.pointer, Point(*element.place))
    _event_to_app(element.app["pid"], event.pointer)
    return {"scrolled": direction, "app": element.app["name"]}


def picture(folder: str, app: str | None = None) -> dict:
    """A picture of an app's front window, for a model that can see."""

    if not _screen_allowed():
        raise Failed("Neo is not allowed to take pictures of the screen on this Mac yet.",
                     "permission")
    found = _find_app(app)
    window = next((row for row in _window_list()
                   if row["pid"] == found["pid"] and row["layer"] == 0), None)
    if window is None:
        raise Failed(f"{found['name']} has no window open.", "gone")
    path = Path(folder) / f"window-{time.time_ns()}.jpg"
    subprocess.run(
        ["/usr/sbin/screencapture", "-x", "-o", "-t", "jpg", "-l", str(window["number"]),
         str(path)],
        capture_output=True, timeout=15, check=False,
    )
    if not path.exists():
        raise Failed("The picture could not be taken.", "failed")
    return {"path": str(path), "app": found["name"]}


# -- what the person has selected --------------------------------------------------------


def selection(app: str | None = None) -> dict:
    """The text the person has selected in an app, and the address of the page it is on.

    Nothing is copied, pressed or brought to the front. A password field gives nothing.
    """

    if not _ax_trusted():
        _check(-25211, "look")
    found = _find_app(app)
    root = Ref(_ax_app(found["pid"]))
    _ax_timeout(root.pointer, 1.0)
    until = time.monotonic() + (1.0 if _wake(root, found) else 0)
    while True:
        text, address = _selected_in(get(root, "AXFocusedUIElement"))
        if text or time.monotonic() >= until:
            return {"text": text, "address": address}
        time.sleep(0.1)  # a browser only now begins to describe its page


def _selected_in(spot) -> tuple[str, str | None]:
    text = ""
    for _ in range(40):  # from the field or the link up to the page
        if not isinstance(spot, Ref) or get(spot, "AXSubrole") == "AXSecureTextField":
            return "", None
        page = get(spot, "AXRole") == "AXWebArea"
        if not text:
            said = get(spot, "AXSelectedText")
            text = said if isinstance(said, str) and said.strip() else _marked(spot)
        if page:
            address = get(spot, "AXURL")
            return text, address if isinstance(address, str) else None
        spot = get(spot, "AXParent")
    return text, None


def _marked(spot: Ref) -> str:
    """The selected words of a web page, which go from one part of it to another."""

    marks = c_void_p()
    if _ax_get(spot.pointer, _cf("AXSelectedTextMarkerRange"), byref(marks)) or not marks.value:
        return ""
    marked, words = Ref(marks.value), c_void_p()
    if _ax_ask_about(
        spot.pointer, _cf("AXStringForTextMarkerRange"), marked.pointer, byref(words)
    ) or not words.value:
        return ""
    said = _python(Ref(words.value).pointer)
    return said if isinstance(said, str) else ""


# -- the person -------------------------------------------------------------------------


def locked() -> bool:
    """Whether the lock screen covers everything, or another person is using the Mac."""

    pointer = _session()
    if not pointer:
        return True
    holder = Ref(pointer)
    here = _python(_dictionary_get(holder.pointer, _cf("kCGSSessionOnConsoleKey")))
    shut = _python(_dictionary_get(holder.pointer, _cf("CGSSessionScreenIsLocked")))
    return here is False or shut is True


def idle() -> dict:
    """Seconds since the person last touched the mouse or the keyboard, and what is in front.

    Counted from the devices themselves, so what Neo does is not taken for the person.
    """

    front = next((app for app in running_apps() if app["front"]), None)
    return {"seconds": _hands_at_rest(), "front": front}


def status() -> dict:
    return {
        "control": bool(_ax_trusted()), "pictures": bool(_screen_allowed()), "locked": locked(),
    }


def ask(what: str) -> dict:
    """Let macOS show its own question. The switch itself is the person's to flip."""

    if what == "pictures":
        _screen_ask()
    else:
        names = (c_void_p * 1)(_cf("AXTrustedCheckOptionPrompt"))
        values = (c_void_p * 1)(_TRUE)
        options = Ref(_make_dictionary(None, names, values, 1, _KEY_CALLBACKS, _VALUE_CALLBACKS))
        _ax_ask(options.pointer)
    return status()


#: ``locked`` can be asked while something else is being done.
LOOKS_BESIDE = True

OPERATIONS = {
    "apps": running_apps, "find": find, "open": open_thing, "look": look, "press": press,
    "type": type_text, "key": key, "menu": menu, "scroll": scroll, "picture": picture, "idle": idle,
    "status": status, "ask": ask, "frame": frame, "selection": selection,
}


def sign(stopped):
    from mac_sign import Sign

    return Sign(stopped, Failed)
