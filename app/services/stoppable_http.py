"""Stop an HTTP call to a local engine at any moment, including before it has answered.

A model server that is still reading a long prompt sends nothing: no line to check a
flag at and, with Ollama, not even response headers. What ends its work is the
connection closing. So while a stoppable call runs, its socket is known here from the
moment the request is sent, and a watcher shuts it down as soon as the caller stops.

Nothing about the request changes -- same method, body, headers and streaming -- which
is why blocking helper calls (the router, the query planner) use it as well as answers.
Plain ``http`` only: that is how engines on this machine are reached. Calls to hosted
providers do not go through here.
"""

from __future__ import annotations

import contextvars
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import HTTPConnectionPool

#: How often a watcher asks whether the caller has stopped.
CHECK_SECONDS = 0.05


class StopWatch:
    """Shuts one call's socket down when ``should_stop`` says so."""

    def __init__(self, should_stop: Callable[[], bool]) -> None:
        self._should_stop = should_stop
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._sock: socket.socket | None = None
        self._fired = False

    def attach(self, sock: Any) -> None:
        if not isinstance(sock, socket.socket):
            return
        with self._lock:
            self._sock = sock
            fired = self._fired and not self._done.is_set()
        if fired:  # stopped while the connection was being made
            _shutdown(sock)

    def _watch(self) -> None:
        while not self._done.wait(CHECK_SECONDS):
            try:
                stopping = bool(self._should_stop())
            except Exception:  # noqa: BLE001 - a failing check leaves the caller's own
                return
            if stopping:
                with self._lock:
                    self._fired = True
                    # Never one the call has finished with. Callers also give a watched
                    # call its own session, so its connection is never anyone else's.
                    if self._sock is not None and not self._done.is_set():
                        _shutdown(self._sock)
                if self._sock is not None:
                    return

    def start(self) -> None:
        threading.Thread(target=self._watch, name="neo-call-stop", daemon=True).start()

    def close(self) -> None:
        with self._lock:
            self._done.set()
            self._sock = None


def _shutdown(sock: socket.socket) -> None:
    # shutdown, not close: it wakes a thread blocked in recv on every platform, and the
    # server sees the connection end.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


_current: contextvars.ContextVar[StopWatch | None] = contextvars.ContextVar(
    "neo_call_stop_watch", default=None
)


@contextmanager
def watching(should_stop: Callable[[], bool] | None) -> Iterator[StopWatch | None]:
    """Watch the calls made through ``StoppableAdapter`` in this block."""

    if should_stop is None:
        yield None
        return
    watch = StopWatch(should_stop)
    watch.start()
    try:
        yield watch
    finally:
        watch.close()


@contextmanager
def _sending(watch: StopWatch | None) -> Iterator[None]:
    """Make ``watch`` the one the connection reports its socket to, while it sends.

    Set only around the call itself: a streamed reply is read inside a generator, whose
    context is its consumer's, and must not leave the watch set there between reads.
    """

    token = _current.set(watch)
    try:
        yield
    finally:
        _current.reset(token)


class _Connection(HTTPConnection):
    def request(self, *args: Any, **kwargs: Any) -> None:
        super().request(*args, **kwargs)
        watch = _current.get()
        if watch is not None:
            watch.attach(self.sock)


class _Pool(HTTPConnectionPool):
    ConnectionCls = _Connection


class StoppableAdapter(HTTPAdapter):
    """The standard adapter, with connections that report their socket to the watch."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            **self.poolmanager.pool_classes_by_scheme, "http": _Pool,
        }


def mount(session: requests.Session) -> requests.Session:
    session.mount("http://", StoppableAdapter())
    return session


def send(
    session: requests.Session, url: str, *, watch: StopWatch | None, **kwargs: Any
) -> requests.Response:
    """``session.post`` with its socket known to ``watch``."""

    with _sending(watch):
        return session.post(url, **kwargs)
