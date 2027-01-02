"""What the windows of other apps show and offer, through Windows's UI Automation.

A window is read in one question: Windows brings the whole tree over with the facts Neo wants,
and everything after that happens here, without asking the app again.
"""

from __future__ import annotations

from ctypes import POINTER, byref, c_int, c_void_p

import windows_com
from windows_com import Com, ComError, Guid, Text, Variant

# The facts of a control, by the numbers Windows gives them.
REF, PLACE, TYPE, NAME = 30000, 30001, 30003, 30005
FOCUSED, FOCUSABLE, ENABLED, CLASS, HELP, PASSWORD = 30008, 30009, 30010, 30012, 30013, 30019
HANDLE, HIDDEN, FRAMEWORK, STATE_NOTE = 30020, 30022, 30024, 30102
VALUE, READ_ONLY, NUMBER, SCROLLED, SCROLLS = 30045, 30046, 30047, 30055, 30058
OPEN, MODAL, SELECTED, TOGGLED, DIALOG = 30070, 30077, 30079, 30086, 30174
CAN_OPEN, CAN_INVOKE, CAN_SCROLL, CAN_SELECT = 30028, 30031, 30034, 30036
CAN_READ, CAN_TOGGLE, CAN_WRITE = 30040, 30041, 30043
_FACTS = (
    REF, PLACE, TYPE, NAME, FOCUSED, FOCUSABLE, ENABLED, CLASS, HELP, PASSWORD, HANDLE, HIDDEN,
    FRAMEWORK, STATE_NOTE, VALUE, READ_ONLY, NUMBER, SCROLLED, SCROLLS, OPEN, MODAL, SELECTED,
    TOGGLED, DIALOG, CAN_OPEN, CAN_INVOKE, CAN_SCROLL, CAN_SELECT, CAN_READ, CAN_TOGGLE, CAN_WRITE,
)

# What can be done with a control: the number of the pattern and its interface.
INVOKE = (10000, "fb377fbe-8ea6-46d5-9c73-6499642d3059")
WRITE = (10002, "a94cd8b1-0844-4cd6-9d2d-640537ab39e9")
SCROLL = (10004, "88f4d42a-e881-459d-a77c-73bbbb7e02dc")
EXPAND = (10005, "619be086-1f4e-4ee4-bafa-210128738730")
SELECT = (10010, "a8efa66a-0fda-421a-9194-38021f3578ea")
READ = (10014, "32eba289-3583-42c9-9c59-3b6d9a1e9b6a")
TOGGLE = (10015, "94cf8058-9b8d-4ab9-8bfd-4cd0a33c8c70")
SHOW = (10017, "b488300f-d015-4f19-9c29-bb595e3645ef")
DEFAULT = (10018, "828055ad-355b-4435-86d5-3b51c14a9b1b")

_AUTOMATION = "e22ad333-b25f-460c-83d0-0581107395c9"
_AUTOMATION_2 = "34723aff-0c9d-49d0-9896-7ab52df8cd8a"
_ONLY_THIS, _ALL_OF_IT = 1, 7
#: How long an app may take to answer, in milliseconds.
PATIENCE = 4000


class Node:
    """A control as it was at the moment of the question."""

    def __init__(self, element: Com) -> None:
        self.element, self._facts, self._children = element, {}, None

    def fact(self, number: int):
        if number not in self._facts:
            value = Variant()
            try:
                self.element.call(12, number, byref(value), types=(c_int, POINTER(Variant)))
                self._facts[number] = windows_com.taken(value)
            except ComError:
                self._facts[number] = None
        return self._facts[number]

    @property
    def ref(self) -> tuple:
        return tuple(self.fact(REF) or ())

    @property
    def children(self) -> list[Node]:
        if self._children is None:
            self._children = []
            try:
                found = self.element.object(19)
                count = found.number(3) if found else 0
                self._children = [
                    Node(one) for index in range(count)
                    if (one := found.object(4, index, types=(c_int,)))
                ]
            except ComError:
                pass
        return self._children


class Automation:
    def __init__(self) -> None:
        self._system = windows_com.create(_AUTOMATION, _AUTOMATION_2)
        self._system.call(59, 0, types=(c_int,))  # reading must not move the cursor
        self._system.call(61, PATIENCE, types=(c_int,))
        self._system.call(63, PATIENCE, types=(c_int,))
        self._whole, self._single = self._question(_ALL_OF_IT), self._question(_ONLY_THIS)

    def _question(self, how_far: int) -> Com:
        """What Windows is to bring along. Of a whole window only what can be seen: a long page
        has thousands of parts further down."""

        asked = self._system.object(20)
        for number in _FACTS:
            try:
                asked.call(3, number, types=(c_int,))
            except ComError:
                continue  # an older Windows does not know it
        asked.call(7, how_far, types=(c_int,))
        if how_far == _ALL_OF_IT:
            controls = self._system.object(18)
            shown = self._system.object(
                23, HIDDEN, windows_com.yes_or_no(False), types=(c_int, Variant))
            both = self._system.object(
                25, controls.pointer, shown.pointer, types=(c_void_p, c_void_p))
            asked.call(9, both.pointer, types=(c_void_p,))
        return asked

    def window(self, handle: int) -> Node:
        """A window with everything in it that can be seen."""

        return Node(self._system.object(
            10, handle, self._whole.pointer, types=(c_void_p, c_void_p)))

    def focused(self) -> Node | None:
        """What the keyboard writes into right now, in whichever app that is."""

        found = self._system.object(8)
        return self.now(found) if found else None

    def now(self, element: Com, all_of_it: bool = False) -> Node:
        """The same control as it is now."""

        asked = self._whole if all_of_it else self._single
        found = element.object(9, asked.pointer, types=(c_void_p,))
        if found is None:
            raise ComError(windows_com.NOT_THERE)
        return Node(found)


def way(element: Com, pattern: tuple[int, str]) -> Com | None:
    """One thing that can be done with a control, if the app offers it."""

    try:
        return element.object(
            14, pattern[0], byref(Guid(pattern[1])), types=(c_int, POINTER(Guid)))
    except ComError:
        return None


def focus(element: Com) -> None:
    element.call(3)


def do(element: Com, pattern: tuple[int, str]) -> bool:
    """Press, choose, tick or open: the first thing each of these patterns offers."""

    found = way(element, pattern)
    if found is None:
        return False
    if pattern is DEFAULT:
        found.call(4)
    else:
        found.call(3)
    return True


def close(element: Com) -> None:
    found = way(element, EXPAND)
    if found is not None:
        found.call(4)


def write(element: Com, text: str) -> bool:
    found = way(element, WRITE)
    if found is None:
        return False
    with Text(text) as given:
        found.call(3, given, types=(c_void_p,))
    return True


def written(element: Com) -> str | None:
    """All that is in a field."""

    if found := way(element, WRITE):
        return found.text(4)
    return read(element, -1)


def read(element: Com, most: int) -> str | None:
    """The text of a document, up to that many letters. -1 is all of it."""

    found = way(element, READ)
    if found is None:
        return None
    try:
        whole = found.object(7)
        return whole.text(12, most, types=(c_int,)) if whole else None
    except ComError:
        return None


def selected(element: Com, most: int) -> str:
    """The text that is selected in a field or a document."""

    found = way(element, READ)
    if found is None:
        return ""
    try:
        parts = found.object(5)
        many = parts.number(3) if parts else 0
        ranges = [parts.object(4, index, types=(c_int,)) for index in range(min(many, 50))]
        return "\n".join(one.text(12, most, types=(c_int,)) for one in ranges if one)
    except ComError:
        return ""


def scroll(element: Com, down: bool) -> bool:
    """A page further, up or down."""

    found = way(element, SCROLL)
    if found is None:
        return False
    found.call(3, 2, 3 if down else 0, types=(c_int, c_int))
    return True


