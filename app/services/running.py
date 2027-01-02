"""Everything a profile has going on, in one list: answers, tasks, research and workflows.

Only read, and only from the tables each of them keeps, so the list can never say something
else than the pages do. A step of a workflow is not listed beside its workflow.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from app.services import waiting
from app.services.agent_core.store import ACTIVE_STATUSES
from app.services.external_agents.detect import SPECS

#: How far back, and how many, of what is done.
DONE_WITHIN = timedelta(hours=24)
DONE_MOST = 6

_ENDED = ("completed", "failed", "cancelled")
#: What needs the person stands first, then what works, then what has yet to begin.
_ORDER = {"asks": 0, "working": 1, "queued": 2, "later": 3}


def everything(now: datetime | None = None) -> dict[str, list[dict[str, Any]]]:
    now = now or datetime.now(UTC)
    going = _workflows()
    # What a workflow does happens in a chat of its own.
    mine = {item["chat_id"] for item in going if item["chat_id"] is not None}
    asked = {chat_id for chat_id in _asked() if chat_id in mine}
    for item in going:
        if item["chat_id"] in asked:
            item["state"] = "asks"
    going += [item for item in [*_answers(), *_tasks()] if item["chat_id"] not in mine]
    going += [*_research(), *_later()]
    going.sort(key=lambda item: (_ORDER[item["state"]], item["since"] or ""))
    done = [item for item in _done((now - DONE_WITHIN).isoformat()) if item["at"]]
    done.sort(key=lambda item: item["at"], reverse=True)
    return {"going": going, "done": done[:DONE_MOST]}


def _rows(sql: str, values: tuple = ()) -> list[sqlite3.Row]:
    return waiting._rows(sql, values)


def _time(value: Any) -> str | None:
    if not value:
        return None
    at = datetime.fromisoformat(str(value))
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def _item(kind: str, row: sqlite3.Row, state: str, detail: str = "", **more: Any) -> dict:
    return {
        "kind": kind, "id": str(row["id"]), "chat_id": row["chat_id"], "title": row["title"],
        "state": state, "detail": detail, "since": _time(row["created_at"]), "at": None, **more,
    }


def _marks(values) -> str:
    return ",".join("?" for _ in values)


def _answers() -> list[dict]:
    return [
        _item("answer", row, "queued" if row["status"] == "queued" else "working")
        for row in _rows(
            "SELECT g.id, g.chat_id, g.status, g.created_at, c.title FROM chat_generations g"
            " JOIN chats c ON c.id = g.chat_id WHERE g.status IN ('queued', 'running')"
        )
    ]


def _who(executor: Any) -> str:
    return SPECS[executor].name if executor in SPECS else ""


def _tasks() -> list[dict]:
    states = {"waiting_approval": "asks", "queued": "queued"}
    return [
        _item("task", row, states.get(row["status"], "working"), _who(row["executor"]))
        for row in _rows(
            "SELECT s.id, s.chat_id, s.status, s.executor, s.created_at,"
            " COALESCE(c.title, s.title) AS title FROM workspace_agent_sessions s"
            f" LEFT JOIN chats c ON c.id = s.chat_id WHERE s.status IN ({_marks(ACTIVE_STATUSES)})",
            tuple(ACTIVE_STATUSES),
        )
    ]


def _asked() -> list[int]:
    return [row["chat_id"] for row in _rows(
        "SELECT chat_id FROM workspace_agent_sessions WHERE status = 'waiting_approval'"
    )]


def _research() -> list[dict]:
    return [
        _item("research", row, "working", row["current_step"] or "", percent=row["percent"])
        for row in _rows(
            "SELECT id, NULL AS chat_id, user_query AS title, current_step, created_at,"
            " progress_percent AS percent FROM research_jobs"
            f" WHERE status NOT IN ({_marks(_ENDED)})",
            _ENDED,
        )
    ]


def _workflows() -> list[dict]:
    return [
        _item(
            "workflow", row, "asks" if row["status"] == "waiting" else "working",
            f"Step {min(row['step'] + 1, row['steps'])} of {row['steps']}" if row["steps"] else "",
            workflow_id=row["workflow_id"],
        )
        for row in _rows(
            "SELECT id, workflow_id, chat_id, name AS title, status, step, created_at,"
            " json_array_length(steps_json) AS steps FROM workflow_runs"
            " WHERE status IN ('running', 'waiting')"
        )
    ]


def _later() -> list[dict]:
    """Messages that go out at a time of their own (``waiting.AFTER``)."""

    return [
        _item("later", row, "later", at=datetime.fromtimestamp(row["at"], UTC).isoformat())
        for row in _rows(
            "SELECT w.id, w.chat_id, w.created_at, c.title,"
            f" json_extract(w.message_json, '$.{waiting.AFTER}') AS at FROM chat_waiting w"
            " JOIN chats c ON c.id = w.chat_id WHERE at > 0"
        )
    ]


def _done(since: str) -> list[dict]:
    """Longer work that ended. An answer in a chat is seen there and not listed again."""

    found = []
    for kind, sql in (
        ("task", "SELECT s.id, s.chat_id, COALESCE(c.title, s.title) AS title, s.status,"
                 " s.created_at, s.completed_at AS ended FROM workspace_agent_sessions s"
                 " LEFT JOIN chats c ON c.id = s.chat_id WHERE s.status IN ('completed', 'failed')"
                 " AND (s.chat_id IS NULL OR c.id IS NOT NULL)"
                 " AND s.completed_at >= ? AND COALESCE(s.chat_id, 0) NOT IN"
                 " (SELECT chat_id FROM workflow_runs WHERE chat_id IS NOT NULL)"),
        ("research", "SELECT id, NULL AS chat_id, user_query AS title, status, created_at,"
                     " updated_at AS ended FROM research_jobs"
                     " WHERE status IN ('completed', 'failed') AND updated_at >= ?"),
        ("workflow", "SELECT id, chat_id, name AS title, status, created_at,"
                     " completed_at AS ended FROM workflow_runs"
                     " WHERE status IN ('done', 'failed') AND completed_at >= ?"),
    ):
        for row in _rows(f"{sql} ORDER BY ended DESC LIMIT {DONE_MOST}", (since,)):
            state = "failed" if row["status"] == "failed" else "done"
            found.append(_item(kind, row, state, at=_time(row["ended"])))
    return found


__all__ = ["everything"]
