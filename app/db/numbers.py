"""The numbers of chats, messages and projects. Each is given once.

By itself SQLite gives the number of a deleted newest row to the next one. Much is filed under
these numbers and outlives the row: what an agent did, a workflow's runs, what a memory came from,
what may be sent out, which memories count in a project only. A new chat with an old number would
take all of that for its own.
"""

from __future__ import annotations

import contextlib
import sqlite3

from sqlalchemy import Column as C
from sqlalchemy import Integer, String, Table, event

from app.db.base import Base

GIVEN = Table(
    "given_numbers",
    Base.metadata,
    C("name", String(40), primary_key=True),
    C("last", Integer, nullable=False),
)

#: Where numbers of deleted rows may still stand, from before they were kept here.
_LEFT_UNDER = {
    "chats": (
        ("workspace_agent_sessions", "chat_id"),
        ("workflow_runs", "chat_id"),
        ("chat_events", "chat_id"),
        ("memory_sources", "conversation_id"),
    ),
    "chat_messages": (
        ("workspace_agent_sessions", "anchor_message_id"),
        ("chat_events", "message_id"),
        ("memory_sources", "message_id"),
    ),
    "projects": (
        ("workspace_agent_sessions", "project_id"),
        ("memory_records", "scope_project_id"),
    ),
}


def next_number(conn: sqlite3.Connection, table: str) -> int:
    """A number for a new row of ``table``, taken in the transaction that writes the row."""

    if table not in _LEFT_UNDER:
        raise ValueError(f"The numbers of {table} are not kept.")
    try:
        known = _last(conn, table)
    except sqlite3.OperationalError:  # no such table: a database that was made without it
        conn.execute(
            "CREATE TABLE IF NOT EXISTS given_numbers (name VARCHAR(40) NOT NULL PRIMARY KEY,"
            " last INTEGER NOT NULL)"
        )
        known = None
    least = _left_behind(conn, table) if known is None else known
    in_use = f"COALESCE((SELECT MAX(id) FROM {table}), 0)"
    conn.execute(
        f"INSERT INTO given_numbers (name, last) VALUES (?, 1 + MAX(?, {in_use}))"
        f" ON CONFLICT (name) DO UPDATE SET last = 1 + MAX(last, {in_use})",
        (table, least),
    )
    return _last(conn, table) or 1


def _last(conn: sqlite3.Connection, table: str) -> int | None:
    row = conn.execute("SELECT last FROM given_numbers WHERE name = ?", (table,)).fetchone()
    return int(row[0]) if row is not None else None


def _left_behind(conn: sqlite3.Connection, table: str) -> int:
    highest = 0
    for other, column in _LEFT_UNDER[table]:
        with contextlib.suppress(sqlite3.OperationalError):  # not made yet
            row = conn.execute(
                f"SELECT MAX(CAST({column} AS INTEGER)) FROM {other}"
                f" WHERE {column} NOT GLOB '*[^0-9]*' AND LENGTH({column}) BETWEEN 1 AND 15"
            ).fetchone()
            highest = max(highest, int(row[0] or 0))
    return highest


def given_once(model) -> None:
    """Number the rows of ``model`` with ``next_number``."""

    @event.listens_for(model, "before_insert")
    def number(_mapper, connection, row) -> None:
        if row.id is None and connection.dialect.name == "sqlite":
            row.id = next_number(connection.connection.driver_connection, model.__tablename__)
