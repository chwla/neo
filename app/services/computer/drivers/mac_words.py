"""The words in a window whose app does not say what it shows, read on this Mac.

A picture of that one window is made in memory, read by macOS itself (Vision) and dropped. It is
never written to a file and never leaves this process; only the words and their places do.
"""

from __future__ import annotations

import ctypes
import re
from ctypes import c_bool, c_double, c_float, c_long, c_uint32, c_ulong, c_void_p

from mac import CG, OBJC, Ref, _declare, _objc_text, _send

_VISION = "/System/Library/Frameworks/Vision.framework/Vision"
#: Under this Vision guesses. A wrong name on a button is worse than none.
_SURE = 0.4


class Box(ctypes.Structure):
    _fields_ = [("x", c_double), ("y", c_double), ("w", c_double), ("h", c_double)]


_window_image = _declare(
    CG, "CGWindowListCreateImage", c_void_p, Box, c_uint32, c_uint32, c_uint32)
_rectangle = _declare(
    CG, "CGRectMakeWithDictionaryRepresentation", c_bool, c_void_p, ctypes.POINTER(Box))


def bounds(dictionary: int) -> tuple[float, float, float, float]:
    """The place of a window, from the list macOS keeps of them."""

    box = Box()
    _rectangle(dictionary, ctypes.byref(box))
    return box.x, box.y, box.w, box.h


def read(number: int) -> list[tuple[str, float, float, float, float]]:
    """The lines of text in window ``number``, each with its place as parts of the window."""

    nowhere = Box(float("inf"), float("inf"), 0, 0)  # "as large as the window is"
    pointer = _window_image(nowhere, 8, number, 1)
    return read_picture(Ref(pointer)) if pointer else []


def read_picture(image: Ref) -> list[tuple[str, float, float, float, float]]:
    ctypes.cdll.LoadLibrary(_VISION)

    def kind(name: str) -> int:
        return OBJC.objc_getClass(name.encode())

    pool = _send(_send(kind("NSAutoreleasePool"), "alloc"), "init")
    try:
        request = _send(_send(kind("VNRecognizeTextRequest"), "alloc"), "init")
        for selector, value, sort in (
            ("setRecognitionLevel:", 0, c_long), ("setUsesLanguageCorrection:", True, c_bool),
            ("setAutomaticallyDetectsLanguage:", True, c_bool),
        ):
            if _send(request, "respondsToSelector:", OBJC.sel_registerName(selector.encode()),
                     result=c_bool, types=(c_void_p,)):
                _send(request, selector, value, result=None, types=(sort,))
        handler = _send(
            _send(kind("VNImageRequestHandler"), "alloc"), "initWithCGImage:options:",
            image.pointer, _send(kind("NSDictionary"), "dictionary"), types=(c_void_p, c_void_p),
        )
        asked = _send(kind("NSArray"), "arrayWithObject:", request, types=(c_void_p,))
        done = _send(handler, "performRequests:error:", asked, None, result=c_bool,
                     types=(c_void_p, c_void_p))
        found = _lines(_send(request, "results")) if done else []
        for thing in (handler, request):
            _send(thing, "release", result=None)
        return found
    finally:
        _send(pool, "drain", result=None)


#: What an icon beside the words is read as.
_SIGNS = re.compile(r"^[^\w\"“„'(\[+\-−][^\w\"“„'(\[]*(?=\w)")


def _name(text: str) -> str:
    text = " ".join(text.split())
    return _SIGNS.sub("", text) if any(map(str.isalnum, text)) else (
        text if text in "+-−×÷=%" else ""
    )


def _lines(results: int | None) -> list[tuple[str, float, float, float, float]]:
    found = []
    for index in range(_send(results, "count", result=c_ulong) if results else 0):
        one = _send(results, "objectAtIndex:", index, types=(c_ulong,))
        best = _send(one, "topCandidates:", 1, types=(c_ulong,))
        if not _send(best, "count", result=c_ulong):
            continue
        said = _send(best, "objectAtIndex:", 0, types=(c_ulong,))
        text = _name(_objc_text(_send(said, "string")))
        if not text or _send(said, "confidence", result=c_float) < _SURE:
            continue
        # As a value, because Intel Macs return a rectangle of this size in another way.
        box, value = Box(), _send(one, "valueForKey:", _key("boundingBox"), types=(c_void_p,))
        _send(value, "getValue:", ctypes.addressof(box), result=None, types=(c_void_p,))
        found.append((text, box.x, 1 - box.y - box.h, box.w, box.h))  # counted from below
    return sorted(found, key=lambda line: (round(line[2], 2), line[1]))


def _key(name: str) -> int:
    return _send(OBJC.objc_getClass(b"NSString"), "stringWithUTF8String:", name.encode(),
                 types=(ctypes.c_char_p,))
