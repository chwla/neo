"""Neo's icon in the menu bar of a Mac, the shortcut, and the small window.

Drawn with the system's own parts through ctypes, so it needs nothing that Neo does not have.
The small window is Neo's page (``/?bar=1``) in a panel that floats over the other windows and
takes the keyboard without bringing Neo to the front: the app behind keeps what is selected.
"""

from __future__ import annotations

import ctypes
import json
import platform
import subprocess
import threading
import webbrowser
from ctypes import POINTER, byref, c_bool, c_double, c_int32, c_long, c_uint32, c_ulong, c_void_p
from pathlib import Path

from app.desk.keeper import Keeper

OBJC = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
OBJC.objc_getClass.restype = OBJC.sel_registerName.restype = c_void_p
OBJC.objc_getClass.argtypes = OBJC.sel_registerName.argtypes = [ctypes.c_char_p]
OBJC.objc_allocateClassPair.restype = c_void_p
OBJC.objc_allocateClassPair.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_size_t]
OBJC.objc_registerClassPair.argtypes = [c_void_p]
OBJC.class_addMethod.argtypes = [c_void_p, c_void_p, c_void_p, ctypes.c_char_p]
SYSTEM = ctypes.CDLL("/usr/lib/libSystem.dylib")
ctypes.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
CARBON = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")

WIDTH, HEIGHT = 640.0, 190.0
#: Keys on the keyboard and what goes with them, as the shortcut wants them.
_WITH = {"cmd": 0x100, "shift": 0x200, "alt": 0x800, "ctrl": 0x1000}
_SPACE = 49


class Point(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class Rect(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double), ("w", c_double), ("h", c_double)]


class _KeyName(ctypes.Structure):
    _fields_ = [("maker", c_uint32), ("number", c_uint32)]


def _class(name: str) -> int:
    return OBJC.objc_getClass(name.encode())


def _send(target, selector: str, *arguments, result=c_void_p, types=()):
    call = ctypes.CFUNCTYPE(result, c_void_p, c_void_p, *types)(("objc_msgSend", OBJC))
    return call(target, OBJC.sel_registerName(selector.encode()), *arguments)


def _set(target, selector: str, value, kind=c_void_p) -> None:
    _send(target, selector, value, result=None, types=(kind,))


def _rect(target, selector: str) -> Rect:
    if platform.machine() != "x86_64":
        return _send(target, selector, result=Rect)
    place = Rect()  # an Intel Mac hands over something this big in another way
    call = ctypes.CFUNCTYPE(None, POINTER(Rect), c_void_p, c_void_p)(("objc_msgSend_stret", OBJC))
    call(byref(place), target, OBJC.sel_registerName(selector.encode()))
    return place


def _string(text: str) -> int:
    return _send(_class("NSString"), "stringWithUTF8String:", text.encode(),
                 types=(ctypes.c_char_p,))


def _said(text) -> str:
    raw = _send(text, "UTF8String", result=ctypes.c_char_p) if text else None
    return raw.decode("utf-8", "replace") if raw else ""


def _new(name: str):
    return _send(_send(_class(name), "alloc"), "init")


def _address(text: str) -> int:
    return _send(_class("NSURL"), "URLWithString:", _string(text), types=(c_void_p,))


def _answer(block, value) -> None:
    """Call back what a system part gave along to be told the outcome."""

    call = ctypes.cast(block, POINTER(c_void_p))[2]
    ctypes.CFUNCTYPE(None, c_void_p, c_void_p)(call)(block, value)


def say(words: str) -> None:
    subprocess.run(
        ["/usr/bin/osascript", "-e", "on run given", "-e",
         'display dialog (item 1 of given) with title "Neo" buttons {"OK"} default button 1',
         "-e", "end run", words], check=False, capture_output=True,
    )


class Face:
    """Everything here runs on the main thread. ``look`` is how the others get there."""

    def __init__(self, keeper: Keeper, show: bool) -> None:
        self.keeper, self._show = keeper, show
        self._kept: list = []  # what the system calls back must not be cleaned away
        self._panel = self._page = None
        self._who, self._shown_for, self._ready = "", "", False
        self._height, self._key, self._keys = HEIGHT, c_void_p(), ""
        self._app = _send(_class("NSApplication"), "sharedApplication")
        _set(self._app, "setActivationPolicy:", 1, c_long)  # no place in the Dock
        self._me = _send(_send(self._make_class(), "alloc"), "init")
        _set(self._app, "setDelegate:", self._me)
        self._build_menu()
        self._build_icon()
        self._listen_for_keys()
        self._look = ctypes.CFUNCTYPE(None, c_void_p)(lambda _: self.look())
        self._queue = ctypes.addressof(c_void_p.in_dll(SYSTEM, "_dispatch_main_q"))
        SYSTEM.dispatch_async_f.argtypes = [c_void_p, c_void_p, c_void_p]
        keeper.wake = lambda: SYSTEM.dispatch_async_f(
            self._queue, None, ctypes.cast(self._look, c_void_p))

    # -- what the system calls ----------------------------------------------------------

    def _make_class(self) -> int:
        kind = OBJC.objc_allocateClassPair(_class("NSObject"), b"NeoDesk", 0)

        def on(selector: str, does, signature: bytes, result, *types) -> None:
            def run(_me, _selector, *given):
                try:
                    return does(*given)
                except Exception as exc:  # noqa: BLE001 - it must not reach the system
                    print(f"desk: {type(exc).__name__}: {exc}", flush=True)
                    return 0 if result else None

            made = ctypes.CFUNCTYPE(result, c_void_p, c_void_p, *types)(run)
            self._kept.append(made)
            OBJC.class_addMethod(
                kind, OBJC.sel_registerName(selector.encode()), ctypes.cast(made, c_void_p),
                signature)

        one, two = (c_void_p,), (c_void_p, c_void_p)
        on("ask:", lambda _: self.toggle(), b"v@:@", None, *one)
        on("open:", lambda _: self.open_page(), b"v@:@", None, *one)
        on("again:", lambda _: self.start_again(), b"v@:@", None, *one)
        on("quit:", lambda _: self.quit(), b"v@:@", None, *one)
        # Neo opened again from the applications: this program is told, no second one starts.
        on("applicationShouldHandleReopen:hasVisibleWindows:",
           lambda *_: self.open_page() or 0, b"c@:@c", c_bool, c_void_p, c_bool)
        on("windowShouldClose:", lambda _: self.hide() or 0, b"c@:@", c_bool, *one)
        on("userContentController:didReceiveScriptMessage:",
           lambda _, message: self._from_page(_said(_send(message, "body")))
           if self._is_neo(message) else None, b"v@:@@", None, *two)
        on("webView:createWebViewWithConfiguration:forNavigationAction:windowFeatures:",
           lambda _view, _how, action, _what: self._open_outside(_said(_send(_send(
               _send(action, "request"), "URL"), "absoluteString"))),
           b"@@:@@@@", c_void_p, *two, *two)
        on("webView:runOpenPanelWithParameters:initiatedByFrame:completionHandler:",
           lambda _view, how, _frame, done: self._choose_files(how, done), b"v@:@@@@?", None,
           *two, *two)
        on("webViewWebContentProcessDidTerminate:", lambda _: self._page_is_gone(), b"v@:@",
           None, *one)
        OBJC.objc_registerClassPair(kind)
        return kind

    # -- the icon -------------------------------------------------------------------------

    def _item(self, menu, title: str, does: str = "", key: str = "", target=None):
        item = _send(
            _send(_class("NSMenuItem"), "alloc"), "initWithTitle:action:keyEquivalent:",
            _string(title), OBJC.sel_registerName(does.encode()) if does else None, _string(key),
            types=(c_void_p,) * 3)
        if target:
            _set(item, "setTarget:", target)
        _set(menu, "addItem:", item)
        return item

    def _build_icon(self) -> None:
        bar = _send(_class("NSStatusBar"), "systemStatusBar")
        self._icon = _send(_send(bar, "statusItemWithLength:", -2.0, types=(c_double,)), "retain")
        button = _send(self._icon, "button")
        picture = _send(
            _send(_class("NSImage"), "alloc"), "initWithContentsOfFile:", _string(str(
                Path(__file__).resolve().parents[2] / "frontend" / "dist" / "menu-icon.png")),
            types=(c_void_p,))
        if picture:
            _send(picture, "setSize:", Point(18, 18), result=None, types=(Point,))
            _set(picture, "setTemplate:", True, c_bool)  # black or white, as the bar needs it
            _set(button, "setImage:", picture)
        else:
            _set(button, "setTitle:", _string("Neo"))
        _set(button, "setToolTip:", _string("Neo"))
        menu = _new("NSMenu")
        _set(menu, "setAutoenablesItems:", False, c_bool)
        self._state = self._item(menu, "Neo is starting…")
        _set(self._state, "setEnabled:", False, c_bool)
        self._ask = self._item(menu, "Ask Neo…", "ask:", target=self._me)
        self._open = self._item(menu, "Open Neo", "open:", target=self._me)
        self._again = self._item(menu, "Start Neo again", "again:", target=self._me)
        _set(menu, "addItem:", _send(_class("NSMenuItem"), "separatorItem"))
        self._item(menu, "Quit Neo", "quit:", target=self._me)
        _set(self._icon, "setMenu:", menu)
        self._tell_state()

    def _tell_state(self) -> None:
        state = self.keeper.state
        words = {"starting": "Neo is starting…", "quitting": "Neo is closing…",
                 "stopped": "Neo has stopped"}.get(state, "")
        _set(self._state, "setTitle:", _string(words))
        for item, hidden in ((self._state, not words), (self._ask, state != "running"),
                             (self._open, state != "running"), (self._again, state != "stopped")):
            _set(item, "setHidden:", hidden, c_bool)
        _set(_send(self._icon, "button"), "setAppearsDisabled:", state != "running", c_bool)

    def _build_menu(self) -> None:
        """Never seen, but it is what makes copy, paste and undo work in the small window."""

        bar, holder, menu = _new("NSMenu"), _new("NSMenuItem"), _new("NSMenu")
        for title, does, key in (("Undo", "undo:", "z"), ("Redo", "redo:", "Z"),
                                 ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                                 ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")):
            self._item(menu, title, does, key)
        self._item(menu, "Close", "performClose:", "w")
        _set(holder, "setSubmenu:", menu)
        _set(bar, "addItem:", holder)
        _set(self._app, "setMainMenu:", bar)

    # -- the shortcut ---------------------------------------------------------------------

    def _listen_for_keys(self) -> None:
        CARBON.GetApplicationEventTarget.restype = c_void_p
        CARBON.InstallEventHandler.argtypes = [
            c_void_p, c_void_p, c_ulong, c_void_p, c_void_p, c_void_p]
        CARBON.RegisterEventHotKey.argtypes = [
            c_uint32, c_uint32, _KeyName, c_void_p, c_uint32, POINTER(c_void_p)]
        CARBON.UnregisterEventHotKey.argtypes = [c_void_p]

        def pressed(_next, _event, _mine) -> int:
            self.toggle()
            return 0

        made = ctypes.CFUNCTYPE(c_int32, c_void_p, c_void_p, c_void_p)(pressed)
        kind = (c_uint32 * 2)(int.from_bytes(b"keyb", "big"), 5)
        self._kept += [made, kind]
        CARBON.InstallEventHandler(CARBON.GetApplicationEventTarget(),
                                   ctypes.cast(made, c_void_p), 1, kind, None, None)

    def listen_for(self, keys: str) -> bool:
        """Take these keys, or none. Whether the system gave them: another app may have them."""

        if keys == self._keys:
            return True
        if self._key.value:
            CARBON.UnregisterEventHotKey(self._key)
        self._key, self._keys = c_void_p(), ""
        if not keys:
            return True
        with_ = sum(_WITH[one] for one in keys.split("+")[:-1])
        name = _KeyName(int.from_bytes(b"NEO ", "big"), 1)
        if CARBON.RegisterEventHotKey(_SPACE, with_, name, CARBON.GetApplicationEventTarget(), 0,
                                      byref(self._key)):
            return False
        self._keys = keys
        return True

    # -- the small window -------------------------------------------------------------------

    def _build_panel(self) -> None:
        ctypes.CDLL("/System/Library/Frameworks/WebKit.framework/WebKit")
        frame = Rect(0, 0, WIDTH, HEIGHT)
        # A frame with a title, closable, resizable, over everything without coming to the front,
        # and its content reaching up under the title.
        style = 1 | 2 | 8 | 128 | 32768
        panel = _send(
            _send(_class("NSPanel"), "alloc"),
            "initWithContentRect:styleMask:backing:defer:", frame, style, 2, False,
            types=(Rect, c_ulong, c_ulong, c_bool))
        _set(panel, "setTitle:", _string("Neo"))
        _set(panel, "setTitleVisibility:", 1, c_long)
        _set(panel, "setTitlebarAppearsTransparent:", True, c_bool)
        _set(panel, "setLevel:", 3, c_long)
        _set(panel, "setCollectionBehavior:", 2 | 256, c_ulong)  # the desktop one is on
        _set(panel, "setHidesOnDeactivate:", False, c_bool)
        _set(panel, "setReleasedWhenClosed:", False, c_bool)
        _set(panel, "setBecomesKeyOnlyIfNeeded:", False, c_bool)
        _set(panel, "setDelegate:", self._me)
        _set(panel, "setBackgroundColor:", _send(
            _class("NSColor"), "colorWithSRGBRed:green:blue:alpha:", 0.05, 0.06, 0.09, 1.0,
            types=(c_double,) * 4))
        _send(panel, "setMinSize:", Point(420, 150), result=None, types=(Point,))
        # The page draws the strip on top. The system's own lies over it and would take its clicks.
        close = _send(panel, "standardWindowButton:", 0, types=(c_ulong,))
        _set(_send(_send(close, "superview"), "superview"), "setHidden:", True, c_bool)

        how = _new("WKWebViewConfiguration")
        # Nothing of it stays on the disk: it is let in anew each time Neo starts.
        _set(how, "setWebsiteDataStore:",
             _send(_class("WKWebsiteDataStore"), "nonPersistentDataStore"))
        _send(_send(how, "userContentController"), "addScriptMessageHandler:name:", self._me,
              _string("desk"), result=None, types=(c_void_p, c_void_p))
        page = _send(_send(_class("WKWebView"), "alloc"), "initWithFrame:configuration:", frame,
                     how, types=(Rect, c_void_p))
        _set(page, "setUIDelegate:", self._me)
        _set(page, "setNavigationDelegate:", self._me)
        _set(panel, "setContentView:", page)
        self._panel, self._page = panel, page

    def _place(self) -> None:
        """In the upper part of the screen the person is looking at, which has the pointer."""

        at = _send(_class("NSEvent"), "mouseLocation", result=Point)
        screens = _send(_class("NSScreen"), "screens")
        frames = [
            _rect(_send(screens, "objectAtIndex:", index, types=(c_ulong,)), "visibleFrame")
            for index in range(_send(screens, "count", result=c_ulong))
        ]
        if not frames:
            return
        screen = next((one for one in frames if one.x <= at.x <= one.x + one.w
                       and one.y <= at.y <= one.y + one.h), frames[0])
        height = min(self._height, screen.h * 0.8)
        top = screen.y + screen.h * 0.82
        self._move(Rect(screen.x + (screen.w - WIDTH) / 2, top - height, WIDTH, height))

    def _move(self, frame: Rect) -> None:
        _send(self._panel, "setFrame:display:", frame, True, result=None, types=(Rect, c_bool))

    def _is_up(self) -> bool:
        return bool(self._panel) and _send(self._panel, "isVisible", result=c_bool)

    def toggle(self) -> None:
        """The shortcut or the menu: show the small window, or put it away if it is in use."""

        if self._is_up() and _send(self._panel, "isKeyWindow", result=c_bool):
            self.hide()
        elif self.keeper.state == "running":
            self.keeper.tell(ask=True)
        elif self.keeper.state == "stopped":
            self.start_again()

    def hide(self) -> None:
        if self._panel:
            _set(self._panel, "orderOut:", None)

    def _show_window(self, path: str, who: str) -> None:
        if self._panel is None:
            self._build_panel()
        if not self._is_up():
            self._place()
        if who == self._who:
            self._run('window.dispatchEvent(new Event("neo-ask"))')
        else:
            self._who = who
            _send(self._page, "loadRequest:", _send(
                _class("NSURLRequest"), "requestWithURL:", _address(self.keeper.address + path),
                types=(c_void_p,)), types=(c_void_p,))
        _set(self._panel, "makeKeyAndOrderFront:", None)
        _set(self._panel, "makeFirstResponder:", self._page)

    def _run(self, script: str) -> None:
        _send(self._page, "evaluateJavaScript:completionHandler:", _string(script), None,
              result=None, types=(c_void_p, c_void_p))

    def _page_is_gone(self) -> None:
        self._who = ""  # loaded anew at the next call
        self.hide()

    def _is_neo(self, message) -> bool:
        """Said by Neo's own page, and not by one that is shown inside it or came in its place."""

        frame, body = _send(message, "frameInfo"), _send(message, "body")
        origin = _send(frame, "securityOrigin") if frame else None
        if not origin or not _send(frame, "isMainFrame", result=c_bool) or not _send(
                body, "isKindOfClass:", _class("NSString"), result=c_bool, types=(c_void_p,)):
            return False
        address = f"{_said(_send(origin, 'protocol'))}://{_said(_send(origin, 'host'))}"
        return f"{address}:{_send(origin, 'port', result=c_long)}" == self.keeper.address

    def _from_page(self, said: str) -> None:
        message = json.loads(said)
        if message.get("hide"):
            self.hide()
        if message.get("drag"):
            event = _send(self._app, "currentEvent")
            if event:
                _set(self._panel, "performWindowDragWithEvent:", event)
        if isinstance(message.get("open"), str):
            self._open_outside(message["open"])
        if isinstance(message.get("height"), (int, float)) and self._panel:
            self._height = min(max(150.0, float(message["height"])), 900.0)
            now = _rect(self._panel, "frame")
            screen = _rect(_send(self._panel, "screen") or _send(
                _class("NSScreen"), "mainScreen"), "visibleFrame")
            # The upper edge stays where it is, and the lower one on the screen.
            height = min(self._height, max(150.0, now.y + now.h - screen.y - 8))
            if abs(height - now.h) > 1:
                self._move(Rect(now.x, now.y + now.h - height, now.w, height))

    def _open_outside(self, address: str) -> None:
        if address.startswith("/") and not address.startswith("//"):
            address = self.keeper.address + address
        if address.startswith(("https://", "http://", "mailto:")):
            webbrowser.open(address)

    def _choose_files(self, how, done) -> None:
        panel = _send(_class("NSOpenPanel"), "openPanel")
        _set(panel, "setAllowsMultipleSelection:",
             _send(how, "allowsMultipleSelection", result=c_bool), c_bool)
        _set(panel, "setLevel:", 8, c_long)
        _set(self._app, "activateIgnoringOtherApps:", True, c_bool)
        chosen = _send(panel, "runModal", result=c_long) == 1
        _answer(done, _send(panel, "URLs") if chosen else None)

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
                self._show_window(message["window"], message.get("who", ""))
            elif "browser" in message:
                self.hide()
                webbrowser.open(self.keeper.address + message["browser"])
            elif "shortcut" in message:
                self.keeper.tell(shortcut=self.listen_for(message["shortcut"]))
            elif message.get("quit"):
                self.quit()
            elif "stopped" in message or message.get("restarted"):
                self._who = ""
                self.hide()
                if message.get("stopped"):
                    threading.Thread(target=say, args=(message["stopped"],)).start()
            elif message.get("ended"):
                _set(self._app, "stop:", None)
                self._nudge()
                return
        self._tell_state()

    def _nudge(self) -> None:
        """The loop only sees that it was stopped when something happens."""

        event = _send(
            _class("NSEvent"),
            "otherEventWithType:location:modifierFlags:timestamp:windowNumber:context:"
            "subtype:data1:data2:", 15, Point(0, 0), 0, 0.0, 0, None, 0, 0, 0,
            types=(c_ulong, Point, c_ulong, c_double, c_long, c_void_p, ctypes.c_short, c_long,
                   c_long))
        _send(self._app, "postEvent:atStart:", event, True, result=None, types=(c_void_p, c_bool))


def run(keeper: Keeper, show: bool = True) -> int:
    pool = _new("NSAutoreleasePool")
    face = Face(keeper, show)
    keeper.start()
    _send(face._app, "run", result=None)
    _send(pool, "drain", result=None)
    return 0
