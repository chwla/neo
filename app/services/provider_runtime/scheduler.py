"""Foreground first: model work nobody is waiting for yields to work somebody is.

A local engine serves one request at a time, first come first served. Without
this, a memory extraction or a prompt preparation that started a moment before
someone pressed Send made them wait for all of it -- tens of seconds on a CPU.

Two parts:

* Every model call made through the provider runtime is foreground. It is
  registered for as long as it runs (``foreground``).
* Background work runs inside ``background``. On an engine that defers (every local
  one, whatever its tier), it starts only when no foreground call is live there, and the
  moment one starts it is cancelled -- unless it is preparing exactly the prompt
  that call is about to send, in which case finishing it is the fastest thing
  for the foreground too.

Cancelling is real cancellation, not a Python flag: the background call's socket
is shut down, which is what makes Ollama stop the request (``CancelToken``). Ollama
stops only between prompt batches, which is why Light engines also pin a small
batch (``performance.pinned_num_batch``): the wait is bounded by one batch.

On engines that do not defer (remote ones) background work starts at once and is
never cancelled: they serve many requests side by side.
"""

from __future__ import annotations

import contextvars
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

_LOG = logging.getLogger("neo.provider_runtime.scheduler")

_condition = threading.Condition()
_foreground: dict[str, int] = {}
_jobs: dict[int, _Job] = {}
#: Deferred work waiting for its engine: id -> (engine, priority).
_waiting: dict[int, tuple[str, int]] = {}
_next_id = 0
_closed = False

#: Higher runs first among deferred work on one engine. Preparing the next turn
#: comes before extraction: it is what the person's next message waits on.
PRIORITY_PREPARE_TURN = 30
PRIORITY_EXTRACTION = 20
PRIORITY_INDEXING = 10
PRIORITY_OPPORTUNISTIC = 0


class Preempted(RuntimeError):
    """Background work was stopped because foreground work needed the engine."""


class CancelToken:
    """Cancels one background call by shutting down its socket from any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._sockets: list[socket.socket] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def attach(self, sock: socket.socket | None) -> None:
        """Register the socket a call is about to block on."""

        if sock is None:
            return
        with self._lock:
            self._sockets.append(sock)
            cancelled = self._event.is_set()
        if cancelled:
            _shutdown(sock)

    def detach(self, sock: socket.socket | None) -> None:
        with self._lock:
            if sock in self._sockets:
                self._sockets.remove(sock)

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            sockets = list(self._sockets)
        for sock in sockets:
            _shutdown(sock)

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise Preempted("background model work was preempted")


def _shutdown(sock: socket.socket) -> None:
    # shutdown, not close: it wakes a thread blocked in recv on every platform,
    # and the server sees the connection end and cancels the request.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


#: The cancel token of the background work running in this context, if any. Deep
#: transports read it to attach their socket without every layer passing it on.
current_token: contextvars.ContextVar[CancelToken | None] = contextvars.ContextVar(
    "neo_background_cancel_token", default=None
)


@dataclass
class _Job:
    engine: str
    kind: str
    token: CancelToken
    preemptible: bool
    prefix: tuple[tuple[str, str], ...] = ()
    deferred: bool = False
    priority: int = 0
    started: float = field(default_factory=time.monotonic)


def _must_wait(engine: str, job_id: int, priority: int) -> bool:
    """Whether deferred work must keep waiting for its engine (lock held)."""

    if _foreground.get(engine):
        return True
    if any(job.engine == engine and job.deferred for job in _jobs.values()):
        return True
    return any(
        other_engine == engine
        and (other_priority > priority or (other_priority == priority and other_id < job_id))
        for other_id, (other_engine, other_priority) in _waiting.items()
        if other_id != job_id
    )


def engine_key(base_url: str | None) -> str:
    return str(base_url or "").rstrip("/").lower()


def _signature(messages: Sequence[Any] | None) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for message in messages or ():
        role = getattr(message, "role", None)
        content = getattr(message, "content", None)
        if role is None and isinstance(message, dict):
            role, content = message.get("role"), message.get("content")
        out.append((str(role or ""), str(content or "")))
    return tuple(out)


def _continues(prefix: tuple[tuple[str, str], ...], messages: tuple[tuple[str, str], ...]) -> bool:
    return bool(prefix) and len(prefix) <= len(messages) and messages[: len(prefix)] == prefix


@contextmanager
def foreground(base_url: str | None, messages: Sequence[Any] | None = None) -> Iterator[None]:
    """Hold an engine for a call someone is waiting for."""

    engine = engine_key(base_url)
    if not engine:
        yield
        return
    wanted = _signature(messages)
    with _condition:
        _foreground[engine] = _foreground.get(engine, 0) + 1
        victims = [
            job
            for job in _jobs.values()
            if job.engine == engine and job.preemptible and not _continues(job.prefix, wanted)
        ]
    for job in victims:
        _LOG.info("background_preempted kind=%s engine=%s", job.kind, engine)
        job.token.cancel()
    try:
        yield
    finally:
        with _condition:
            remaining = _foreground.get(engine, 1) - 1
            if remaining > 0:
                _foreground[engine] = remaining
            else:
                _foreground.pop(engine, None)
            _condition.notify_all()


def foreground_live(base_url: str | None = None) -> bool:
    with _condition:
        if base_url is None:
            return bool(_foreground)
        return bool(_foreground.get(engine_key(base_url)))


@contextmanager
def background(
    base_url: str | None,
    *,
    kind: str,
    defer: bool,
    preemptible: bool = True,
    prefix: Sequence[Any] | None = None,
    wait_seconds: float | None = None,
    should_abort: Callable[[], bool] | None = None,
    priority: int = PRIORITY_OPPORTUNISTIC,
) -> Iterator[CancelToken]:
    """Run background model work on an engine; yields its cancel token.

    With ``defer``, waits until no foreground call is live on the engine, no other
    deferred work is running there and none of higher ``priority`` is waiting
    (raising ``Preempted`` if ``wait_seconds`` runs out or ``should_abort`` says
    so). The work is then cancelled whenever a foreground call starts, unless it
    is not ``preemptible`` or ``prefix`` is exactly the start of that call's
    messages. Without ``defer`` the work starts at once and nothing cancels it.
    """

    global _next_id
    engine = engine_key(base_url)
    token = CancelToken()
    deadline = None if wait_seconds is None else time.monotonic() + wait_seconds
    with _condition:
        _next_id += 1
        job_id = _next_id
        outranked: list[_Job] = []
        if defer:
            _waiting[job_id] = (engine, priority)
            # Preparing the next message outranks extraction already under way.
            outranked = [
                job
                for job in _jobs.values()
                if job.engine == engine and job.preemptible and job.priority < priority
            ]
    for job in outranked:
        _LOG.info("background_outranked kind=%s by=%s", job.kind, kind)
        job.token.cancel()
    with _condition:
        try:
            while defer and _must_wait(engine, job_id, priority):
                if _closed or (should_abort is not None and should_abort()):
                    raise Preempted("background work abandoned before it started")
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise Preempted("foreground work kept the engine busy")
                _condition.wait(timeout=min(1.0, remaining) if remaining is not None else 1.0)
            if _closed:
                raise Preempted("shutting down")
            # Asked again on admission: the wait can end (a foreground call
            # finishing) between two of the checks above, and work that was
            # abandoned meanwhile must not start.
            if defer and should_abort is not None and should_abort():
                raise Preempted("background work abandoned before it started")
        finally:
            _waiting.pop(job_id, None)
            _condition.notify_all()
        _jobs[job_id] = _Job(
            engine=engine,
            kind=kind,
            token=token,
            preemptible=bool(defer and preemptible),
            prefix=_signature(prefix),
            deferred=defer,
            priority=priority,
        )
    reset = current_token.set(token)
    try:
        yield token
    finally:
        current_token.reset(reset)
        with _condition:
            _jobs.pop(job_id, None)
            _condition.notify_all()


def running(kind: str | None = None) -> list[dict[str, Any]]:
    with _condition:
        return [
            {"kind": job.kind, "engine": job.engine, "preemptible": job.preemptible,
             "seconds": round(time.monotonic() - job.started, 1)}
            for job in _jobs.values()
            if kind is None or job.kind == kind
        ]


def shutdown() -> None:
    """Cancel every background call and refuse new ones (process shutdown)."""

    global _closed
    with _condition:
        _closed = True
        jobs = list(_jobs.values())
        _condition.notify_all()
    for job in jobs:
        job.token.cancel()


def closed() -> bool:
    """Whether Neo is shutting down."""

    return _closed


def reset() -> None:
    """Tests only: forget all state."""

    global _closed
    with _condition:
        _foreground.clear()
        _jobs.clear()
        _waiting.clear()
        _closed = False
