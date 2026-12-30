"""D-Bus in plain Python: calls and their answers, over one connection.

The apps of a Linux desktop describe themselves over D-Bus. Every ready-made library for it is
a package some distributions do not install, and the helper has to run with a bare Python.
Only what the driver needs is here: calling, reading the answers, and hearing signals.
"""

from __future__ import annotations

import os
import re
import select
import socket
import struct
import time
from collections import deque
from typing import NamedTuple
from urllib.parse import unquote

#: A message larger than this is not from an app that means well.
MOST_BYTES = 16 * 1024 * 1024
_FIXED = {
    "y": ("B", 1), "b": ("I", 4), "n": ("h", 2), "q": ("H", 2), "i": ("i", 4), "u": ("I", 4),
    "x": ("q", 8), "t": ("Q", 8), "d": ("d", 8), "h": ("I", 4),
}
_CLOSE = {"(": ")", "{": "}"}


class BusError(Exception):
    """An answer that says no, or no answer. ``name`` is the D-Bus name of the error."""

    def __init__(self, name: str, message: str = "") -> None:
        super().__init__(message or name)
        self.name = name


def split(signature: str) -> list[str]:
    """``sa{sv}i`` as its complete types: ``s``, ``a{sv}``, ``i``."""

    found, at = [], 0
    while at < len(signature):
        end = _end(signature, at)
        found.append(signature[at:end])
        at = end
    return found


def _end(signature: str, at: int) -> int:
    first = signature[at]
    if first == "a":
        return _end(signature, at + 1)
    if first not in _CLOSE:
        return at + 1
    at += 1
    while signature[at] != _CLOSE[first]:
        at = _end(signature, at)
    return at + 1


def _step(kind: str) -> int:
    """What a type's place in a message is a multiple of."""

    if kind[0] in "({":
        return 8
    if kind[0] in "gv":
        return 1
    return _FIXED[kind[0]][1] if kind[0] in _FIXED else 4


class Writer:
    def __init__(self) -> None:
        self.data = bytearray()

    def pad(self, step: int) -> None:
        self.data += bytes(-len(self.data) % step)

    def put(self, kind: str, value) -> None:
        first = kind[0]
        self.pad(_step(kind))
        if first in _FIXED:
            self.data += struct.pack("<" + _FIXED[first][0], value)
        elif first in "so":
            text = value.encode("utf-8")
            self.data += struct.pack("<I", len(text)) + text + b"\0"
        elif first == "g":
            self.data += bytes([len(value)]) + value.encode() + b"\0"
        elif first == "v":
            inner, value = value
            self.put("g", inner)
            self.put(inner, value)
        elif first == "a":
            inner, place = kind[1:], len(self.data)
            self.data += bytes(4)
            self.pad(_step(inner))
            start = len(self.data)
            for one in value.items() if inner[0] == "{" else value:
                self.put(inner, one)
            struct.pack_into("<I", self.data, place, len(self.data) - start)
        else:
            for one, part in zip(split(kind[1:-1]), value, strict=True):
                self.put(one, part)


class Reader:
    def __init__(self, data: bytes, order: str = "<") -> None:
        self.data, self.at, self.order = data, 0, order

    def take(self, kind: str):
        first = kind[0]
        self.at += -self.at % _step(kind)
        if first in _FIXED:
            code, size = _FIXED[first]
            value = struct.unpack_from(self.order + code, self.data, self.at)[0]
            self.at += size
            return bool(value) if first == "b" else value
        if first in "so":
            return self._text(self.take("u"))
        if first == "g":
            return self._text(self.take("y"))
        if first == "v":
            return self.take(self.take("g"))
        if first == "a":
            inner, size = kind[1:], self.take("u")
            self.at += -self.at % _step(inner)
            end, found = self.at + size, []
            if end > len(self.data):
                raise ValueError("a list longer than its message")
            while self.at < end:
                found.append(self.take(inner))
            return dict(found) if inner[0] == "{" else found
        return tuple(self.take(one) for one in split(kind[1:-1]))

    def _text(self, size: int) -> str:
        raw = self.data[self.at : self.at + size]
        self.at += size + 1
        return raw.decode("utf-8", "replace")


def _connect(address: str) -> socket.socket:
    """The first address of a list that answers: ``unix:path=/run/user/1000/bus,guid=…``."""

    problem: OSError | None = None
    for one in filter(None, address.split(";")):
        kind, _, rest = one.partition(":")
        details = dict(part.split("=", 1) for part in rest.split(",") if "=" in part)
        where = details.get("path") or ("\0" + details["abstract"] if "abstract" in details else "")
        if kind != "unix" or not where:
            continue
        link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            link.settimeout(5)
            link.connect(unquote(where))
            return link
        except OSError as exc:
            link.close()
            problem = exc
    raise BusError("NoServer", str(problem or "This desktop offers no message service."))


class Message(NamedTuple):
    kind: int  # 2 an answer, 3 an error, 4 a signal
    answers: int
    values: list
    error: str
    member: str


class Bus:
    """One connection. Used by one thread at a time."""

    def __init__(self, address: str) -> None:
        self._link = _connect(address)
        self._waiting = b""
        self._number = 0
        self._signals: deque[Message] = deque(maxlen=50)
        who = str(os.getuid()).encode().hex()
        self._link.sendall(f"\0AUTH EXTERNAL {who}\r\n".encode())
        while b"\r\n" not in self._waiting:
            self._more(time.monotonic() + 5)
        line, self._waiting = self._waiting.split(b"\r\n", 1)
        if not re.match(rb"OK\b", line):
            raise BusError("NotAllowed", "The desktop's message service refused Neo.")
        self._link.sendall(b"BEGIN\r\n")
        driver = "org.freedesktop.DBus"
        self.name = self.call(driver, "/org/freedesktop/DBus", driver, "Hello")[0]

    def close(self) -> None:
        self._link.close()

    def call(
        self, to: str, path: str, interface: str, member: str, signature: str = "",
        *values, seconds: float = 2.0, start: bool = True,
    ) -> list:
        """What the answer holds, in order. ``start``: start the service if it is not running."""

        number = self._send((to, path, interface, member, signature, *values), start)
        answer = self._answers({number}, seconds)[number]
        if isinstance(answer, BusError):
            raise answer
        return answer

    def many(self, calls: list[tuple], seconds: float = 2.0) -> list:
        """Many calls at once, which is far quicker than waiting for each answer in turn.

        What each answer holds, or its ``BusError``. The time is for all of them together.
        """

        numbers = [self._send(call, True) for call in calls]
        answers = self._answers(set(numbers), seconds)
        return [answers[number] for number in numbers]

    def watch(self, rule: str) -> None:
        driver = "org.freedesktop.DBus"
        self.call(driver, "/org/freedesktop/DBus", driver, "AddMatch", "s", rule)

    def signal(self, seconds: float) -> Message | None:
        """The next signal, or nothing within the time."""

        until = time.monotonic() + seconds
        while not self._signals:
            try:
                message = self._message(until)
            except BusError as exc:
                if exc.name == "NoAnswer":
                    return None
                raise
            if message.kind == 4:
                self._signals.append(message)
        return self._signals.popleft()

    def _send(self, call: tuple, start: bool) -> int:
        to, path, interface, member, *rest = call
        signature, values = (rest[0], rest[1:]) if rest else ("", ())
        self._number += 1
        body = Writer()
        for kind, value in zip(split(signature), values, strict=True):
            body.put(kind, value)
        fields = [(1, ("o", path)), (2, ("s", interface)), (3, ("s", member)), (6, ("s", to))]
        if signature:
            fields.append((8, ("g", signature)))
        head = Writer()
        head.data += b"l\x01" + (b"\x00" if start else b"\x02") + b"\x01"
        head.data += struct.pack("<II", len(body.data), self._number)
        head.put("a(yv)", fields)
        head.pad(8)
        try:
            self._link.settimeout(5)
            self._link.sendall(bytes(head.data + body.data))
        except OSError as exc:
            raise BusError("Gone", "The desktop's message service has gone.") from exc
        return self._number

    def _answers(self, numbers: set[int], seconds: float) -> dict[int, list | BusError]:
        until, found = time.monotonic() + seconds, {}
        while len(found) < len(numbers):
            try:
                message = self._message(until)
            except BusError as exc:
                if exc.name != "NoAnswer":
                    raise
                return {number: exc for number in numbers} | found
            if message.kind == 4:
                self._signals.append(message)
            elif message.answers in numbers:  # else the answer to a call that was given up on
                found[message.answers] = message.values if message.kind != 3 else BusError(
                    message.error, str(message.values[0]) if message.values else ""
                )
        return found

    def fileno(self) -> int:
        return self._link.fileno()

    def _more(self, until: float) -> None:
        # Without any time left, what has arrived already is still read.
        left = max(until - time.monotonic(), 0)
        if not select.select([self._link], [], [], left)[0]:
            raise BusError("NoAnswer", "The app did not answer in time.")
        try:
            data = self._link.recv(65536)
        except OSError as exc:
            raise BusError("Gone", "The desktop's message service has gone.") from exc
        if not data:
            raise BusError("Gone", "The desktop's message service has gone.")
        self._waiting += data

    def _message(self, until: float) -> Message:

        while len(self._waiting) < 16:
            self._more(until)
        order = "<" if self._waiting[:1] == b"l" else ">"
        size, _, fields = struct.unpack_from(order + "III", self._waiting, 4)
        start = 16 + fields + -fields % 8
        if start + size > MOST_BYTES:
            raise BusError("Gone", "An app sent more than Neo reads.")
        while len(self._waiting) < start + size:
            self._more(until)
        head, body = self._waiting[:start], self._waiting[start : start + size]
        self._waiting = self._waiting[start + size :]
        reader = Reader(head, order)
        reader.at = 12
        known = dict(reader.take("a(yv)"))
        content = Reader(body, order)
        values = [content.take(kind) for kind in split(known.get(8, ""))]
        return Message(
            head[1], known.get(5, 0), values, str(known.get(4, "")), str(known.get(3, ""))
        )
