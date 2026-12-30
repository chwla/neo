"""What only the X server of a Linux desktop can say or do. Desktops on Wayland have none of it."""

from __future__ import annotations

import ctypes
import os
from ctypes import (
    POINTER,
    byref,
    c_char_p,
    c_int,
    c_long,
    c_ubyte,
    c_uint,
    c_ulong,
    c_void_p,
)


class _Message(ctypes.Structure):
    _fields_ = [
        ("type", c_int), ("serial", c_ulong), ("sent", c_int), ("display", c_void_p),
        ("window", c_ulong), ("kind", c_ulong), ("format", c_int), ("data", c_long * 5),
        ("rest", c_long * 24),
    ]


class _Attributes(ctypes.Structure):
    _fields_ = [
        ("place", c_int * 6), ("visual", c_void_p), ("root", c_ulong), ("kinds", c_int * 4),
        ("planes", c_ulong), ("pixel", c_ulong), ("save", c_int), ("colours", c_ulong),
        ("installed", c_int), ("shown", c_int), ("rest", c_long * 8),
    ]


class _Counter(ctypes.Structure):
    _fields_ = [("name", c_char_p), ("counter", c_ulong), ("high", c_int), ("low", c_uint)]


class _Value(ctypes.Structure):
    _fields_ = [("high", c_int), ("low", c_uint)]


_ERROR = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)
_ignore = _ERROR(lambda display, event: 0)  # a window that has just closed is no reason to end


class X11:
    def __init__(self) -> None:
        self._x = x = ctypes.CDLL("libX11.so.6")
        for name, result, arguments in (
            ("XOpenDisplay", c_void_p, [c_char_p]),
            ("XDefaultRootWindow", c_ulong, [c_void_p]),
            ("XInternAtom", c_ulong, [c_void_p, c_char_p, c_int]),
            ("XGetWindowProperty", c_int, [
                c_void_p, c_ulong, c_ulong, c_long, c_long, c_int, c_ulong, POINTER(c_ulong),
                POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p)]),
            ("XQueryTree", c_int, [
                c_void_p, c_ulong, POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p),
                POINTER(c_uint)]),
            ("XGetWindowAttributes", c_int, [c_void_p, c_ulong, c_void_p]),
            ("XSendEvent", c_int, [c_void_p, c_ulong, c_int, c_long, c_void_p]),
            ("XSetInputFocus", c_int, [c_void_p, c_ulong, c_int, c_ulong]),
            ("XRaiseWindow", c_int, [c_void_p, c_ulong]),
            ("XKeysymToKeycode", c_ubyte, [c_void_p, c_ulong]),
            ("XFree", c_int, [c_void_p]), ("XSync", c_int, [c_void_p, c_int]),
        ):
            function = getattr(x, name)
            function.restype, function.argtypes = result, arguments
        x.XSetErrorHandler(_ignore)
        self._display = x.XOpenDisplay(None)
        if not self._display:
            raise OSError("no X server")
        self._root = x.XDefaultRootWindow(self._display)
        self._idle = self._idle_counter()

    def place(self, key: int) -> int:
        """Where a key is on this keyboard, or 0."""

        return int(self._x.XKeysymToKeycode(self._display, key))

    def _atom(self, name: str) -> int:
        return self._x.XInternAtom(self._display, name.encode(), 0)

    def _numbers(self, window: int, name: str) -> list[int]:
        kind, form, count, left, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        self._x.XGetWindowProperty(
            self._display, window, self._atom(name), 0, 4096, 0, 0, byref(kind), byref(form),
            byref(count), byref(left), byref(data),
        )
        if not data.value:
            return []
        found = list(ctypes.cast(data, POINTER(c_ulong))[: count.value]) if form.value == 32 else []
        self._x.XFree(data)
        return found

    def _windows(self, pid: int) -> list[int]:
        """An app's windows, the one on top last."""

        listed = self._numbers(self._root, "_NET_CLIENT_LIST_STACKING") or self._numbers(
            self._root, "_NET_CLIENT_LIST")
        if not listed:  # nothing manages the windows here
            root, parent, children, count = c_ulong(), c_ulong(), c_void_p(), c_uint()
            self._x.XQueryTree(self._display, self._root, byref(root), byref(parent),
                               byref(children), byref(count))
            if children.value:
                listed = list(ctypes.cast(children, POINTER(c_ulong))[: count.value])
                self._x.XFree(children)
            listed = [one for one in listed if self._shown(one)]
        return [one for one in listed if self._numbers(one, "_NET_WM_PID") == [pid]]

    def _shown(self, window: int) -> bool:
        facts = _Attributes()
        found = self._x.XGetWindowAttributes(self._display, window, byref(facts))
        return bool(found) and facts.shown == 2

    def to_front(self, pid: int) -> None:
        windows = self._windows(pid)
        if not windows:
            return
        if self._numbers(self._root, "_NET_SUPPORTED"):
            message = _Message(type=33, window=windows[-1], kind=self._atom("_NET_ACTIVE_WINDOW"),
                               format=32)
            message.data[0] = 2  # asked for by the person, not by the app itself
            self._x.XSendEvent(self._display, self._root, 0, (1 << 19) | (1 << 20), byref(message))
        else:
            self._x.XRaiseWindow(self._display, windows[-1])
            self._x.XSetInputFocus(self._display, windows[-1], 2, 0)
        self._x.XSync(self._display, 0)

    def _idle_counter(self):
        """The server's own count of the time since the last key or mouse movement."""

        try:
            more = ctypes.CDLL("libXext.so.6")
        except OSError:
            return None
        more.XSyncListSystemCounters.restype = POINTER(_Counter)
        more.XSyncListSystemCounters.argtypes = [c_void_p, POINTER(c_int)]
        more.XSyncQueryCounter.argtypes = [c_void_p, c_ulong, POINTER(_Value)]
        event, error, count = c_int(), c_int(), c_int()
        more.XSyncQueryExtension.argtypes = [c_void_p, POINTER(c_int), POINTER(c_int)]
        if not more.XSyncQueryExtension(self._display, byref(event), byref(error)):
            return None
        more.XSyncInitialize.argtypes = [c_void_p, POINTER(c_int), POINTER(c_int)]
        more.XSyncInitialize(self._display, byref(event), byref(error))
        counters = more.XSyncListSystemCounters(self._display, byref(count))
        found = next((counters[index].counter for index in range(count.value)
                      if counters[index].name == b"IDLETIME"), None)
        return (more, found) if found else None

    def idle(self) -> float | None:
        if self._idle is None:
            return None
        more, counter = self._idle
        value = _Value()
        if not more.XSyncQueryCounter(self._display, counter, byref(value)):
            return None
        return ((value.high << 32) + value.low) / 1000


def connect() -> X11 | None:
    """Nothing on Wayland: an X server is often there too, but it only knows its own windows."""

    if os.environ.get("WAYLAND_DISPLAY") or not os.environ.get("DISPLAY"):
        return None
    try:
        return X11()
    except (OSError, AttributeError):
        return None


