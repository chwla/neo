"""The live log for one chat, tailed as NDJSON.

A unified thread mixes two kinds of turn -- a plain reply produced by the chat
generation worker, and an agent run produced by ``agent_core.loop`` -- and the
browser needs one cursor over both.  Both producers append here, so a single
reconnecting reader replaces the old 250ms generation poll and the per-session
event tail.

The vocabulary is ``agent_core.events`` verbatim.  That module already kept the
chat kinds (``chunk``, ``thinking``, ``run.status``) so the renderers could be
shared; using one set of names in one log is the rest of that idea.

The table itself is declared by the ``ChatEvent`` ORM model so ``create_all``
builds it, but access is raw ``sqlite3`` in the convention of Neo's service
stores: the writers are worker threads, and one connection per call keeps them
free of a request-scoped session.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from app.core.config import active_profile_storage_dir, get_settings
from app.services.memory import copies


def _db_path() -> str:
    url = get_settings().database_url
    return url.replace("sqlite:///", "", 1) if url.startswith("sqlite:///") else "neo_memory.db"


def _connect(*, check_same_thread: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=30, check_same_thread=check_same_thread)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException:
        # Left open, it would keep the file in use, and on Windows a file in use
        # cannot be deleted.
        conn.close()
        raise
    conn.row_factory = sqlite3.Row
    return conn


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _loads(raw: Any, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


#: Woken whenever this process appends an event, so a tail in the same process
#: hears about it at once instead of on its next poll. Writers in another
#: process are still found by the poll, which stays as the fallback.
_NEW_EVENTS = threading.Condition()
_EVENT_COUNTER = 0


def event_counter() -> int:
    """How many events this process has appended; read before polling."""

    with _NEW_EVENTS:
        return _EVENT_COUNTER


def wait_for_events(seen: int, timeout: float) -> int:
    """Wait until an event is appended after ``seen`` was read, or ``timeout``.

    Returns the counter to pass next time. Reading the counter *before* polling
    and waiting only if it has not moved means an event appended between the
    poll and the wait is never slept through.
    """

    with _NEW_EVENTS:
        if _EVENT_COUNTER == seen:
            _NEW_EVENTS.wait(timeout)
        return _EVENT_COUNTER


#: The log is also how a reply reaches the browser. What an event said and its row does not
#: hold, for the readers in this process: far more than a page that is reopened replays.
_SAID = copies.Originals(12_000)
#: What an event says of the conversation, as opposed to how the turn is going.
_TEXT_KEYS = ("content", "objective", "reply", "thinking")


def _announce_event() -> None:
    global _EVENT_COUNTER
    with _NEW_EVENTS:
        _EVENT_COUNTER += 1
        _NEW_EVENTS.notify_all()


#: What happened outside every chat, such as a research run that ended. It is only passed on to
#: the pages that are open: what happened is kept where it belongs, not here.
_NEWS: deque[tuple[int, float, str, dict]] = deque(maxlen=50)
_NEWS_IDS = itertools.count(1)
#: A page that is just reconnecting still hears what was said in between.
_NEWS_SECONDS = 5.0


def tell(event_type: str, payload: dict) -> None:
    """Pass something on to the open pages of the profile this runs in."""

    number = next(_NEWS_IDS)
    event = {"type": event_type, "id": f"news-{number}", "created_at": _now_iso(), **payload}
    with _NEW_EVENTS:
        _NEWS.append((number, time.monotonic(), active_profile_storage_dir.get() or "", event))
    _announce_event()


def news_start() -> int:
    """Where a new reader begins: after everything that is no news any more."""

    now = time.monotonic()
    with _NEW_EVENTS:
        return max((number for number, at, _, _ in _NEWS if now - at > _NEWS_SECONDS), default=0)


def news_after(number: int, storage: str | None) -> tuple[list[dict], int]:
    with _NEW_EVENTS:
        later = [item for item in _NEWS if item[0] > number]
    mine = [event for _, _, whose, event in later if whose == (storage or "")]
    return mine, later[-1][0] if later else number


def append(
    chat_id: int,
    event_type: str,
    payload: dict | None = None,
    *,
    message_id: int | None = None,
    generation_id: str | None = None,
    agent_session_id: str | None = None,
) -> int:
    """Append one event and return its sequence number.

    What a reply says is kept by its message (and, while it is written, by its generation
    row); here it only passes through, so the row does not hold it. A password typed into a
    chat cannot stay behind in the log, recognised or not. An agent run has no such row:
    its events are stored without the credentials found in them (``memory.copies``).

    A failure here must never take a turn down with it: the log is how the
    browser watches a run, not where the run's own state lives.  The generation
    row and the session row remain the durable record, so a lost event costs a
    reader one refresh rather than the work itself.
    """

    said = payload or {}
    if generation_id and not agent_session_id:
        kept = _without_text(said)
    else:
        kept = copies.data(said)
    try:
        conn = _connect()
    except sqlite3.Error:
        return 0
    created_at = _now_iso()
    try:
        cursor = conn.execute(
            "INSERT INTO chat_events"
            " (chat_id, generation_id, agent_session_id, message_id, event_type,"
            "  payload_json, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                int(chat_id),
                generation_id,
                agent_session_id,
                message_id,
                event_type,
                json.dumps(kept, default=str),
                created_at,
            ),
        )
        seq = int(cursor.lastrowid or 0)
        if kept != said:
            # Before the commit: a reader never finds the event without what it said.
            _SAID.note((seq, created_at), json.loads(json.dumps(said, default=str)))
        conn.commit()
        _announce_event()
        return seq
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def forget_original(seq: int, created_at: str) -> None:
    """The stored event was emptied, so what it said before is not kept in memory either."""

    _SAID.forget((seq, created_at))


def _without_text(payload: dict) -> dict:
    return copies.data({
        key: "" if key in _TEXT_KEYS and isinstance(value, str) else value
        for key, value in payload.items()
    })


def _project(row: sqlite3.Row) -> dict:
    """One row as the envelope the browser reads.

    The payload is flattened onto the envelope exactly as
    ``agent_core.store.list_events`` does it, so one frontend reducer reads both
    logs without knowing which produced a record.

    ``chat_id`` is on the envelope because the profile-wide tail interleaves
    every conversation onto one connection and the reader routes by it.  A
    single-chat reader simply ignores a field whose value it already knows.
    """

    return {
        "seq": row["seq"],
        "chat_id": row["chat_id"],
        "type": row["event_type"],
        "created_at": row["created_at"],
        "message_id": row["message_id"],
        "generation_id": row["generation_id"],
        "agent_session_id": row["agent_session_id"],
        **(_SAID.get((row["seq"], row["created_at"])) or _loads(row["payload_json"], {})),
    }


def list_events(chat_id: int, after: int = 0, limit: int = 500) -> list[dict]:
    """Events after ``after``, oldest first."""

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM chat_events WHERE chat_id = ? AND seq > ? ORDER BY seq LIMIT ?",
            (int(chat_id), after, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        # A profile database that predates the unified thread has no table yet;
        # it gains one on the next startup rather than failing the read.
        return []
    finally:
        conn.close()
    return [_project(row) for row in rows]


def list_all_events(after: int = 0, limit: int = 500) -> list[dict]:
    """Every chat's events after ``after``, oldest first.

    ``seq`` is the table's ``INTEGER PRIMARY KEY``, so it is monotonic across the
    whole profile rather than per chat.  That is what lets one connection carry
    every conversation under one cursor: a reader watching four chats at once
    holds one tail instead of four, which matters because each tail otherwise
    pins one of the server's forty threadpool slots for its whole life.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM chat_events WHERE seq > ? ORDER BY seq LIMIT ?",
            (after, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [_project(row) for row in rows]


@contextmanager
def event_reader():
    """Reuse one connection while tailing a profile's log.

    Starlette may advance the same sync generator on different worker threads;
    it never advances it concurrently. Each SELECT is fully consumed before
    yielding, so no read transaction prevents WAL checkpoints between polls.
    The path is captured on entry and cannot follow a later profile switch.
    """
    conn = _connect(check_same_thread=False)
    try:

        def read(after: int = 0, limit: int = 500) -> list[dict]:
            try:
                rows = conn.execute(
                    "SELECT * FROM chat_events WHERE seq > ? ORDER BY seq LIMIT ?",
                    (after, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
            return [_project(row) for row in rows]

        yield read
    finally:
        conn.close()


def first_seq_for(
    chat_id: int,
    *,
    generation_id: str | None = None,
    agent_session_id: str | None = None,
) -> int:
    """The first sequence number belonging to one turn, or 0 when it has none."""

    if generation_id:
        column, value = "generation_id", generation_id
    elif agent_session_id:
        column, value = "agent_session_id", agent_session_id
    else:
        return 0
    conn = _connect()
    try:
        row = conn.execute(
            f"SELECT COALESCE(MIN(seq), 0) AS seq FROM chat_events"
            f" WHERE chat_id = ? AND {column} = ?",
            (int(chat_id), value),
        ).fetchone()
        return int(row["seq"]) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def latest_seq(chat_id: int) -> int:
    """The newest sequence number in a chat, or 0 when it has no events."""

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS seq FROM chat_events WHERE chat_id = ?",
            (int(chat_id),),
        ).fetchone()
        return int(row["seq"]) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def latest_seq_all() -> int:
    """The newest sequence number anywhere in the profile, or 0 when empty."""

    conn = _connect()
    try:
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS seq FROM chat_events").fetchone()
        return int(row["seq"]) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def active_turns() -> dict[int, str]:
    """The status of each chat's unfinished plain generation.

    The generation half of what :func:`has_active_turn` asks per chat, shaped
    like ``agent_core.store.active_status_by_chat`` so the sidebar can merge the
    two without either side knowing about the other.  A chat with more than one
    unfinished row reports the oldest, which is the one a queue drains first.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT chat_id, status FROM chat_generations"
            " WHERE status IN ('queued', 'running') ORDER BY created_at DESC"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {int(row["chat_id"]): str(row["status"]) for row in rows}


def any_active_turn() -> bool:
    """Whether any chat in the profile is still working.

    What closes the profile-wide tail.  It deliberately does not close when one
    chat reaches a terminal event, because the point of that tail is the chats
    that are still going.
    """

    conn = _connect()
    try:
        generation = conn.execute(
            "SELECT 1 FROM chat_generations WHERE status IN ('queued', 'running') LIMIT 1"
        ).fetchone()
        if generation:
            conn.close()
            return True
    except sqlite3.OperationalError:
        pass
    try:
        session = conn.execute(
            "SELECT 1 FROM workspace_agent_sessions"
            " WHERE status IN ('queued', 'running', 'waiting_approval') LIMIT 1"
        ).fetchone()
        return bool(session)
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


#: A runaway guard on how far a fresh reader is rewound.  Nothing should ever
#: hit it: it exists for the row that says ``running`` because a process was
#: killed between heartbeats and boot recovery has not yet failed it, which
#: would otherwise rewind every new connection to the dawn of the profile.
MAX_REPLAY_EVENTS = 2000


def first_seq_of_active_turns() -> int:
    """The earliest sequence number belonging to a turn still producing, else 0.

    Where a reader with no cursor of its own starts.  Rewinding to the beginning
    of everything still running is what rebuilds the narration of a chat that was
    generating while nobody was watching -- the profile-wide twin of what
    ``_stream_cursor`` does for one chat.

    ``waiting_approval`` is excluded, and that exclusion is load-bearing.  A run
    parked on a person is not narrating anything; it can sit for days, and a real
    profile here held one from nine days earlier whose first event was the sixth
    in the log.  Including it rewound every fresh connection over the entire
    history to replay a run that had produced nothing since.  A paused run is
    rebuilt when its chat is opened, from the session payload ``mergeLiveRun``
    already merges -- not from the live tail, whose job is what is happening now.
    The per-chat ``_stream_cursor`` still rewinds to it, because opening that
    chat is a request for exactly that run.
    """

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT MIN(seq) AS seq FROM chat_events WHERE generation_id IN"
            " (SELECT id FROM chat_generations WHERE status IN ('queued', 'running'))"
        ).fetchone()
        generation_seq = int(row["seq"]) if row and row["seq"] is not None else 0
    except sqlite3.OperationalError:
        generation_seq = 0
    try:
        row = conn.execute(
            "SELECT MIN(seq) AS seq FROM chat_events WHERE agent_session_id IN"
            " (SELECT id FROM workspace_agent_sessions"
            "  WHERE status IN ('queued', 'running'))"
        ).fetchone()
        session_seq = int(row["seq"]) if row and row["seq"] is not None else 0
    except sqlite3.OperationalError:
        session_seq = 0
    finally:
        conn.close()
    candidates = [seq for seq in (generation_seq, session_seq) if seq]
    return min(candidates) if candidates else 0


def live_stream_start() -> int:
    """The ``after`` value a reader with no cursor of its own should begin at.

    The profile-wide generalisation of ``_stream_cursor``: rewind to just before
    the first event of everything still in flight, so a browser that reloads
    rebuilds the narration of every chat that was generating while nobody was
    watching, and replays nothing else.  A settled thread is fully described by
    its message rows, so starting at the end of the log is the right answer for
    one.
    """

    latest = latest_seq_all()
    first = first_seq_of_active_turns()
    if not first:
        return latest
    return max(first - 1, latest - MAX_REPLAY_EVENTS)


def _parse_heartbeat(raw: Any) -> datetime | None:
    """Read a heartbeat however its writer stored it.

    SQLAlchemy writes these as ``2026-08-02 12:15:42.971635`` -- space-separated
    and naive -- while this module's own timestamps are ISO with an offset.
    ``fromisoformat`` accepts both, which is why the comparison is done on
    datetimes here rather than on the strings in SQL, where the two formats do
    not order against each other at all.
    """

    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def running_turn_ids() -> tuple[dict[str, datetime | None], dict[str, datetime | None]]:
    """Running turns and their last heartbeat, as ``(generations, sessions)``.

    The heartbeat comes back with the id because whether a lease has gone stale
    is the caller's policy, not this module's -- and a row that says ``running``
    because its worker was killed must stop holding a slot, or three such rows
    would wedge a profile until someone happened to open each of those chats.

    ``waiting_approval`` is deliberately excluded: a run stopped on a person is
    not using the model, and holding a slot open for however long someone takes
    to read a diff would let three paused runs deadlock the whole profile.
    """

    conn = _connect()
    try:
        generations = {
            str(row["id"]): _parse_heartbeat(row["heartbeat_at"])
            for row in conn.execute(
                "SELECT id, heartbeat_at FROM chat_generations WHERE status = 'running'"
            ).fetchall()
        }
    except sqlite3.OperationalError:
        generations = {}
    try:
        sessions = {
            str(row["id"]): _parse_heartbeat(row["heartbeat_at"])
            for row in conn.execute(
                "SELECT id, heartbeat_at FROM workspace_agent_sessions WHERE status = 'running'"
            ).fetchall()
        }
    except sqlite3.OperationalError:
        sessions = {}
    finally:
        conn.close()
    return generations, sessions


def release_replies() -> int:
    """Let go of every reply a process that is gone was writing, so it is taken up at once.

    Only for start-up, when this process holds the data directory's lock and has started no
    reply yet: whatever says ``running`` then has nobody working on it. Without this a reply
    cut off by a crash would wait for its lease to run out, which takes minutes.
    """

    conn = _connect()
    try:
        with conn:
            return conn.execute(
                "UPDATE chat_generations SET heartbeat_at = NULL WHERE status = 'running'"
            ).rowcount
    except sqlite3.OperationalError:  # no chat has been answered in this database yet
        return 0
    finally:
        conn.close()


def queued_generations(limit: int) -> list[tuple[str, int]]:
    """``(generation_id, chat_id)`` for waiting plain turns, oldest first.

    Oldest first because FIFO is the only order a user can predict, and the
    composer told them their turn was accepted the moment it was written.
    """

    if limit <= 0:
        return []
    try:
        conn = _connect()
    except sqlite3.OperationalError:
        # The profile's database is gone (deleted while a stream still polls it):
        # nothing is queued there any more.
        return []
    try:
        rows = conn.execute(
            "SELECT id, chat_id FROM chat_generations WHERE status = 'queued'"
            " ORDER BY created_at, rowid LIMIT ?",
            (int(limit),),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [(str(row["id"]), int(row["chat_id"])) for row in rows]


def queued_agent_sessions(limit: int) -> list[tuple[str, int]]:
    """``(session_id, chat_id)`` for waiting agent turns, oldest first."""

    if limit <= 0:
        return []
    try:
        conn = _connect()
    except sqlite3.OperationalError:
        return []
    try:
        rows = conn.execute(
            "SELECT id, chat_id FROM workspace_agent_sessions"
            " WHERE status = 'queued' AND chat_id IS NOT NULL"
            " ORDER BY created_at, rowid LIMIT ?",
            (int(limit),),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [(str(row["id"]), int(row["chat_id"])) for row in rows]


def has_active_turn(chat_id: int) -> bool:
    """Whether anything is still working in this chat.

    A tail closes when the answer is "no": unlike a run, a chat has no terminal
    state of its own, so "nothing is generating" is what stands in for one.

    Both tables are read directly rather than through their own layers because
    the caller is a streaming generator -- holding a request-scoped ORM session
    open for the life of a tail is the cost this avoids.
    """

    conn = _connect()
    try:
        for unfinished in (
            "SELECT 1 FROM chat_generations WHERE chat_id = ?"
            " AND status IN ('queued', 'running') LIMIT 1",
            "SELECT 1 FROM workspace_agent_sessions WHERE chat_id = ?"
            " AND status IN ('queued', 'running', 'waiting_approval') LIMIT 1",
        ):
            try:
                if conn.execute(unfinished, (int(chat_id),)).fetchone():
                    return True
            except sqlite3.OperationalError:
                continue  # a profile that never had one of the two
        return False
    finally:
        conn.close()


def cancel_active_generations() -> list[str]:
    """Stop every queued or running plain turn in this profile, returning their ids.

    The same row flip as the Stop button, for a profile that is being deleted: a
    worker gives up at its next leased write. One write transaction, so the ids
    returned are exactly the rows this cancelled.
    """

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM chat_generations WHERE status IN ('queued', 'running')"
            ).fetchall()
        ]
        conn.execute(
            "UPDATE chat_generations SET status = 'cancelled', status_detail = 'Stopped',"
            " completed_at = CURRENT_TIMESTAMP WHERE status IN ('queued', 'running')"
        )
        conn.commit()
    except sqlite3.OperationalError:
        # A profile database without the table has nothing to stop.
        conn.rollback()
        return []
    finally:
        conn.close()
    return ids


def existing_generation_ids(ids) -> list[str]:
    """Which of these generation ids are rows in this profile's database."""
    wanted = [str(item) for item in ids]
    if not wanted:
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT id FROM chat_generations WHERE id IN ({','.join('?' * len(wanted))})", wanted
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [str(row["id"]) for row in rows]


__all__ = [
    "active_turns",
    "any_active_turn",
    "append",
    "cancel_active_generations",
    "existing_generation_ids",
    "first_seq_for",
    "first_seq_of_active_turns",
    "has_active_turn",
    "latest_seq",
    "latest_seq_all",
    "list_all_events",
    "list_events",
    "live_stream_start",
    "queued_agent_sessions",
    "queued_generations",
    "running_turn_ids",
]
