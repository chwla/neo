"""The sign that Neo is using the computer, on Linux: a notification with a Stop button."""

from __future__ import annotations

import os
import queue
import select
import socket
import time
from collections.abc import Callable

from linux_bus import Bus, BusError

_WHO = "org.freedesktop.Notifications"
_WHERE = "/org/freedesktop/Notifications"


class Sign:
    """``run`` listens on the main thread, and is the only one to use the connection."""

    def __init__(self, stopped: Callable[[], None], failed: type[Exception]) -> None:
        self._stopped, self._failed = stopped, failed
        self._wake, self._woken = socket.socketpair()
        self._wanted: queue.Queue[tuple[str, queue.Queue]] = queue.Queue()
        self._bus: Bus | None = None
        self._number, self._text, self._since = 0, "", 0.0

    def say(self, text: str) -> None:
        """From another thread. Back once it can be seen, because no step goes without it."""

        done: queue.Queue = queue.Queue()
        self._wanted.put((text, done))
        self._wake.send(b"1")
        try:
            problem = done.get(timeout=5)
        except queue.Empty:
            problem = BusError("NoAnswer")
        if problem and text:
            raise self._failed(
                "This desktop shows no notifications, so Neo cannot show that it is at work, and "
                "it uses no app without that. Tell the user.", "failed",
            )

    def mark(self, _frame, _note: str, _fresh: bool = False) -> None:
        """Nothing is ringed here, and nobody can say whether the person pressed it."""

    def run(self) -> None:
        while True:
            if self._bus is not None:
                try:
                    self._listen()
                except (BusError, OSError):
                    self._bus = None
            watched = [self._woken, *([self._bus] if self._bus else [])]
            ready, _, _ = select.select(watched, [], [])
            if self._woken not in ready:
                continue
            self._woken.recv(1)
            text, done = self._wanted.get()
            try:
                self._show(text)
                done.put(None)
            except (BusError, OSError) as exc:
                self._bus = None
                done.put(exc)

    def _listen(self) -> None:
        while (signal := self._bus.signal(0)) is not None:
            about = signal.values[0] if signal.values else None
            if about != self._number or not self._number:
                continue
            if signal.member == "ActionInvoked":
                self._number, self._text = 0, ""
                self._stopped()
            elif signal.member == "NotificationClosed":
                # Swiped away, and Neo is still at work: it comes back, or there would be nothing
                # to press Stop on. Not on a desktop that closes it at once.
                text, self._number, self._text = self._text, 0, ""
                if text and time.monotonic() - self._since > 2:
                    self._show(text)

    def _show(self, text: str) -> None:
        if text == self._text:
            return
        if self._bus is None:
            self._bus = Bus(os.environ.get("DBUS_SESSION_BUS_ADDRESS", ""))
            self._bus.watch(f"type='signal',interface='{_WHO}'")
            self._number = 0
        if not text:
            if self._number:
                self._bus.call(_WHO, _WHERE, _WHO, "CloseNotification", "u", self._number)
            self._number, self._text = 0, ""
            return
        # Critical is the one kind that stays until it is closed.
        hints = {"urgency": ("y", 2), "resident": ("b", True), "transient": ("b", True)}
        self._number = self._bus.call(
            _WHO, _WHERE, _WHO, "Notify", "susssasa{sv}i", "Neo", self._number, "", text,
            "Press Stop to end it.", ["stop", "Stop"], hints, 0, seconds=4,
        )[0]
        self._text, self._since = text, time.monotonic()
