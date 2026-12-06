from __future__ import annotations

import threading
from contextvars import ContextVar, Token, copy_context

_CANCEL: dict[str, threading.Event] = {}
_UPDATED: dict[str, threading.Event] = {}


class StopScope:
    """Stops the model streams started inside it, at once and from any thread.

    A chat turn notices Stop when the model sends something, and a local engine
    reading a long prompt sends nothing until it has read all of it: Stop pressed
    then left the engine reading, and the next message waited behind it. Streams
    started while a scope is current (``enter_scope``) are cancelled the moment it
    is stopped, and any started after that are cancelled as they start.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._streams: set[str] = set()

    @property
    def stopped(self) -> bool:
        return self._stopped

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            streams = list(self._streams)
        for request_id in streams:
            cancel(request_id)
            notify(request_id)

    def _add(self, request_id: str) -> None:
        with self._lock:
            self._streams.add(request_id)
            stopped = self._stopped
        if stopped:
            cancel(request_id)

    def _discard(self, request_id: str) -> None:
        with self._lock:
            self._streams.discard(request_id)


class StreamStopped(BaseException):
    """A stream ended because the stop scope it ran in was stopped.

    Like asyncio's ``CancelledError`` it is not an ``Exception``: handlers that turn a
    failed answer into a fallback reply must let a deliberate stop through, as they let
    through the ``GeneratorExit`` of a stream its reader closed.
    """


# The scope and the thread that entered it. Threads started inside a scope with a copy of
# its context (memory extraction, for one) outlive the turn and are not the turn's to stop.
_current_scope: ContextVar[tuple[StopScope, int] | None] = ContextVar(
    "neo_stream_stop_scope", default=None
)
_SCOPES: dict[str, StopScope] = {}


def enter_scope(scope: StopScope) -> Token:
    return _current_scope.set((scope, threading.get_ident()))


def exit_scope(token: Token) -> None:
    _current_scope.reset(token)


def current_scope() -> StopScope | None:
    entry = _current_scope.get()
    if entry is None or entry[1] != threading.get_ident():
        return None
    return entry[0]


def start(request_id: str, target) -> None:
    cancelled = _CANCEL.setdefault(request_id, threading.Event())
    _UPDATED[request_id] = threading.Event()
    scope = current_scope()
    if scope is not None:
        _SCOPES[request_id] = scope
        scope._add(request_id)
    caller_context = copy_context()

    def run():
        caller_context.run(target, cancelled)

    threading.Thread(target=run, daemon=True, name=f"provider-stream-{request_id[:8]}").start()


def cancel(request_id: str) -> bool:
    if request_id not in _CANCEL:
        return False
    _CANCEL[request_id].set()
    return True


def clear(request_id: str) -> None:
    _CANCEL.pop(request_id, None)
    scope = _SCOPES.pop(request_id, None)
    if scope is not None:
        scope._discard(request_id)
    updated = _UPDATED.pop(request_id, None)
    if updated is not None:
        updated.set()


def notify(request_id: str) -> None:
    """Wake the local consumer after a stream snapshot has been persisted."""
    updated = _UPDATED.get(request_id)
    if updated is not None:
        updated.set()


def wait_for_update(request_id: str, timeout: float = 0.25) -> None:
    """Wait for content/completion; the timeout also discovers external cancellation.

    The reader fetches its snapshot *after* this wait, so coalescing signals or
    a write racing with clear cannot hide any already-persisted content.
    """
    updated = _UPDATED.get(request_id)
    if updated is not None:
        updated.wait(timeout)
        updated.clear()


def live(request_ids) -> set[str]:
    """Which of these requests still have a stream thread in this process."""
    return {request_id for request_id in request_ids if request_id in _CANCEL}


def all_live() -> set[str]:
    """Every request with a stream thread in this process, whatever its stored status."""
    return set(_CANCEL)
