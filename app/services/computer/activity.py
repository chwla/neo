"""What Neo did in the person's apps: a list to look at, and to delete.

The steps are part of the tasks they belong to (``agent_core/store.py``), and of the live log of
the chat. Deleting takes what an app showed and what was typed out of all of these places. That
there was a step stays, so that a chat does not lose its order, and so does Neo's own answer in
the chat, which goes with the chat.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from app.services import chat_events
from app.services.agent_core import store
from app.services.agent_core.types import TERMINAL_STATUSES
from app.services.computer import choices

_LOG = logging.getLogger("neo.computer.activity")

GONE = "Deleted"
_OURS = "computer\\_%"
_LONGEST = 160
_ENDED = tuple(sorted(TERMINAL_STATUSES))
_IN_ENDED = ",".join("?" for _ in _ENDED)


@contextmanager
def _open() -> Iterator[sqlite3.Connection]:
    conn = store._connect()
    try:
        yield conn
    finally:
        conn.close()


def _loads(raw: str | None) -> dict[str, Any]:
    try:
        found = json.loads(raw or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def listed(limit: int = 30, before: str = "") -> dict[str, Any]:
    """The tasks that used an app, the latest first, each with its steps in words."""

    with _open() as conn:
        rows = conn.execute(
            f"""SELECT s.id, s.chat_id, s.objective, s.status, s.executor,
                       MIN(t.created_at) AS began
                FROM workspace_agent_tool_calls t JOIN workspace_agent_sessions s
                  ON s.id = t.session_id
                WHERE t.tool_name LIKE '{_OURS}' ESCAPE '\\'
                  AND COALESCE(t.arguments_json, '') != ''
                GROUP BY s.id HAVING ? = '' OR MIN(t.created_at) < ?
                ORDER BY began DESC LIMIT ?""",
            (before, before, limit + 1),
        ).fetchall()
        tasks = [_task(conn, row) for row in rows[:limit]]
    return {"tasks": tasks, "more": len(rows) > limit}


def _task(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    said = {}
    for event in conn.execute(
        "SELECT payload_json FROM workspace_agent_events WHERE session_id = ?"
        " AND event_type = 'tool.call' ORDER BY seq", (row["id"],),
    ):
        told = _loads(event["payload_json"])
        said[told.get("call_id")] = str(told.get("summary") or "")
    steps = [
        {"at": call["created_at"], "ok": call["status"] == "ok",
         "what": (said.get(call["call_id"]) or call["tool_name"])[:_LONGEST]}
        for call in conn.execute(
            f"""SELECT call_id, tool_name, status, created_at FROM workspace_agent_tool_calls
                WHERE session_id = ? AND tool_name LIKE '{_OURS}' ESCAPE '\\'
                ORDER BY created_at""", (row["id"],),
        )
    ]
    by = choices.PLANS.get(row["executor"] or "", ("Neo", ""))[0]
    return {
        "id": row["id"], "chat_id": row["chat_id"], "asked": str(row["objective"] or "")[:200],
        "began": row["began"], "by": by, "steps": steps, "over": row["status"] in _ENDED,
    }


def _empty(payload: dict[str, Any]) -> dict[str, Any]:
    kept = {key: payload[key] for key in (
        "call_id", "name", "status", "duration_ms", "approval_id", "grantable"
    ) if key in payload}
    return {**kept, "summary": GONE, "content": "", "arguments": {}, "deleted": True}


def forget(session_ids: list[str] | None = None, *, older_than: datetime | None = None) -> int:
    """Take the contents out of these tasks, or of all of them. One that still runs is left."""

    with _open() as conn:
        conn.execute("PRAGMA secure_delete=ON")
        where, values = f"s.status IN ({_IN_ENDED})", list(_ENDED)
        if session_ids is not None:
            where += f" AND s.id IN ({','.join('?' for _ in session_ids)})"
            values += session_ids
        if older_than is not None:
            where += " AND COALESCE(s.completed_at, s.created_at) <= ?"
            values.append(older_than.isoformat())
        found = [row["id"] for row in conn.execute(
            f"""SELECT DISTINCT s.id FROM workspace_agent_sessions s
                JOIN workspace_agent_tool_calls t ON t.session_id = s.id
                WHERE {where} AND t.tool_name LIKE '{_OURS}' ESCAPE '\\'
                  AND COALESCE(t.arguments_json, '') != ''""", values,
        )]
        for session_id in found:
            with conn:
                _forget(conn, session_id)
    return len(found)


def _forget(conn: sqlite3.Connection, session_id: str) -> None:
    ours = f"LIKE '{_OURS}' ESCAPE '\\'"
    calls = {row["call_id"] for row in conn.execute(
        f"SELECT call_id FROM workspace_agent_tool_calls WHERE session_id = ? AND tool_name {ours}",
        (session_id,),
    )}
    for table, column in (
        ("workspace_agent_events", "session_id"), ("chat_events", "agent_session_id")
    ):
        rows = conn.execute(
            f"SELECT seq, payload_json, created_at FROM {table} WHERE {column} = ?", (session_id,)
        ).fetchall()
        for row in rows:
            told = _loads(row["payload_json"])
            name = str(told.get("name") or told.get("tool_name") or "")
            if name.startswith("computer_") or told.get("call_id") in calls:
                conn.execute(f"UPDATE {table} SET payload_json = ? WHERE seq = ?",
                             (json.dumps(_empty(told)), row["seq"]))
                if table == "chat_events":
                    chat_events.forget_original(row["seq"], row["created_at"])
    for row in conn.execute(
        "SELECT id, role, name, tool_calls_json FROM workspace_agent_messages WHERE session_id = ?",
        (session_id,),
    ).fetchall():
        if row["role"] == "tool" and str(row["name"] or "").startswith("computer_"):
            conn.execute("UPDATE workspace_agent_messages SET content = ? WHERE id = ?",
                         (GONE, row["id"]))
        elif row["tool_calls_json"]:
            asked = json.loads(row["tool_calls_json"])
            conn.execute(
                "UPDATE workspace_agent_messages SET tool_calls_json = ? WHERE id = ?",
                (json.dumps([
                    {**one, "arguments": {}} if str(one.get("name") or "").startswith("computer_")
                    else one for one in asked
                ]), row["id"]),
            )
    conn.execute(
        f"""UPDATE workspace_agent_approvals SET arguments_json = '{{}}', reason = ?
            WHERE session_id = ? AND tool_name {ours}""", (GONE, session_id),
    )
    conn.execute(
        f"""UPDATE workspace_agent_tool_calls SET arguments_json = '', content = '', error = NULL
            WHERE session_id = ? AND tool_name {ours}""", (session_id,),
    )


def tidy() -> None:
    """Delete what is older than the person wants it kept."""

    days = choices.days_kept()
    if days is None:
        return
    try:
        forget(older_than=datetime.now(UTC) - timedelta(days=days))
    except sqlite3.Error:
        _LOG.warning("computer_activity_not_tidied", exc_info=True)
