"""Messages a person has already written while a chat is still working on the one before.

They stand in the profile's database, so they survive a reload, a closed window and a
restart. One leaves the list only when something has taken it: a turn that was started with
it, or a run of Neo's own that read it before its next step (``into``). Whatever goes wrong
before that, the person's words are still here.

Which chat goes on, and when, is decided in ``app.api.routes.waiting``.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings

#: Beside what a send carries, for one that goes out at a time of its own.
AFTER = "not_before"

#: More than anybody types ahead, and few enough for a page to show.
MOST = 50

_TABLES = (
    "CREATE TABLE IF NOT EXISTS chat_waiting ("
    " id TEXT PRIMARY KEY,"
    " chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,"
    " position INTEGER NOT NULL, message_json TEXT NOT NULL,"
    # The run of Neo's own that is to read it before its next step.
    " into_session TEXT,"
    # Why it could not be sent, in words for the person.
    " problem TEXT, created_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS ix_chat_waiting_chat ON chat_waiting(chat_id, position)",
    # After a turn that was stopped or failed, a chat goes on only when the person says so.
    # Kept is the turn they said it about, so a later one that fails holds the list again.
    "CREATE TABLE IF NOT EXISTS chat_waiting_goes_on ("
    " chat_id INTEGER PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,"
    " after_turn TEXT NOT NULL)",
)


class TooMany(ValueError):
    """The list of this chat is full."""


@dataclass(frozen=True)
class Waiting:
    id: str
    chat_id: int
    #: What a send of its own would have carried (``ChatSendRequest``).
    message: dict[str, Any]
    into_session: str | None
    problem: str | None
    created_at: str

    @property
    def prompt(self) -> str:
        return str(self.message.get("prompt") or "")

    @property
    def after(self) -> float:
        """Not before this moment, in epoch seconds; 0 as soon as its turn comes."""

        return float(self.message.get(AFTER) or 0)


def _connect() -> sqlite3.Connection:
    url = get_settings().database_url
    path = url.replace("sqlite:///", "", 1) if url.startswith("sqlite:///") else "neo_memory.db"
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        # Words that were taken back or sent are not left behind in the file.
        conn.execute("PRAGMA secure_delete=ON")
    except BaseException:
        conn.close()
        raise
    conn.row_factory = sqlite3.Row
    return conn


def initialize_waiting_tables() -> None:
    conn = _connect()
    try:
        with conn:
            for statement in _TABLES:
                conn.execute(statement)
    finally:
        conn.close()


@contextmanager
def _writing() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        for statement in _TABLES:
            conn.execute(statement)
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def _rows(sql: str, values: tuple = ()) -> list[sqlite3.Row]:
    """What the database says; nothing when it, or the table, is not there."""

    try:
        conn = _connect()
    except sqlite3.OperationalError:
        return []
    try:
        return conn.execute(sql, values).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _read(row: sqlite3.Row) -> Waiting:
    return Waiting(
        id=str(row["id"]), chat_id=int(row["chat_id"]), message=json.loads(row["message_json"]),
        into_session=row["into_session"], problem=row["problem"], created_at=row["created_at"],
    )


def add(chat_id: int, message: dict[str, Any], *, key: str | None = None) -> str:
    """Put a message at the end of the chat's list. The same ``key`` is only taken once."""

    identifier = key or uuid.uuid4().hex
    with _writing() as conn:
        if conn.execute("SELECT 1 FROM chat_waiting WHERE id = ?", (identifier,)).fetchone():
            return identifier
        many, last = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(position), 0) FROM chat_waiting WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if many >= MOST:
            raise TooMany(f"{MOST} messages are waiting here already. Let some go out first.")
        conn.execute(
            "INSERT INTO chat_waiting (id, chat_id, position, message_json, created_at)"
            " VALUES (?,?,?,?,?)",
            (identifier, chat_id, last + 1, json.dumps(message),
             datetime.now(UTC).isoformat()),
        )
    return identifier


def in_chat(chat_id: int) -> list[Waiting]:
    return [_read(row) for row in _rows(
        "SELECT * FROM chat_waiting WHERE chat_id = ? ORDER BY position, rowid", (chat_id,)
    )]


def find(identifier: str) -> Waiting | None:
    rows = _rows("SELECT * FROM chat_waiting WHERE id = ?", (identifier,))
    return _read(rows[0]) if rows else None


def chats() -> list[int]:
    """The chats with something waiting, the one that has waited longest first."""

    return [int(row["chat_id"]) for row in _rows(
        "SELECT chat_id, MIN(created_at) AS since FROM chat_waiting"
        " GROUP BY chat_id ORDER BY since"
    )]


def due(now: float) -> bool:
    """Whether a message with a time of its own has reached it."""

    rows = _rows("SELECT * FROM chat_waiting WHERE message_json LIKE ?", (f'%"{AFTER}":%',))
    return any(0 < _read(row).after <= now for row in rows)


def at_once(identifier: str) -> None:
    """Its time does not count any more."""

    with _writing() as conn:
        row = conn.execute(
            "SELECT message_json FROM chat_waiting WHERE id = ?", (identifier,)
        ).fetchone()
        if row is not None:
            message = {k: v for k, v in json.loads(row["message_json"]).items() if k != AFTER}
            conn.execute(
                "UPDATE chat_waiting SET message_json = ?, problem = NULL WHERE id = ?",
                (json.dumps(message), identifier),
            )


def change(identifier: str, prompt: str) -> bool:
    """New words for a waiting message. What was wrong with the old ones is forgotten."""

    with _writing() as conn:
        row = conn.execute(
            "SELECT message_json FROM chat_waiting WHERE id = ?", (identifier,)
        ).fetchone()
        if row is None:
            return False
        message = {**json.loads(row["message_json"]), "prompt": prompt}
        conn.execute(
            "UPDATE chat_waiting SET message_json = ?, problem = NULL WHERE id = ?",
            (json.dumps(message), identifier),
        )
    return True


def remove(identifier: str) -> bool:
    with _writing() as conn:
        return conn.execute(
            "DELETE FROM chat_waiting WHERE id = ?", (identifier,)
        ).rowcount > 0


def note_problem(identifier: str, problem: str | None) -> None:
    with _writing() as conn:
        conn.execute(
            "UPDATE chat_waiting SET problem = ? WHERE id = ?", (problem, identifier)
        )


def reorder(chat_id: int, identifiers: list[str]) -> None:
    """The order the person gave. A message they did not name keeps its place after those."""

    with _writing() as conn:
        now = [row["id"] for row in conn.execute(
            "SELECT id FROM chat_waiting WHERE chat_id = ? ORDER BY position, rowid", (chat_id,)
        )]
        named = [one for one in dict.fromkeys(identifiers) if one in now]
        for position, one in enumerate(named + [one for one in now if one not in named], 1):
            conn.execute("UPDATE chat_waiting SET position = ? WHERE id = ?", (position, one))


def hand_to(identifier: str, session_id: str) -> bool:
    """Let a run of Neo's own read this message before its next step."""

    with _writing() as conn:
        return conn.execute(
            "UPDATE chat_waiting SET into_session = ?, problem = NULL WHERE id = ?",
            (session_id, identifier),
        ).rowcount > 0


def meant_for(session_id: str) -> list[Waiting]:
    return [_read(row) for row in _rows(
        "SELECT * FROM chat_waiting WHERE into_session = ? ORDER BY position, rowid",
        (session_id,),
    )]


def goes_on_after(chat_id: int) -> str | None:
    rows = _rows("SELECT after_turn FROM chat_waiting_goes_on WHERE chat_id = ?", (chat_id,))
    return str(rows[0]["after_turn"]) if rows else None


def go_on(chat_id: int, after_turn: str) -> None:
    with _writing() as conn:
        conn.execute(
            "INSERT INTO chat_waiting_goes_on (chat_id, after_turn) VALUES (?, ?)"
            " ON CONFLICT(chat_id) DO UPDATE SET after_turn = excluded.after_turn",
            (chat_id, after_turn),
        )


def last_turn(chat_id: int) -> tuple[str, str] | None:
    """``(id, status)`` of the newest turn of a chat, of whichever kind."""

    found = []
    for table in ("chat_generations", "workspace_agent_sessions"):
        for row in _rows(
            f"SELECT id, status, created_at FROM {table}"
            " WHERE chat_id = ? ORDER BY rowid DESC LIMIT 1", (chat_id,)
        ):
            began = datetime.fromisoformat(str(row["created_at"]))
            began = began if began.tzinfo else began.replace(tzinfo=UTC)
            found.append((began, str(row["id"]), str(row["status"])))
    if not found:
        return None
    _began, identifier, status = max(found)
    return identifier, status


def works_in(chat_id: int) -> bool:
    """Whether a workflow is on its way in this chat. Its steps are not to be mixed up."""

    return bool(_rows(
        "SELECT 1 FROM workflow_runs WHERE chat_id = ? AND status IN ('running', 'waiting')",
        (chat_id,),
    ))


__all__ = [
    "MOST", "TooMany", "Waiting", "add", "change", "chats", "find", "go_on", "goes_on_after",
    "hand_to", "in_chat", "initialize_waiting_tables", "last_turn", "meant_for", "note_problem",
    "remove", "reorder", "works_in",
]
