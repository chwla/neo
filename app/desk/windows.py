"""Neo's icon beside the clock of a Windows computer, the shortcut, and the small window.

The small window is Neo's page (``/?bar=1``) in a window of Edge, which every Windows 10 and 11
has, without the browser around it. Pressed again, the shortcut closes it; pressed from another
app, it opens anew with what is selected there.
"""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import threading
import time
import webbrowser
from ctypes import POINTER, byref, c_int, c_long, c_ssize_t, c_uint32, c_void_p, c_wchar_p, sizeof
from pathlib import Path

from app.desk.keeper import Keeper

WIDTH, HEIGHT = 640, 400
#: What the page calls itself in the small window (App.jsx).
TITLE = "Ask Neo"
_WITH = {"alt": 1, "ctrl": 2, "shift": 4}
_SPACE, _ONCE = 0x20, 0x4000
_BROWSERS = ("msedge.exe", "chrome.exe", "brave.exe")

_DESTROY, _END_SESSION, _TIMER, _HOTKEY = 0x0002, 0x0016, 0x0113, 0x0312
_CLOSE, _LEFT_UP, _RIGHT_UP = 0x0010, 0x0202, 0x0205
_FROM_ICON, _LOOK = 0x8001, 0x8002  # messages of our own
_ASK, _OPEN, _AGAIN, _QUIT = 1, 2, 3, 4
#: The window of Edge is looked for this often, and this long.
_EVERY_MS, _FOR_SECONDS = 80, 12.0


class _Point(ctypes.Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class _Rect(ctypes.Structure):
    _fields_ = [("left", c_long), ("top", c_long), ("right", c_long), ("bottom", c_long)]


class _Screen(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("whole", _Rect), ("work", _Rect), ("flags", c_uint32)]


class _Message(ctypes.Structure):
    _fields_ = [("window", c_void_p), ("kind", c_uint32), ("one", c_void_p), ("two", c_void_p),
                ("time", c_uint32), ("at", _Point), ("private", c_uint32)]


class _Class(ctypes.Structure):
    _fields_ = [("style", c_uint32), ("does", c_void_p), ("extra", c_int), ("more", c_int),
                ("program", c_void_p), ("icon", c_void_p), ("cursor", c_void_p),
                ("ground", c_void_p), ("menu", c_wchar_p), ("name", c_wchar_p)]


class _Icon(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("window", c_void_p), ("number", c_uint32),
                ("flags", c_uint32), ("message", c_uint32), ("picture", c_void_p),
                ("tip", ctypes.c_wchar * 128), ("state", c_uint32), ("mask", c_uint32),
                ("words", ctypes.c_wchar * 256), ("version", c_uint32),
                ("title", ctypes.c_wchar * 64), ("kind", c_uint32), ("guid", ctypes.c_byte * 16),
                ("large", c_void_p)]


def _library():
    """Windows's window library, with the shapes of what is asked of it."""

    user = ctypes.WinDLL("user32", use_last_error=True)
    for name, result, arguments in (
        ("RegisterClassW", ctypes.c_uint16, [POINTER(_Class)]),
        ("CreateWindowExW", c_void_p, [
            c_uint32, c_wchar_p, c_wchar_p, c_uint32, c_int, c_int, c_int, c_int, c_void_p,
            c_void_p, c_void_p, c_void_p]),
        ("DefWindowProcW", c_ssize_t, [c_void_p, c_uint32, c_void_p, c_void_p]),
        ("DestroyWindow", c_int, [c_void_p]),
        ("PostQuitMessage", None, [c_int]),
        ("GetMessageW", c_int, [POINTER(_Message), c_void_p, c_uint32, c_uint32]),
        ("TranslateMessage", c_int, [POINTER(_Message)]),
        ("DispatchMessageW", c_ssize_t, [POINTER(_Message)]),
        ("PostMessageW", c_int, [c_void_p, c_uint32, c_void_p, c_void_p]),
        ("RegisterWindowMessageW", c_uint32, [c_wchar_p]),
        ("RegisterHotKey", c_int, [c_void_p, c_int, c_uint32, c_uint32]),
        ("UnregisterHotKey", c_int, [c_void_p, c_int]),
        ("LoadImageW", c_void_p, [c_void_p, c_wchar_p, c_uint32, c_int, c_int, c_uint32]),
        ("CreatePopupMenu", c_void_p, []),
        ("AppendMenuW", c_int, [c_void_p, c_uint32, c_void_p, c_wchar_p]),
        ("TrackPopupMenu", c_int, [c_void_p, c_uint32, c_int, c_int, c_int, c_void_p, c_void_p]),
        ("DestroyMenu", c_int, [c_void_p]),
        ("GetCursorPos", c_int, [POINTER(_Point)]),
        ("GetForegroundWindow", c_void_p, []),
        ("SetForegroundWindow", c_int, [c_void_p]),
        ("IsWindow", c_int, [c_void_p]),
        ("IsWindowVisible", c_int, [c_void_p]),
        ("GetWindowTextW", c_int, [c_void_p, c_wchar_p, c_int]),
        ("GetClassNameW", c_int, [c_void_p, c_wchar_p, c_int]),
        ("SetWindowPos", c_int, [c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_uint32]),
        ("MonitorFromPoint", c_void_p, [_Point, c_uint32]),
        ("GetMonitorInfoW", c_int, [c_void_p, POINTER(_Screen)]),
        ("SetTimer", c_void_p, [c_void_p, c_void_p, c_uint32, c_void_p]),
        ("KillTimer", c_int, [c_void_p, c_void_p]),
        ("MessageBoxW", c_int, [c_void_p, c_wchar_p, c_wchar_p, c_uint32]),
        ("GetDpiForWindow", c_uint32, [c_void_p]),
    ):
        function = getattr(user, name)
        function.restype, function.argtypes = result, arguments
    return user


def say(words: str) -> None:
    ctypes.WinDLL("user32").MessageBoxW(None, words, "Neo", 0x40 | 0x10000)


def browser() -> str | None:
    """A browser that can show a page as a window without the browser around it."""

    import winreg

    for name in _BROWSERS:
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            place = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"
            try:
                found = winreg.QueryValue(root, place).strip('"')
            except OSError:
                continue
            if Path(found).is_file():
                return found
        if found := shutil.which(name):
            return found
    return None


def keys_of(shortcut: str) -> int:
    """The keys held down with the space bar, as Windows counts them."""

    return sum(_WITH[one] for one in shortcut.split("+")[:-1])


def place(work: tuple[int, int, int, int], scale: float) -> tuple[int, int, int, int]:
    """Left, top, width and height of the small window on this screen: its upper middle."""

    left, top, right, bottom = work
    width = min(round(WIDTH * scale), right - left)
    height = min(round(HEIGHT * scale), bottom - top)
    down = min(round((bottom - top) * 0.16), bottom - top - height)
    return left + (right - left - width) // 2, top + down, width, height


class Face:
    """Everything here runs on the thread of ``run``. ``look`` is how the others get there."""

    def __init__(self, keeper: Keeper, show: bool) -> None:
        self.keeper, self._show = keeper, show
        self._user = _library()
        self._user.SetProcessDpiAwarenessContext(c_void_p(-4))
        self._shell = ctypes.WinDLL("shell32")
        self._shell.Shell_NotifyIconW.argtypes = [c_uint32, POINTER(_Icon)]
        self._keys, self._small = "", None
        self._before: set[int] = set()
        self._until = 0.0
        # The taskbar says this when it was started anew, and then has no icon of ours.
        self._bar_is_new = self._user.RegisterWindowMessageW("TaskbarCreated")
        # Windows calls this for as long as the program runs, so it must not be cleaned away.
        self._does = ctypes.WINFUNCTYPE(c_ssize_t, c_void_p, c_uint32, c_void_p, c_void_p)(
            self._message)
        kind = _Class(does=ctypes.cast(self._does, c_void_p).value, name="NeoDesk")
        self._user.RegisterClassW(byref(kind))
        self.window = self._user.CreateWindowExW(
            0, "NeoDesk", "Neo", 0, 0, 0, 0, 0, None, None, None, None)
        self._icon = _Icon(size=sizeof(_Icon), window=self.window, number=1,
                           flags=1 | 2 | 4, message=_FROM_ICON, tip="Neo is starting\u2026")
        size = self._user.GetSystemMetrics(49)  # of a small icon on this screen
        self._icon.picture = self._user.LoadImageW(
            None, str(Path(__file__).resolve().parents[2] / "frontend" / "dist" / "neo.ico"),
            1, size, size, 0x10)
        self._put_icon(0)
        keeper.wake = lambda: self._user.PostMessageW(self.window, _LOOK, None, None)

    # -- what Windows calls -----------------------------------------------------------------

    def _message(self, window, kind, one, two):
        try:
            if kind == _HOTKEY:
                self.toggle()
            elif kind == _LOOK:
                self.look()
            elif kind == _FROM_ICON:
                happened = (two or 0) & 0xFFFF
                if happened == _LEFT_UP:
                    self.open_page()
                elif happened == _RIGHT_UP:
                    self._menu()
            elif kind == _TIMER:
                self._find_small()
            elif kind == self._bar_is_new:
                self._put_icon(0)
            elif kind == _END_SESSION and one:
                self.keeper.quit()
            elif kind == _DESTROY:
                self._user.PostQuitMessage(0)
            else:
                return self._user.DefWindowProcW(window, kind, one, two)
        except Exception as exc:  # noqa: BLE001 - it must not reach Windows
            with open(self.keeper.log, "a", encoding="utf-8") as log:
                log.write(f"desk: {type(exc).__name__}: {exc}\n")
        return 0

    # -- the icon ---------------------------------------------------------------------------

    def _put_icon(self, does: int) -> None:
        """0 adds it, 1 changes it, 2 takes it away."""

        self._shell.Shell_NotifyIconW(does, byref(self._icon))

    def _tell_state(self) -> None:
        self._icon.tip = {"starting": "Neo is starting\u2026", "quitting": "Neo is closing\u2026",
                          "stopped": "Neo has stopped"}.get(self.keeper.state, "Neo")
        self._put_icon(1)

    def _menu(self) -> None:
        user, state = self._user, self.keeper.state
        lines = {"running": [(_ASK, "Ask Neo\u2026"), (_OPEN, "Open Neo")],
                 "stopped": [(_AGAIN, "Start Neo again")]}.get(state, [(0, self._icon.tip)])
        menu, at = user.CreatePopupMenu(), _Point()
        for number, words in lines:
            user.AppendMenuW(menu, 0 if number else 1, number or None, words)
        user.AppendMenuW(menu, 0x800, None, None)
        user.AppendMenuW(menu, 0, _QUIT, "Quit Neo")
        user.GetCursorPos(byref(at))
        # Without this the menu stays open when the person clicks somewhere else.
        user.SetForegroundWindow(self.window)
        chosen = user.TrackPopupMenu(menu, 0x100 | 0x80 | 2, at.x, at.y, 0, self.window, None)
        user.PostMessageW(self.window, 0, None, None)
        user.DestroyMenu(menu)
        does = {_ASK: self.ask, _OPEN: self.open_page, _AGAIN: self.start_again, _QUIT: self.quit}
        if chosen in does:
            does[chosen]()

    # -- the shortcut -----------------------------------------------------------------------

    def listen_for(self, keys: str) -> bool:
        """Take these keys, or none. Whether Windows gave them: another app may have them."""

        if keys == self._keys:
            return True
        if self._keys:
            self._user.UnregisterHotKey(self.window, 1)
        self._keys = ""
        if keys and not self._user.RegisterHotKey(
                self.window, 1, keys_of(keys) | _ONCE, _SPACE):
            return False
        self._keys = keys
        return True

    # -- the small window -------------------------------------------------------------------

    def _windows(self) -> set[int]:
        """The windows that show the small page."""

        found: set[int] = set()
        name = ctypes.create_unicode_buffer(256)

        def one(window, _):
            if self._user.IsWindowVisible(window):
                self._user.GetClassNameW(window, name, 256)
                if name.value.startswith("Chrome_WidgetWin"):
                    self._user.GetWindowTextW(window, name, 256)
                    if name.value.startswith(TITLE):
                        found.add(window)
            return 1

        self._user.EnumWindows(
            ctypes.WINFUNCTYPE(c_int, c_void_p, c_void_p)(one), None)
        return found

    def _is_up(self) -> bool:
        return bool(self._small and self._user.IsWindow(self._small)
                    and self._user.IsWindowVisible(self._small))

    def hide(self) -> None:
        if self._is_up():
            self._user.PostMessageW(self._small, _CLOSE, None, None)
        self._small = None

    def toggle(self) -> None:
        """The shortcut: show the small window, or put it away if it is in use."""

        if self._is_up() and self._user.GetForegroundWindow() == self._small:
            self.hide()
        else:
            self.ask()

    def ask(self) -> None:
        if self.keeper.state == "running":
            self.keeper.tell(ask=True)
        elif self.keeper.state == "stopped":
            self.start_again()

    def _show_window(self, path: str) -> None:
        self.hide()
        program, address = browser(), self.keeper.address + path
        if program is None:
            webbrowser.open(address)
            return
        self._before = self._windows()
        subprocess.Popen([
            program, f"--app={address}", f"--window-size={WIDTH},{HEIGHT}", "--no-first-run",
            "--no-default-browser-check",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._until = time.monotonic() + _FOR_SECONDS
        self._user.SetTimer(self.window, 1, _EVERY_MS, None)

    def _find_small(self) -> None:
        """Edge opens the window when it is ready. Then it goes to its place, over the others."""

        new = self._windows() - self._before
        if new or time.monotonic() > self._until:
            self._user.KillTimer(self.window, 1)
        if not new:
            return
        self._small = new.pop()
        at, screen = _Point(), _Screen(size=sizeof(_Screen))
        self._user.GetCursorPos(byref(at))
        self._user.GetMonitorInfoW(self._user.MonitorFromPoint(at, 2), byref(screen))
        work = screen.work
        left, top, width, height = place(
            (work.left, work.top, work.right, work.bottom),
            (self._user.GetDpiForWindow(self._small) or 96) / 96)
        self._user.SetWindowPos(self._small, c_void_p(-1), left, top, width, height, 0)
        self._user.SetForegroundWindow(self._small)

    # -- Neo itself -------------------------------------------------------------------------

    def open_page(self) -> None:
        if self.keeper.state == "running":
            webbrowser.open(self.keeper.address)
        elif self.keeper.state == "stopped":
            self.start_again()

    def start_again(self) -> None:
        self._show = True
        self.keeper.start()
        self._tell_state()

    def quit(self) -> None:
        if self.keeper.state == "quitting":
            return
        self.hide()
        self.keeper.state = "quitting"
        self._tell_state()

        def end() -> None:
            self.keeper.quit()
            self.keeper.heard.put({"ended": True})
            self.keeper.wake()

        threading.Thread(target=end, name="neo-desk-quit").start()

    def look(self) -> None:
        """What the server said."""

        while not self.keeper.heard.empty():
            message = self.keeper.heard.get()
            if message.get("ready") and self._show:
                self._show = False
                webbrowser.open(self.keeper.address)
            elif "window" in message:
                self._show_window(message["window"])
            elif "browser" in message:
                self.hide()
                webbrowser.open(self.keeper.address + message["browser"])
            elif "shortcut" in message:
                self.keeper.tell(shortcut=self.listen_for(message["shortcut"]))
            elif message.get("quit"):
                self.quit()
            elif message.get("stopped"):
                self.hide()
                threading.Thread(target=say, args=(message["stopped"],), daemon=True).start()
            elif message.get("ended"):
                self._put_icon(2)
                self._user.DestroyWindow(self.window)
                return
        self._tell_state()

    def listen(self) -> None:
        message = _Message()
        while self._user.GetMessageW(byref(message), None, 0, 0) > 0:
            self._user.TranslateMessage(byref(message))
            self._user.DispatchMessageW(byref(message))


def run(keeper: Keeper, show: bool = True) -> int:
    face = Face(keeper, show)
    keeper.start()
    face.listen()
    return 0
