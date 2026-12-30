"""The windows, the keyboard and the mouse of a Windows computer, and whether anybody is there."""

from __future__ import annotations

import ctypes
import time
from collections.abc import Callable
from ctypes import POINTER, byref, c_int, c_long, c_size_t, c_ulong, c_ushort, c_void_p, c_wchar_p

import windows_com


class Point(ctypes.Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class _LastInput(ctypes.Structure):
    _fields_ = [("size", c_ulong), ("at", c_ulong)]


class _Mouse(ctypes.Structure):
    _fields_ = [("x", c_long), ("y", c_long), ("data", c_ulong), ("flags", c_ulong),
                ("time", c_ulong), ("extra", c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("code", c_ushort), ("scan", c_ushort), ("flags", c_ulong), ("time", c_ulong),
                ("extra", c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("key", _Key)]


class Input(ctypes.Structure):
    _fields_ = [("kind", c_ulong), ("what", _Either)]


_user: list = []


def user():
    """Windows's window library, with the shapes of what is asked of it."""

    if _user:
        return _user[0]
    library = ctypes.WinDLL("user32", use_last_error=True)
    for name, result, arguments in (
        ("GetForegroundWindow", c_void_p, []),
        ("SetForegroundWindow", c_int, [c_void_p]),
        ("GetWindow", c_void_p, [c_void_p, c_int]),
        ("GetAncestor", c_void_p, [c_void_p, c_int]),
        ("IsWindowVisible", c_int, [c_void_p]),
        ("IsWindowEnabled", c_int, [c_void_p]),
        ("IsIconic", c_int, [c_void_p]),
        ("ShowWindow", c_int, [c_void_p, c_int]),
        ("GetWindowTextW", c_int, [c_void_p, c_wchar_p, c_int]),
        ("GetClassNameW", c_int, [c_void_p, c_wchar_p, c_int]),
        ("GetWindowLongW", c_long, [c_void_p, c_int]),
        ("GetWindowThreadProcessId", c_ulong, [c_void_p, POINTER(c_ulong)]),
        ("WindowFromPoint", c_void_p, [Point]),
        ("SetCursorPos", c_int, [c_int, c_int]),
        ("GetCursorPos", c_int, [POINTER(Point)]),
        ("SendInput", c_ulong, [c_ulong, POINTER(Input), c_int]),
        ("VkKeyScanW", ctypes.c_short, [ctypes.c_wchar]),
        ("MapVirtualKeyW", c_ulong, [c_ulong, c_ulong]),
        ("GetLastInputInfo", c_int, [POINTER(_LastInput)]),
        ("OpenInputDesktop", c_void_p, [c_ulong, c_int, c_ulong]),
        ("CloseDesktop", c_int, [c_void_p]),
        ("GetUserObjectInformationW", c_int, [
            c_void_p, c_int, c_void_p, c_ulong, POINTER(c_ulong)]),
    ):
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    try:  # so that places are true on every screen
        library.SetProcessDpiAwarenessContext(c_void_p(-4))
    except AttributeError:
        library.SetProcessDPIAware()
    _user.append(library)
    return library


def scale() -> float:
    try:
        return max(user().GetDpiForSystem() / 96, 1.0)
    except AttributeError:
        return 1.0


# -- windows ----------------------------------------------------------------------------

_OWNER, _ROOT, _STYLE, _MORE_STYLE = 4, 2, -16, -20
_TOOL, _SHOWN_ANYWAY, _LINES = 0x80, 0x40000, 0x4


def title_of(handle: int) -> str:
    room = ctypes.create_unicode_buffer(512)
    user().GetWindowTextW(handle, room, 512)
    return room.value


def _class_of(handle: int) -> str:
    room = ctypes.create_unicode_buffer(256)
    user().GetClassNameW(handle, room, 256)
    return room.value.casefold()


def _pid_of(handle: int) -> int:
    pid = c_ulong()
    user().GetWindowThreadProcessId(handle, byref(pid))
    return pid.value


def _hidden_by_windows(handle: int) -> bool:
    """Apps from the Store that sleep, and windows on another desktop, count as visible."""

    answer = c_int()
    ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(c_void_p(handle), 14, byref(answer), 4)
    return bool(answer.value)


def _every() -> list[int]:
    """The windows of the desktop that can be seen, the one in front first."""

    found: list[int] = []

    def take(handle, _more) -> int:
        found.append(handle)
        return 1

    each = windows_com.FUNCTION(c_int, c_void_p, c_void_p)(take)
    user().EnumWindows(each, None)
    return [handle for handle in found if handle and user().IsWindowVisible(handle)]


def windows() -> list[dict]:
    found = []
    for handle in _every():
        style = user().GetWindowLongW(handle, _MORE_STYLE)
        if style & _TOOL and not style & _SHOWN_ANYWAY or _hidden_by_windows(handle):
            continue
        found.append({
            "handle": handle, "pid": _pid_of(handle), "title": title_of(handle),
            "class": _class_of(handle), "owner": user().GetWindow(handle, _OWNER) or 0,
            "small": bool(user().IsIconic(handle)),
        })
    return found


def menus(pid: int, before: set[int]) -> list[int]:
    """Windows that came up for a menu. They have no title, and some are tool windows."""

    return [handle for handle in _every() if handle not in before and _pid_of(handle) == pid
            and (_class_of(handle) == "#32768" or not title_of(handle))]


def takes_input(handle: int) -> bool:
    return bool(user().IsWindowEnabled(handle))


def takes_lines(handle: int) -> bool:
    """Whether a classic text field holds more than one line."""

    return bool(handle) and _class_of(handle) == "edit" and bool(
        user().GetWindowLongW(handle, _STYLE) & _LINES)


def in_front() -> int:
    handle = user().GetForegroundWindow() or 0
    return (user().GetAncestor(handle, _ROOT) or handle) if handle else 0


def window_at(x: float, y: float) -> int:
    handle = user().WindowFromPoint(Point(int(x), int(y))) or 0
    return (user().GetAncestor(handle, _ROOT) or handle) if handle else 0


def to_front(handle: int) -> None:
    if user().IsIconic(handle):
        user().ShowWindow(handle, 9)
    # Windows lets only the program that had the last input do this. A mouse movement of
    # nothing at all is input too, and neither moves nor presses anything.
    _send([_mouse(0)])
    user().SetForegroundWindow(handle)


# -- the keyboard and the mouse ---------------------------------------------------------

_HELD = {"ctrl": 0x11, "control": 0x11, "cmd": 0x11, "command": 0x11, "shift": 0x10, "alt": 0x12,
         "option": 0x12}
_KEYS = {
    "return": 0x0D, "enter": 0x0D, "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E,
    "forwarddelete": 0x2E, "escape": 0x1B, "esc": 0x1B, "left": 0x25, "up": 0x26, "right": 0x27,
    "down": 0x28, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    **{f"f{number}": 0x6F + number for number in range(1, 13)},
    **{letter: ord(letter.upper()) for letter in "abcdefghijklmnopqrstuvwxyz0123456789"},
}
#: Keys the keyboard has twice. Without this mark they are the ones on the number pad.
_TWICE = {0x2E, 0x25, 0x26, 0x27, 0x28, 0x21, 0x22, 0x23, 0x24}
_UP, _TWICE_MARK, _LETTER = 2, 1, 4
_ESCAPE = 0x1B
_own_last, _person_last, _own_escape = -1000.0, None, -1000.0


def own_rest() -> float:
    """Seconds since Neo last pressed a key or clicked itself."""

    return time.monotonic() - _own_last


def own_escape_rest() -> float:
    """Seconds since Neo last pressed Escape itself."""

    return time.monotonic() - _own_escape


def _mouse(flags: int) -> Input:
    made = Input(kind=0)
    made.what.mouse.flags = flags
    return made


def _stroke(code: int, up: bool) -> Input:
    made = Input(kind=1)
    made.what.key.code = code
    made.what.key.scan = user().MapVirtualKeyW(code, 0) & 0xFFFF
    made.what.key.flags = (_UP if up else 0) | (_TWICE_MARK if code in _TWICE else 0)
    return made


def _send(events: list[Input]) -> bool:
    """Whether all of it went in."""

    global _own_last
    persons_rest()
    row = (Input * len(events))(*events)
    sent = user().SendInput(len(events), row, ctypes.sizeof(Input))
    _own_last = time.monotonic()
    return sent == len(events)


_NOT_IN = "Windows did not take the keys. Look again before going on."


def strike(keys: str, failed: type[Exception]) -> None:
    """Press a key, or several together. ``failed`` is what the driver raises."""

    global _own_escape
    parts = [part.strip().lower() for part in keys.replace(" ", "").split("+") if part.strip()]
    held, key = [_HELD[part] for part in parts if part in _HELD], None
    for part in parts:
        if part in _HELD:
            continue
        code = _KEYS.get(part)
        if code is None and len(part) == 1 and (found := user().VkKeyScanW(part)) != -1:
            code, more = found & 0xFF, found >> 8 & 0xFF
            if more & ~7:  # a keyboard with a key of its own for this
                code = None
            # What has to be held for it on this keyboard: "?" is Shift and another key.
            held += [one for bit, one in ((1, 0x10), (2, 0x11), (4, 0x12))
                     if more & bit and one not in held]
        if code is None or key is not None:
            raise failed(f"Neo does not know the key “{part}”.")
        key = code
    if key is None:
        raise failed("Name one key, such as escape or ctrl+n.")
    if key == _ESCAPE:
        _own_escape = time.monotonic()
    # All in one go: nothing the person types can land in between, and no key stays down.
    let_go = [_stroke(code, True) for code in (key, *reversed(held))]
    if not _send([*(_stroke(code, False) for code in (*held, key)), *let_go]):
        _send(let_go)  # only some went in, and one may still be down
        raise failed(_NOT_IN)


def write(line: str, failed: type[Exception], still_there: Callable[[], None]) -> None:
    """Letters as such, whatever the keyboard has. Some apps lose them when too many come.
    ``still_there`` is asked before each part and raises if they would land elsewhere."""

    data = line.encode("utf-16-le")
    units = [int.from_bytes(data[at:at + 2], "little") for at in range(0, len(data), 2)]
    for start in range(0, len(units), 40):
        events = []
        for unit in units[start:start + 40]:
            for up in (False, True):
                made = Input(kind=1)
                made.what.key.scan = unit
                made.what.key.flags = _LETTER | (_UP if up else 0)
                events.append(made)
        still_there()
        if not _send(events):
            raise failed(_NOT_IN)
        time.sleep(0.004)


def click(x: float, y: float, failed: type[Exception]) -> None:
    for _ in range(2):  # between screens of different scale the first move can miss
        user().SetCursorPos(int(x), int(y))
        at = Point()
        user().GetCursorPos(byref(at))
        if abs(at.x - int(x)) <= 2 and abs(at.y - int(y)) <= 2:
            break
    else:
        raise failed("The mouse could not be moved there, so nothing was pressed.")
    if not _send([_mouse(2), _mouse(4)]):
        raise failed(_NOT_IN)


# -- the person -------------------------------------------------------------------------


def persons_rest() -> float:
    """Seconds since the person last touched anything. Neo's own keys are counted as input too."""

    global _person_last
    last = _LastInput(size=ctypes.sizeof(_LastInput))
    user().GetLastInputInfo(byref(last))
    now = time.monotonic()
    seconds = (ctypes.WinDLL("kernel32").GetTickCount() - last.at & 0xFFFFFFFF) / 1000
    if _person_last is None or now - seconds > _own_last + 0.3:
        _person_last = now - seconds
    return now - _person_last


def locked() -> bool:
    """Whether the lock screen covers everything, Windows asks for the person's consent, or
    somebody else is using the computer."""

    desktop = user().OpenInputDesktop(0, 0, 1)
    if not desktop:
        return True
    try:
        room, length = ctypes.create_unicode_buffer(256), c_ulong()
        user().GetUserObjectInformationW(desktop, 2, room, 512, byref(length))
        if room.value.casefold() != "default":
            return True
    finally:
        user().CloseDesktop(desktop)
    return _session_is_locked()


def _session_is_locked() -> bool:
    sessions = ctypes.WinDLL("wtsapi32")
    sessions.WTSFreeMemory.argtypes = [c_void_p]
    found, length = c_void_p(), c_ulong()
    done = sessions.WTSQuerySessionInformationW(
        None, c_ulong(0xFFFFFFFF), 25, byref(found), byref(length))
    if not done or not found.value:
        return True
    try:
        state, flags = (c_long * 2).from_address(found.value + 12)
        return state != 0 or flags == 0
    finally:
        sessions.WTSFreeMemory(found)
