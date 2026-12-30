"""The sign on a Windows screen while Neo is using it: what it is doing, and a Stop button.

A small window that floats above everything and never takes the keyboard. It is drawn by the
same process that does the clicking, so it cannot be missing while something is clicked.
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Callable
from ctypes import POINTER, byref, c_int, c_long, c_size_t, c_ssize_t, c_uint, c_void_p, c_wchar_p

import windows_com
import windows_screen

_WIDTH, _HEIGHT, _STOP = 360, 46, 1
_BACK, _WORDS = 0x2A2320, 0xF4F1EE
_ESCAPE = 0x1B
_PROCEDURE = windows_com.FUNCTION(c_ssize_t, c_void_p, c_uint, c_size_t, c_ssize_t)


class _Kind(ctypes.Structure):
    _fields_ = [
        ("style", c_uint), ("procedure", _PROCEDURE), ("more", c_int), ("extra", c_int),
        ("program", c_void_p), ("icon", c_void_p), ("cursor", c_void_p), ("back", c_void_p),
        ("menu", c_wchar_p), ("name", c_wchar_p),
    ]


class _Message(ctypes.Structure):
    _fields_ = [
        ("window", c_void_p), ("what", c_uint), ("first", c_size_t), ("second", c_ssize_t),
        ("time", c_uint), ("x", c_long), ("y", c_long), ("private", c_uint),
    ]


class Sign:
    """Runs on the main thread, because a window belongs to the thread that made it. ``say`` may
    come from another."""

    def __init__(self, stopped: Callable[[], None], failed: type[Exception]) -> None:
        self._stopped, self._failed, self._text, self._shown = stopped, failed, "", None
        #: What can be read on the screen right now.
        self._up: str | None = None
        self._seen, self._wake = threading.Event(), threading.Event()
        self._escape_at, self._escape_was = 0.0, False
        self._user = windows_screen.user()
        self._paint = ctypes.WinDLL("gdi32")
        self._shape()
        self._build()

    def _shape(self) -> None:
        user, paint = self._user, self._paint
        user.DefWindowProcW.restype = c_ssize_t
        user.DefWindowProcW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
        user.CreateWindowExW.restype = c_void_p
        user.CreateWindowExW.argtypes = [
            c_uint, c_wchar_p, c_wchar_p, c_uint, c_int, c_int, c_int, c_int,
            c_void_p, c_void_p, c_void_p, c_void_p]
        user.SendMessageW.argtypes = [c_void_p, c_uint, c_size_t, c_ssize_t]
        user.SetWindowTextW.argtypes = [c_void_p, c_wchar_p]
        user.SetWindowPos.argtypes = [c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_uint]
        user.PeekMessageW.argtypes = [POINTER(_Message), c_void_p, c_uint, c_uint, c_uint]
        user.TranslateMessage.argtypes = user.DispatchMessageW.argtypes = [POINTER(_Message)]
        user.RegisterClassW.argtypes = [POINTER(_Kind)]
        user.GetAsyncKeyState.restype = ctypes.c_short
        user.LoadCursorW.restype = c_void_p
        user.LoadCursorW.argtypes = [c_void_p, c_void_p]
        user.SetWindowRgn.argtypes = [c_void_p, c_void_p, c_int]
        for name in ("CreateSolidBrush", "CreateFontW", "CreateRoundRectRgn"):
            getattr(paint, name).restype = c_void_p
        paint.SetTextColor.argtypes = paint.SetBkColor.argtypes = [c_void_p, c_uint]

    def _build(self) -> None:
        self._keep = _PROCEDURE(self._answer)
        self._brush = self._paint.CreateSolidBrush(_BACK)
        kind = _Kind(procedure=self._keep, back=self._brush, name="NeoSign",
                     cursor=self._user.LoadCursorW(None, 32512))
        self._user.RegisterClassW(byref(kind))
        size = self._size = windows_screen.scale()

        def at(number: float) -> int:
            return round(number * size)

        # Above everything, never in front, in no list of windows. A popup without a frame.
        self._window = self._user.CreateWindowExW(
            0x08000000 | 0x8 | 0x80, "NeoSign", "Neo is using this computer", 0x80000000,
            0, 0, at(_WIDTH), at(_HEIGHT), None, None, None, None)
        self._user.SetWindowRgn(self._window, self._paint.CreateRoundRectRgn(
            0, 0, at(_WIDTH) + 1, at(_HEIGHT) + 1, at(20), at(20)), 1)
        self._label = self._user.CreateWindowExW(
            0, "STATIC", "", 0x50000000 | 0x4000 | 0x200 | 0x80,
            at(16), at(4), at(_WIDTH - 110), at(_HEIGHT - 8), self._window, None, None, None)
        self._button = self._user.CreateWindowExW(
            0, "BUTTON", "Stop", 0x50000000, at(_WIDTH - 84), at(8), at(72), at(_HEIGHT - 16),
            self._window, _STOP, None, None)
        if not self._window or not self._button:
            raise self._failed("Neo could not make the sign with its Stop button.")
        self._font = self._paint.CreateFontW(
            -at(14), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 5, 0, c_wchar_p("Segoe UI"))
        for part in (self._label, self._button):
            self._user.SendMessageW(part, 0x30, self._font, 1)

    def _answer(self, window, what, first, second):
        if what == 0x111 and first & 0xFFFF == _STOP:  # the button
            self._stop()
            return 0
        if what == 0x21:  # a click here takes the keyboard from nobody
            return 3
        if what == 0x138:  # the words, on the colour of the sign
            self._paint.SetTextColor(first, _WORDS)
            self._paint.SetBkColor(first, _BACK)
            return self._brush
        if what == 0x10:  # closing it is a stop too
            self._stop()
            return 0
        return self._user.DefWindowProcW(window, what, first, second)

    def _stop(self) -> None:
        self._text = ""  # not ``say``, which waits for this very thread
        self._stopped()

    def say(self, text: str) -> None:
        """From another thread. Back once it can be seen, because no step goes without it."""

        self._text = text
        self._wake.set()
        until = time.monotonic() + 3
        while text and self._up != text:
            if not self._seen.wait(max(0.0, until - time.monotonic())):
                raise self._failed(
                    "Neo cannot show the sign that it is at work, and it uses no app without "
                    "that. Tell the user."
                )
            self._seen.clear()

    def _refresh(self) -> None:
        text = self._text  # another thread may change it
        if text == self._shown and (not text or self._is_up(text)):
            return
        self._shown, self._up = text, None
        if not text:
            self._user.ShowWindow(self._window, 0)
            return
        self._user.SetWindowTextW(self._label, text)
        across = self._user.GetSystemMetrics(0)
        # In the middle at the top, shown without becoming the window in front.
        self._user.SetWindowPos(
            self._window, -1, (across - round(_WIDTH * self._size)) // 2, round(14 * self._size),
            0, 0, 0x1 | 0x10 | 0x40)
        self._is_up(text)

    def _is_up(self, text: str) -> bool:
        if not self._user.IsWindowVisible(self._window):
            return False
        if self._up != text:
            self._up = text
            self._seen.set()
        return True

    def _watch_escape(self) -> None:
        """Esc twice within a second stops Neo, whichever app has the keyboard."""

        down = windows_screen.own_escape_rest() > 0.2 and bool(  # and not when Neo presses it
            self._user.GetAsyncKeyState(_ESCAPE) & 0x8000)
        if down and not self._escape_was:
            now = time.monotonic()
            if now - self._escape_at < 1.0:
                self._stop()
            self._escape_at = now
        self._escape_was = down

    def run(self) -> None:
        """Until the process ends. Looks at the keyboard only while the sign is up."""

        message = _Message()
        while True:
            while self._user.PeekMessageW(byref(message), None, 0, 0, 1):
                self._user.TranslateMessage(byref(message))
                self._user.DispatchMessageW(byref(message))
            self._refresh()
            if self._shown:
                self._watch_escape()
            self._wake.wait(0.03 if self._shown else 0.1)
            self._wake.clear()
