"""The sign on a Mac's screen while Neo is using it: what it is doing, and a Stop button.

A small window that floats above everything and never takes the keyboard. It is drawn by the
same process that does the clicking, so it cannot be missing while something is clicked.
"""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Callable
from ctypes import c_bool, c_double, c_long, c_ulong, c_void_p

from mac import AK, CG, OBJC, _declare, _send

_key_down = _declare(CG, "CGEventSourceKeyState", c_bool, ctypes.c_int32, ctypes.c_uint16)
_ESCAPE = 53
_WIDTH, _HEIGHT = 330.0, 44.0
_NOTE = 260.0


class Rect(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double), ("w", c_double), ("h", c_double)]


def _class(name: str) -> int:
    return OBJC.objc_getClass(name.encode())


def _string(text: str) -> int:
    return _send(_class("NSString"), "stringWithUTF8String:", text.encode(),
                 types=(ctypes.c_char_p,))


def _set(target, selector: str, value, kind=c_void_p) -> None:
    _send(target, selector, value, result=None, types=(kind,))


def _new(name: str, frame: Rect) -> int:
    return _send(_send(_class(name), "alloc"), "initWithFrame:", frame, types=(Rect,))


class Sign:
    """Runs on the main thread, as macOS demands of windows. ``say`` may come from another."""

    def __init__(self, stopped: Callable[[], None], failed: type[Exception]) -> None:
        self._stopped, self._failed, self._text, self._shown = stopped, failed, "", None
        #: What can be read on the screen right now.
        self._up: str | None = None
        self._seen, self._wake = threading.Event(), threading.Event()
        self._escape_at, self._escape_was = 0.0, False
        #: The place that is ringed for the person, and what stands beside it.
        self._ring: tuple[list[float], str] | None = None
        self._ring_shown: tuple[list[float], str] | None = None
        self._pressed, self._held, self._was_down = False, False, True
        self._app = _send(_class("NSApplication"), "sharedApplication")
        _set(self._app, "setActivationPolicy:", 1, c_long)  # no icon in the Dock
        self._build()

    def _build(self) -> None:
        make = CTYPES_ACTION(lambda _self, _command, _sender: self._stop())
        self._keep = make
        kind = OBJC.objc_allocateClassPair(_class("NSObject"), b"NeoStopButtonTarget", 0)
        OBJC.class_addMethod(kind, OBJC.sel_registerName(b"stop:"), make, b"v@:@")
        OBJC.objc_registerClassPair(kind)
        self._target = _send(_send(kind, "alloc"), "init")

        frame = Rect(0, 0, _WIDTH, _HEIGHT)
        panel = _send(
            _send(_class("NSPanel"), "alloc"),
            "initWithContentRect:styleMask:backing:defer:", frame, 128, 2, False,
            types=(Rect, c_ulong, c_ulong, c_bool),
        )
        _set(panel, "setLevel:", 25, c_long)
        _set(panel, "setCollectionBehavior:", 1 | 16 | 256, c_ulong)  # every desktop
        _set(panel, "setHidesOnDeactivate:", False, c_bool)
        _set(panel, "setReleasedWhenClosed:", False, c_bool)
        _set(panel, "setOpaque:", False, c_bool)
        _set(panel, "setMovableByWindowBackground:", True, c_bool)
        _set(panel, "setBackgroundColor:", _send(_class("NSColor"), "clearColor"))
        _set(panel, "setTitle:", _string("Neo is using this computer"))

        back = _new("NSVisualEffectView", frame)
        _set(back, "setMaterial:", 13, c_long)
        _set(back, "setState:", 1, c_long)
        _set(back, "setWantsLayer:", True, c_bool)
        layer = _send(back, "layer")
        _set(layer, "setCornerRadius:", 12.0, c_double)
        _set(layer, "setMasksToBounds:", True, c_bool)

        self._label = _new("NSTextField", Rect(16, 13, _WIDTH - 104, 18))
        for selector in ("setBezeled:", "setDrawsBackground:", "setEditable:", "setSelectable:"):
            _set(self._label, selector, False, c_bool)
        _set(self._label, "setLineBreakMode:", 4, c_ulong)
        _set(self._label, "setFont:", _send(
            _class("NSFont"), "systemFontOfSize:", 13.0, types=(c_double,)
        ))
        button = _new("NSButton", Rect(_WIDTH - 82, 8, 70, 28))
        _set(button, "setBezelStyle:", 1, c_ulong)
        _set(button, "setTitle:", _string("Stop"))
        _set(button, "setToolTip:", _string("Or press Esc twice"))
        _set(button, "setTarget:", self._target)
        _set(button, "setAction:", OBJC.sel_registerName(b"stop:"))
        for view in (self._label, button):
            _set(back, "addSubview:", view)
        _set(panel, "setContentView:", back)
        self._panel, self._back = panel, back
        self._build_ring()

    def _over_everything(self) -> int:
        """A window without a frame that clicks go through."""

        panel = _send(
            _send(_class("NSPanel"), "alloc"),
            "initWithContentRect:styleMask:backing:defer:", Rect(0, 0, 10, 10), 128, 2, False,
            types=(Rect, c_ulong, c_ulong, c_bool),
        )
        _set(panel, "setLevel:", 24, c_long)  # under the sign, so that Stop stays free
        _set(panel, "setCollectionBehavior:", 1 | 16 | 256, c_ulong)
        for selector, value in (
            ("setHidesOnDeactivate:", False), ("setReleasedWhenClosed:", False),
            ("setOpaque:", False), ("setIgnoresMouseEvents:", True),
        ):
            _set(panel, selector, value, c_bool)
        _set(panel, "setBackgroundColor:", _send(_class("NSColor"), "clearColor"))
        return panel

    def _build_ring(self) -> None:
        self._round, self._beside = self._over_everything(), self._over_everything()
        _set(self._round, "setHasShadow:", False, c_bool)
        ring = _new("NSView", Rect(0, 0, 10, 10))
        _set(ring, "setWantsLayer:", True, c_bool)
        layer = _send(ring, "layer")
        colour = _send(_class("NSColor"), "colorWithSRGBRed:green:blue:alpha:", 0.93, 0.27, 0.41,
                       1.0, types=(c_double,) * 4)
        _set(layer, "setBorderColor:", _send(colour, "CGColor"))
        _set(layer, "setBorderWidth:", 3.0, c_double)
        _set(layer, "setCornerRadius:", 9.0, c_double)
        _set(self._round, "setContentView:", ring)

        back = _new("NSVisualEffectView", Rect(0, 0, 10, 10))
        _set(back, "setMaterial:", 13, c_long)
        _set(back, "setState:", 1, c_long)
        _set(back, "setWantsLayer:", True, c_bool)
        _set(_send(back, "layer"), "setCornerRadius:", 10.0, c_double)
        _set(_send(back, "layer"), "setMasksToBounds:", True, c_bool)
        self._note = _new("NSTextField", Rect(12, 9, _NOTE, 20))
        for selector in ("setBezeled:", "setDrawsBackground:", "setEditable:", "setSelectable:"):
            _set(self._note, selector, False, c_bool)
        _set(self._note, "setUsesSingleLineMode:", False, c_bool)
        _set(self._note, "setLineBreakMode:", 0, c_ulong)
        _set(self._note, "setPreferredMaxLayoutWidth:", _NOTE, c_double)
        _set(self._note, "setFont:", _send(
            _class("NSFont"), "systemFontOfSize:", 14.0, types=(c_double,)
        ))
        _set(back, "addSubview:", self._note)
        _set(self._beside, "setContentView:", back)

    def mark(self, frame: list[float] | None, note: str, fresh: bool = False) -> bool:
        """From another thread: ring a place, or nothing. Whether the person has pressed there
        since ``fresh``. The ring shows a place, and presses nothing."""

        pressed = self._pressed
        if fresh:
            # A button that is down already was pressed before there was a ring.
            self._pressed, self._held, self._was_down = False, False, True
            pressed = False
        self._ring = (frame, note) if frame else None
        self._wake.set()
        return pressed

    def _draw_ring(self) -> None:
        wanted = self._ring if self._shown else None
        if wanted == self._ring_shown:
            return
        self._ring_shown = wanted
        if wanted is None:
            for panel in (self._round, self._beside):
                _set(panel, "orderOut:", None)
            return
        (x, y, wide, high), note = wanted
        across, down = AK_main_screen_size()
        gap = 5
        # The Mac counts windows from the bottom of the screen, and controls from the top.
        _send(self._round, "setFrame:display:",
              Rect(x - gap, down - y - high - gap, wide + 2 * gap, high + 2 * gap), True,
              result=None, types=(Rect, c_bool))
        _set(self._round, "orderFrontRegardless", None)
        if not note:
            _set(self._beside, "orderOut:", None)
            return
        _set(self._note, "setStringValue:", _string(note))
        size = _send(self._note, "intrinsicContentSize", result=Point2)
        width, height = min(size.x, _NOTE) + 24, size.y + 18
        below = y + high + 12
        top = below if below + height < down - 8 else max(8.0, y - 12 - height)
        left = min(max(8.0, x + wide / 2 - width / 2), across - width - 8) if (
            0 <= x < across
        ) else x
        _send(self._beside, "setFrame:display:", Rect(left, down - top - height, width, height),
              True, result=None, types=(Rect, c_bool))
        _send(self._note, "setFrame:", Rect(12, 9, width - 24, size.y), result=None,
              types=(Rect,))
        _set(self._beside, "orderFrontRegardless", None)

    def _watch_press(self) -> None:
        """Whether the person presses what is ringed. Counted once they let go."""

        down = bool(_button_down(1, 0))
        if down and not self._was_down:
            event = _event_now(None)
            at = _event_at(event)
            _release(event)
            x, y, wide, high = self._ring_shown[0]
            self._held = x - 5 <= at.x <= x + wide + 5 and y - 5 <= at.y <= y + high + 5
        elif self._was_down and not down and self._held:
            self._held, self._pressed = False, True
        self._was_down = down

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
            _set(self._panel, "orderOut:", None)
            return
        _set(self._label, "setStringValue:", _string(text))
        size = AK_main_screen_size()
        _send(self._panel, "setFrameOrigin:", Point2(size[0] / 2 - _WIDTH / 2,
                                                     size[1] - _HEIGHT - 44),
              result=None, types=(Point2,))
        _set(self._panel, "orderFrontRegardless", None)
        self._is_up(text)

    def _is_up(self, text: str) -> bool:
        if not _send(self._panel, "isVisible", result=c_bool):
            return False
        if self._up != text:
            self._up = text
            self._seen.set()
        return True

    def _watch_escape(self) -> None:
        """Esc twice within a second stops Neo, whichever app has the keyboard."""

        down = bool(_key_down(1, _ESCAPE))
        if down and not self._escape_was:
            now = time.monotonic()
            if now - self._escape_at < 1.0:
                self._stop()
            self._escape_at = now
        self._escape_was = down

    def run(self) -> None:
        """Until the process ends. Asks for the time only while the sign is up."""

        until = _send(_class("NSDate"), "distantPast")
        mode = ctypes.c_void_p.in_dll(AK, "NSDefaultRunLoopMode")
        _send(self._app, "finishLaunching", result=None)
        while True:
            pool = _send(_send(_class("NSAutoreleasePool"), "alloc"), "init")
            while event := _send(
                self._app, "nextEventMatchingMask:untilDate:inMode:dequeue:",
                0xFFFFFFFFFFFFFFFF, until, mode, True,
                types=(c_ulong, c_void_p, c_void_p, c_bool),
            ):
                _set(self._app, "sendEvent:", event)
            self._refresh()
            self._draw_ring()
            if self._shown:
                self._watch_escape()
            if self._ring_shown:
                self._watch_press()
            _send(pool, "drain", result=None)
            self._wake.wait(0.03 if self._shown else 0.1)
            self._wake.clear()


class Point2(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


def AK_main_screen_size() -> tuple[float, float]:
    display = _declare(CG, "CGMainDisplayID", ctypes.c_uint32)()
    bounds = _declare(CG, "CGDisplayBounds", Rect, ctypes.c_uint32)(display)
    return bounds.w, bounds.h


_button_down = _declare(CG, "CGEventSourceButtonState", c_bool, ctypes.c_int32, ctypes.c_uint32)
_event_now = _declare(CG, "CGEventCreate", c_void_p, c_void_p)
_event_at = _declare(CG, "CGEventGetLocation", Point2, c_void_p)
_release = _declare(CG, "CFRelease", None, c_void_p)

CTYPES_ACTION = ctypes.CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)
OBJC.objc_allocateClassPair.restype = c_void_p
OBJC.objc_allocateClassPair.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_size_t]
OBJC.class_addMethod.argtypes = [c_void_p, c_void_p, CTYPES_ACTION, ctypes.c_char_p]
OBJC.objc_registerClassPair.argtypes = [c_void_p]
