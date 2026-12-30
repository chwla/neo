"""The apps of a Windows computer: what is installed, and which app a window belongs to."""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import POINTER, byref, c_int, c_uint, c_ulong, c_void_p, c_wchar_p

import windows_com
from windows_com import Com, ComError, Guid, Variant

_SHELL_ITEM = "43826d1e-e718-42ee-bc55-a1e261c37bfe"
_SHELL_ITEM_2 = "7e9fb0d3-919f-4307-ab2e-9b1860310c93"
_LIST = "70629033-e363-4a28-a567-0db78006e6d7"
_AS_LIST = "94f60519-2850-4924-aa5a-d15e84868039"
_STORE = "886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"
_SHOWN_NAME, _OWN_NAME = 0, 0x80018001
#: The list changes when something is installed, and costs a quarter of a second.
_FRESH_SECONDS = 300


class _Start(ctypes.Structure):
    _fields_ = [
        ("size", c_ulong), ("how", c_ulong), ("window", c_void_p), ("verb", c_wchar_p),
        ("target", c_wchar_p), ("given", c_wchar_p), ("folder", c_wchar_p), ("show", c_int),
        ("program", c_void_p), ("list", c_void_p), ("kind", c_wchar_p), ("key", c_void_p),
        ("shortcut", c_ulong), ("icon", c_void_p), ("process", c_void_p),
    ]


class Key(ctypes.Structure):
    _fields_ = [("group", Guid), ("number", c_ulong)]


_APP_ID = ("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3", 5)
_PROGRAM = ("b9b4b3fc-2b51-4a42-b5d8-324146afcf25", 2)

_known: tuple[float, list[dict]] = (-1e9, [])


def _key(which: tuple[str, int]) -> Key:
    made = Key()
    made.group, made.number = Guid(which[0]), which[1]
    return made


def _taken(pointer: int | None) -> str:
    if not pointer:
        return ""
    try:
        return ctypes.wstring_at(pointer)
    finally:
        free = ctypes.WinDLL("ole32").CoTaskMemFree
        free.argtypes = [c_void_p]
        free(pointer)


def _text_of(item: Com, place: int, *arguments, types: tuple) -> str:
    found = c_void_p()
    try:
        item.call(place, *arguments, byref(found), types=(*types, POINTER(c_void_p)))
    except ComError:
        return ""
    return _taken(found.value)


def in_the_shell(function):
    """Windows's desktop objects want a thread of their own kind."""

    said: list = []

    def work() -> None:
        windows_com.begin(apartment=True)
        try:
            said.append(function())
        except Exception as exc:
            # Without what the function held: its objects have to go before this thread does.
            said.append(exc.with_traceback(None))
        finally:
            windows_com.end()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(10)
    if not said:
        raise TimeoutError
    if isinstance(said[0], Exception):
        raise said[0]
    return said[0]


def _read_list() -> list[dict]:
    """The folder behind the Start menu. It has every app under the name the person sees."""

    shell = ctypes.WinDLL("shell32")
    found = c_void_p()
    said = shell.SHCreateItemFromParsingName(
        c_wchar_p("shell:AppsFolder"), None, byref(Guid(_SHELL_ITEM)), byref(found))
    if said < 0:
        raise ComError(said)
    entries = Com(found.value).object(
        3, None, byref(Guid(_AS_LIST)), byref(Guid(_LIST)),
        types=(c_void_p, POINTER(Guid), POINTER(Guid)))
    apps, program = [], _key(_PROGRAM)
    while len(apps) < 2000:
        one, count = c_void_p(), c_ulong()
        entries.call(3, 1, byref(one), byref(count),
                     types=(c_ulong, POINTER(c_void_p), POINTER(c_ulong)))
        if not count.value or not one.value:
            return apps
        item = Com(one.value).object(
            0, byref(Guid(_SHELL_ITEM_2)), types=(POINTER(Guid),))
        name = _text_of(item, 5, _SHOWN_NAME, types=(c_uint,))
        own = _text_of(item, 5, _OWN_NAME, types=(c_uint,))
        path = _text_of(item, 17, byref(program), types=(POINTER(Key),))
        if name and own:
            apps.append({"name": name, "own": own, "path": path,
                         "id": id_of(path) if path else own.casefold()})
    return apps


def id_of(path: str) -> str:
    return path.replace("/", "\\").rsplit("\\", 1)[-1].casefold()


def installed() -> list[dict]:
    """Programs with a name, not the papers and web links that installers put beside them."""

    global _known
    if time.monotonic() - _known[0] > _FRESH_SECONDS:
        try:
            apps = in_the_shell(_read_list)
        except (ComError, OSError, TimeoutError):
            apps = _known[1]
        _known = (time.monotonic(), [
            app for app in apps
            if not app["path"] or app["path"].casefold().endswith((".exe", ".msc", ".cpl"))
            if not app["own"].casefold().startswith(("http:", "https:"))
        ])
    return _known[1]


def start(own_name: str) -> None:
    """Open an app of that list, as the Start menu does."""

    show(f"shell:AppsFolder\\{own_name}")


def show(target: str) -> None:
    """Open a file, a folder or a page, as a double click does."""

    # Without a window of its own when it fails, and done when this returns.
    wanted = _Start(size=ctypes.sizeof(_Start), how=0x100 | 0x400, target=target, show=1,
                    folder=os.path.expanduser("~"))
    run = ctypes.WinDLL("shell32").ShellExecuteExW
    if not in_the_shell(lambda: run(byref(wanted))):
        raise OSError(target)


# -- which app a window belongs to -------------------------------------------------------


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = c_void_p, [c_ulong, c_int, c_ulong]
    kernel.CloseHandle.argtypes = [c_void_p]
    return kernel


def program_of(pid: int) -> tuple[str, str]:
    """The path of a running program, and the name Windows has for it as an app, if any."""

    kernel = _kernel()
    process = kernel.OpenProcess(0x1000, 0, pid)
    if not process:
        return "", ""
    try:
        room, length = ctypes.create_unicode_buffer(1024), c_ulong(1024)
        done = kernel.QueryFullProcessImageNameW(c_void_p(process), 0, room, byref(length))
        path = room.value if done else ""
        length = c_ulong(1024)
        packed = kernel.GetApplicationUserModelId(c_void_p(process), byref(length), room)
        return path, room.value if packed == 0 else ""
    finally:
        kernel.CloseHandle(process)


def runs_as_administrator(pid: int) -> bool:
    """Whether Windows keeps every ordinary program, and so Neo, away from its windows."""

    kernel, rights = _kernel(), ctypes.WinDLL("advapi32", use_last_error=True)
    rights.OpenProcessToken.argtypes = [c_void_p, c_ulong, POINTER(c_void_p)]
    rights.GetTokenInformation.argtypes = [
        c_void_p, c_int, c_void_p, c_ulong, POINTER(c_ulong)]
    kernel.GetCurrentProcess.restype = c_void_p

    def raised(process: int) -> bool:
        token = c_void_p()
        if not rights.OpenProcessToken(process, 8, byref(token)):
            return ctypes.get_last_error() == 5
        try:
            answer, length = c_ulong(), c_ulong()
            rights.GetTokenInformation(token, 20, byref(answer), 4, byref(length))
            return bool(answer.value)
        finally:
            kernel.CloseHandle(token)

    process = kernel.OpenProcess(0x1000, 0, pid)
    if not process:
        return ctypes.get_last_error() == 5
    try:
        return raised(process) and not raised(kernel.GetCurrentProcess())
    finally:
        kernel.CloseHandle(process)


def id_of_window(handle: int) -> str:
    """The app a window says it belongs to. An app from the Store shows itself in a frame that
    is another program's."""

    def ask() -> str:
        found = c_void_p()
        said = ctypes.WinDLL("shell32").SHGetPropertyStoreForWindow(
            c_void_p(handle), byref(Guid(_STORE)), byref(found))
        if said < 0:
            return ""
        value = Variant()
        try:
            Com(found.value).call(
                5, byref(_key(_APP_ID)), byref(value), types=(POINTER(Key), POINTER(Variant)))
        except ComError:
            return ""
        return windows_com.taken(value) or ""

    try:
        return in_the_shell(ask)
    except (ComError, OSError, TimeoutError):
        return ""


def described(path: str) -> str:
    """What a program calls itself, for one the Start menu does not have."""

    library = ctypes.WinDLL("version")
    size = library.GetFileVersionInfoSizeW(c_wchar_p(path), None)
    if not size:
        return ""
    room = ctypes.create_string_buffer(size)
    if not library.GetFileVersionInfoW(c_wchar_p(path), 0, size, room):
        return ""
    found, length = c_void_p(), c_uint()

    def ask(what: str) -> bool:
        return bool(library.VerQueryValueW(
            room, c_wchar_p(what), byref(found), byref(length))) and bool(length.value)

    if not ask("\\VarFileInfo\\Translation"):
        return ""
    language, page = (ctypes.c_ushort * 2).from_address(found.value)
    if not ask(f"\\StringFileInfo\\{language:04x}{page:04x}\\FileDescription"):
        return ""
    return ctypes.wstring_at(found.value).strip()


def name_and_id(pid: int, handle: int, framed: bool) -> tuple[str, str]:
    """``framed``: the window is the frame Windows puts around an app from the Store."""

    path, own = ("", id_of_window(handle)) if framed else program_of(pid)
    own = own.casefold()
    for app in installed():
        if own and app["own"].casefold() == own or path and (
            app["path"].casefold() == path.casefold()
        ):
            return app["name"], app["id"]
    if not path:
        return "", own
    return described(path) or os.path.splitext(id_of(path))[0].title(), own or id_of(path)
