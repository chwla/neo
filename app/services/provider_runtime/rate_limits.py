"""How many model requests Neo may send, and how fast.

Hosted providers get ``decision``: requests and tokens per minute, requests per day.
Those protect an account and a bill. A model on this computer has neither, and the same
limits stopped ordinary long conversations on it, so it gets ``LocalGuard`` instead:
only what protects the computer from a loop that has run away.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

DEFAULT_RPM = 60
DEFAULT_TPM = 100_000
DEFAULT_DAILY = 10_000

#: Requests one local engine may have running or queued at once. Each holds a thread and
#: a connection while it waits its turn; nothing in Neo comes near this many.
LOCAL_MAX_IN_FLIGHT = 64
#: Requests a minute on one local route. A model call takes longer than 60 ms, and an
#: engine answers one at a time, so only calls that fail at once can come this fast.
LOCAL_RUNAWAY_PER_MINUTE = 1000


class LocalGuard:
    """Stops runaway request loops on engines that run on this computer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}
        self._recent: dict[tuple[str, str], deque[float]] = {}

    @contextmanager
    def request(self, engine: str, route_name: str) -> Iterator[str | None]:
        """Hold a place for one request; yields why it must not run, or None."""

        now = time.monotonic()
        with self._lock:
            recent = self._recent.setdefault((engine, route_name), deque())
            while recent and now - recent[0] >= 60:
                recent.popleft()
            refused = None
            if self._running.get(engine, 0) >= LOCAL_MAX_IN_FLIGHT:
                refused = "too many requests are already waiting for the model on this computer"
            elif len(recent) >= LOCAL_RUNAWAY_PER_MINUTE:
                refused = "requests to the model on this computer are repeating too fast"
            else:
                recent.append(now)
                self._running[engine] = self._running.get(engine, 0) + 1
        try:
            yield refused
        finally:
            if refused is None:
                with self._lock:
                    remaining = self._running.get(engine, 1) - 1
                    if remaining > 0:
                        self._running[engine] = remaining
                    else:
                        self._running.pop(engine, None)

    def reset(self) -> None:
        """Tests only."""

        with self._lock:
            self._running.clear()
            self._recent.clear()


local_guard = LocalGuard()


def window_key(seconds: int, now: datetime | None = None) -> str:
    """The start of the fixed window ``now`` falls in, as an ISO timestamp.

    ``now`` exists so callers -- tests especially -- can evaluate a window
    without waiting for the clock. Production callers pass nothing and get the
    current window.
    """
    moment = int((now or datetime.now(UTC)).timestamp())
    return datetime.fromtimestamp(moment - moment % seconds, UTC).isoformat()


def _totals(records: list[dict], seconds: int, start: str) -> tuple[int, int]:
    """Requests and tokens recorded in exactly one window.

    Summed rather than picked: ``record_rate`` upserts with a SELECT followed
    by an INSERT and no unique constraint, so two concurrent writers can each
    miss and each insert a row for the same window. Adding them together keeps
    the count right when that happens, and makes the result independent of the
    order the rows come back in.
    """
    requests = tokens = 0
    for row in records:
        if row.get("window_seconds") == seconds and row.get("window_start") == start:
            requests += row.get("request_count") or 0
            tokens += row.get("token_count") or 0
    return requests, tokens


def seconds_left(seconds: int = 60, now: datetime | None = None) -> int:
    """How long the window ``now`` falls in still lasts."""

    return seconds - int((now or datetime.now(UTC)).timestamp()) % seconds


def decision(
    records: list[dict], route_name: str, tokens: int, now: datetime | None = None
) -> dict:
    """Whether this request fits the route's budget for the window it lands in.

    ``records`` is every rate row stored for the route, across every window
    ever recorded -- nothing prunes them. So the window each limit applies to
    has to be selected here by its start key. Matching on
    ``window_seconds`` alone took whichever row the database happened to
    return first, which meant an expired window that had once hit the cap
    could block an empty current window indefinitely, and a real burst in the
    current window could go unenforced. Selecting by window start makes an
    expired window simply stop matching, so a new window naturally starts from
    zero.

    A request that is larger than a minute's tokens on its own goes when nothing else was
    sent in that minute. It would never fit otherwise, and a long chat could not go on.
    """
    minute_start = window_key(60, now)
    day_start = window_key(86400, now)
    minute_requests, minute_tokens = _totals(records, 60, minute_start)
    daily_requests, _ = _totals(records, 86400, day_start)
    day_is_full = daily_requests >= DEFAULT_DAILY
    blocked = day_is_full or minute_requests >= DEFAULT_RPM or (
        minute_tokens > 0 and minute_tokens + tokens > DEFAULT_TPM
    )
    return {
        "allowed": not blocked,
        "reason": "soft route limit exceeded" if blocked else None,
        "window": "day" if day_is_full else "minute",
        "reset_estimate_seconds": seconds_left(86400 if day_is_full else 60, now) if blocked else 0,
        "route_name": route_name,
    }
