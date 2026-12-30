"""Windows's own libraries, called with nothing but Python: COM objects by the place of their
methods, texts, and the values the system hands over.

The interfaces are described in Microsoft's public headers (UIAutomationClient.h, shobjidl_core.h).
"""

from __future__ import annotations

import ctypes
import uuid
from ctypes import POINTER, byref, c_double, c_int, c_long, c_short, c_ushort, c_void_p, c_wchar_p

#: How Windows calls functions. Elsewhere the driver is only ever tried with stand-ins.
FUNCTION = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

NOT_THERE = 0x80040201  # the control has gone
TIMED_OUT = 0x80131505


class ComError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"0x{code & 0xFFFFFFFF:08X}")
        self.code = code & 0xFFFFFFFF


class Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, text: str) -> None:
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


class _Value(ctypes.Union):
    _fields_ = [("number", c_long), ("real", c_double), ("yes", c_short), ("pointer", c_void_p),
                ("text", c_wchar_p), ("room", c_void_p * 2)]


class Variant(ctypes.Structure):
    """A value of any kind, as VARIANT and as PROPVARIANT."""

    _fields_ = [("kind", c_ushort), ("reserved", c_ushort * 3), ("value", _Value)]


_NUMBER, _REAL, _TEXT, _YES, _WIDE, _ARRAY = 3, 5, 8, 11, 31, 0x2000


class Com:
    """One COM object. It is given back to Windows when Python lets go of it."""

    def __init__(self, pointer: int) -> None:
        self.pointer = pointer

    def call(self, place: int, *arguments, types: tuple = ()) -> None:
        table = ctypes.cast(self.pointer, POINTER(POINTER(c_void_p))).contents
        said = FUNCTION(c_long, c_void_p, *types)(table[place])(self.pointer, *arguments)
        if said < 0:
            raise ComError(said)

    def object(self, place: int, *arguments, types: tuple = ()) -> Com | None:
        found = c_void_p()
        self.call(place, *arguments, byref(found), types=(*types, POINTER(c_void_p)))
        return Com(found.value) if found.value else None

    def number(self, place: int) -> int:
        found = c_int()
        self.call(place, byref(found), types=(POINTER(c_int),))
        return found.value

    def text(self, place: int, *arguments, types: tuple = ()) -> str:
        found = c_void_p()
        self.call(place, *arguments, byref(found), types=(*types, POINTER(c_void_p)))
        return taken_text(found.value)

    def __del__(self) -> None:
        pointer, self.pointer = self.pointer, 0
        if pointer:
            try:
                table = ctypes.cast(pointer, POINTER(POINTER(c_void_p))).contents
                FUNCTION(ctypes.c_ulong, c_void_p)(table[2])(pointer)
            except Exception:  # pragma: no cover - the program is ending
                pass


# -- texts and values -------------------------------------------------------------------


def _strings():
    library = ctypes.WinDLL("oleaut32")
    library.SysAllocString.restype = c_void_p
    library.SysAllocString.argtypes = [c_wchar_p]
    library.SysFreeString.argtypes = [c_void_p]
    library.VariantClear.argtypes = [c_void_p]
    library.SafeArrayDestroy.argtypes = [c_void_p]
    library.SafeArrayAccessData.argtypes = [c_void_p, POINTER(c_void_p)]
    library.SafeArrayUnaccessData.argtypes = [c_void_p]
    library.SafeArrayGetUBound.argtypes = [c_void_p, ctypes.c_uint, POINTER(c_long)]
    return library


_loaded: dict[str, object] = {}


def strings():
    if "oleaut32" not in _loaded:
        _loaded["oleaut32"] = _strings()
    return _loaded["oleaut32"]


def taken_text(pointer: int | None) -> str:
    """The text at that place, which is then given back."""

    if not pointer:
        return ""
    try:
        return ctypes.wstring_at(pointer)
    finally:
        strings().SysFreeString(pointer)


class Text:
    """A text as COM wants it, for the time of one call."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __enter__(self) -> int:
        self._pointer = strings().SysAllocString(self._text)
        return self._pointer

    def __exit__(self, *_) -> None:
        strings().SysFreeString(self._pointer)


def yes_or_no(value: bool) -> Variant:
    made = Variant(kind=_YES)
    made.value.yes = -1 if value else 0
    return made


def taken(value: Variant):
    """What is in a value, as Python has it. The value is empty afterwards."""

    kind = value.kind
    try:
        if kind == _TEXT:
            pointer = value.value.pointer
            return ctypes.wstring_at(pointer) if pointer else ""
        if kind == _NUMBER:
            return value.value.number
        if kind == _REAL:
            return value.value.real
        if kind == _YES:
            return bool(value.value.yes)
        if kind == _WIDE:
            return value.value.text or ""
        if kind & _ARRAY and kind & 0xFFF in {_NUMBER, _REAL}:
            return _row(value.value.pointer, kind & 0xFFF)
        return None
    finally:
        if kind == _WIDE:
            ctypes.WinDLL("ole32").PropVariantClear(byref(value))
        elif kind == _TEXT or kind & _ARRAY or kind in {9, 13}:
            strings().VariantClear(byref(value))


def _row(array: int, kind: int) -> list:
    last, data = c_long(), c_void_p()
    library = strings()
    if library.SafeArrayGetUBound(array, 1, byref(last)) < 0:
        return []
    if library.SafeArrayAccessData(array, byref(data)) < 0:
        return []
    try:
        item = c_long if kind == _NUMBER else c_double
        return list((item * (last.value + 1)).from_address(data.value)) if data.value else []
    finally:
        library.SafeArrayUnaccessData(array)


# -- making objects ---------------------------------------------------------------------


def begin(apartment: bool = False) -> None:
    """Once per thread, before anything else here."""

    said = ctypes.WinDLL("ole32").CoInitializeEx(None, 2 if apartment else 0)
    if said < 0 and said & 0xFFFFFFFF != 0x80010106:  # it was begun already, the other way
        raise ComError(said)


def end() -> None:
    ctypes.WinDLL("ole32").CoUninitialize()


def create(kind: str, interface: str) -> Com:
    found = c_void_p()
    said = ctypes.WinDLL("ole32").CoCreateInstance(
        byref(Guid(kind)), None, 1, byref(Guid(interface)), byref(found))
    if said < 0:
        raise ComError(said)
    return Com(found.value)
