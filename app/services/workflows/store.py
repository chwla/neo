"""Workflows and their runs, in the profile's own database."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from app.core.config import get_settings
from app.services.memory import copies
from app.services.workflows.schedule import next_run
from app.services.workflows.types import Run, Workflow, WorkflowDraft

KEEP_RUNS = 50


def _connect() -> sqlite3.Connection:
    url = get_settings().database_url
    path = url.replace("sqlite:///", "", 1) if url.startswith("sqlite:///") else "neo_memory.db"
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.row_factory = sqlite3.Row
    return conn


def _now() -> datetime:
    return datetime.now(UTC)


def initialize_workflow_tables() -> None:
    conn = _connect()
    try:
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS workflows ("
                " id TEXT PRIMARY KEY, body_json TEXT NOT NULL, created_at TEXT NOT NULL,"
                " updated_at TEXT NOT NULL, next_run_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS workflow_runs ("
                " id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, name TEXT NOT NULL,"
                " steps_json TEXT NOT NULL, trigger_kind TEXT NOT NULL, status TEXT NOT NULL,"
                " step INTEGER NOT NULL DEFAULT 0, working TEXT, message TEXT, chat_id INTEGER,"
                " attempt INTEGER NOT NULL DEFAULT 0, answer TEXT,"
                " timezone TEXT NOT NULL DEFAULT 'UTC',"
                " created_at TEXT NOT NULL, completed_at TEXT)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_workflow_runs_status ON workflow_runs(status)"
            )
            # One run of a workflow at a time, whoever asks: a click, the clock or two tabs.
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_workflow_runs_one ON workflow_runs"
                "(workflow_id) WHERE status IN ('running', 'waiting')"
            )
    finally:
        conn.close()


def _query(sql: str, values: tuple = ()) -> list[sqlite3.Row]:
    conn = _connect()
    try:
        return conn.execute(sql, values).fetchall()
    finally:
        conn.close()


@contextmanager
def _together() -> Iterator[sqlite3.Connection]:
    """Several changes that happen all or not at all, with nobody else in between."""

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        with conn:
            yield conn
    finally:
        conn.close()


def _change(sql: str, values: tuple = ()) -> int:
    conn = _connect()
    try:
        with conn:
            return conn.execute(sql, values).rowcount
    finally:
        conn.close()


def _workflow(row: sqlite3.Row) -> Workflow:
    return Workflow.model_validate(
        {
            **json.loads(row["body_json"]),
            "id": row["id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "next_run_at": row["next_run_at"],
        }
    )


def _run(row: sqlite3.Row) -> Run:
    data = dict(row)
    data["steps"] = json.loads(data.pop("steps_json"))
    data["trigger"] = data.pop("trigger_kind")
    return Run.model_validate(data)


def _due(draft: WorkflowDraft) -> str | None:
    return next_run(draft.schedule, _now()).isoformat() if draft.schedule else None


def list_workflows() -> list[Workflow]:
    return [_workflow(row) for row in _query("SELECT * FROM workflows ORDER BY created_at DESC")]


def get_workflow(workflow_id: str) -> Workflow | None:
    rows = _query("SELECT * FROM workflows WHERE id = ?", (workflow_id,))
    return _workflow(rows[0]) if rows else None


def save_workflow(draft: WorkflowDraft, workflow_id: str | None = None) -> Workflow | None:
    """Make a workflow, or change the one named. None when that one is gone."""

    now = _now().isoformat()
    body = WorkflowDraft.model_validate(draft.model_dump()).model_dump_json()
    if workflow_id is None:
        workflow_id = str(uuid.uuid4())
        _change(
            "INSERT INTO workflows (id, body_json, created_at, updated_at, next_run_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (workflow_id, body, now, now, _due(draft)),
        )
    elif not _change(
        "UPDATE workflows SET body_json = ?, updated_at = ?, next_run_at = ? WHERE id = ?",
        (body, now, _due(draft), workflow_id),
    ):
        return None
    return get_workflow(workflow_id)


def delete_workflow(workflow_id: str) -> tuple[bool, list[Run]]:
    """Forget a workflow and its runs. The conversations its runs made stay.

    Also returns the runs that were going on, for what they are doing to be stopped."""

    with _together() as conn:
        going = conn.execute(
            "SELECT * FROM workflow_runs WHERE workflow_id = ?"
            " AND status IN ('running', 'waiting')", (workflow_id,),
        ).fetchall()
        conn.execute("DELETE FROM workflow_runs WHERE workflow_id = ?", (workflow_id,))
        gone = conn.execute("DELETE FROM workflows WHERE id = ?", (workflow_id,)).rowcount
    return bool(gone), [_run(row) for row in going]


def start_run(
    workflow: Workflow, trigger: str, timezone: str = "UTC", *, due: datetime | None = None
) -> Run | None:
    """Record a new run, or None when this workflow is already running or is gone.

    ``due``: the clock asks, now. Its time is claimed and the next one set together with the
    run, so that a time is neither lost nor used twice. While an earlier run goes on it stays
    due: however long that takes, and however long the computer was off, what was missed runs
    once. A workflow that was changed since it was read is left for the next look."""

    run_id = str(uuid.uuid4())
    steps = json.dumps([step.model_dump() for step in workflow.steps])
    try:
        with _together() as conn:
            if due is not None:
                claimed = conn.execute(
                    "UPDATE workflows SET next_run_at = ?"
                    " WHERE id = ? AND next_run_at <= ? AND updated_at = ?",
                    (next_run(workflow.schedule, due).isoformat(), workflow.id,
                     due.isoformat(), workflow.updated_at.isoformat()),
                ).rowcount
                if not claimed:
                    return None
            made = conn.execute(
                "INSERT INTO workflow_runs (id, workflow_id, name, steps_json, trigger_kind,"
                " timezone, created_at, status) SELECT ?, id, ?, ?, ?, ?, ?, 'running'"
                " FROM workflows WHERE id = ?",
                (run_id, workflow.name, steps, trigger, timezone, _now().isoformat(),
                 workflow.id),
            ).rowcount
            if not made:
                return None
    except sqlite3.IntegrityError:
        return None
    _change(
        "DELETE FROM workflow_runs WHERE workflow_id = ? AND id NOT IN (SELECT id FROM"
        " workflow_runs WHERE workflow_id = ? ORDER BY created_at DESC LIMIT ?)",
        (workflow.id, workflow.id, KEEP_RUNS),
    )
    return get_run(run_id)


def get_run(run_id: str) -> Run | None:
    rows = _query("SELECT * FROM workflow_runs WHERE id = ?", (run_id,))
    return _run(rows[0]) if rows else None


def last_answer(chat_id: int | None) -> str | None:
    """What Neo said last in this chat, without any credential in it."""

    rows = _query(
        "SELECT content FROM chat_messages WHERE chat_id = ? AND role = 'assistant'"
        " AND content != '' ORDER BY id DESC LIMIT 1",
        (chat_id,),
    )
    return copies.text(rows[0]["content"]) if rows else None


def list_runs(workflow_id: str | None = None, limit: int = 20) -> list[Run]:
    if workflow_id:
        rows = _query(
            "SELECT * FROM workflow_runs WHERE workflow_id = ? ORDER BY created_at DESC LIMIT ?",
            (workflow_id, limit),
        )
    else:
        rows = _query("SELECT * FROM workflow_runs ORDER BY created_at DESC LIMIT ?", (limit,))
    return [_run(row) for row in rows]


def running() -> list[Run]:
    rows = _query("SELECT * FROM workflow_runs WHERE status = 'running' ORDER BY created_at")
    return [_run(row) for row in rows]


_RUN_COLUMNS = frozenset(
    {"status", "step", "working", "message", "chat_id", "attempt", "answer"}
)
KEEP_ANSWER = 8000


def update_run(run: Run, **changes) -> bool:
    """Change a run that is still as ``run`` describes it. False when the person stopped it
    or something else moved it on in the meantime."""

    assert set(changes) <= _RUN_COLUMNS
    if changes.get("status") in {"done", "failed", "stopped"}:
        changes["completed_at"] = _now().isoformat()
    elif "status" in changes:
        changes["completed_at"] = None
    names = list(changes)
    try:
        return bool(
            _change(
                f"UPDATE workflow_runs SET {', '.join(f'{name} = ?' for name in names)}"  # noqa: S608
                " WHERE id = ? AND status = ? AND step = ?",
                (*(changes[name] for name in names), run.id, run.status, run.step),
            )
        )
    except sqlite3.IntegrityError:  # another run of this workflow is on its way
        return False


def stop_all() -> None:
    """Stop every run. Used when the profile is being deleted."""

    initialize_workflow_tables()
    _change(
        "UPDATE workflow_runs SET status = 'stopped', completed_at = ?"
        " WHERE status IN ('running', 'waiting')",
        (_now().isoformat(),),
    )


def anything_to_do(now: datetime) -> bool:
    """Whether a workflow is due or going on: one short look, every few seconds, for ever."""

    try:
        return bool(_query(
            "SELECT 1 WHERE EXISTS (SELECT 1 FROM workflow_runs WHERE status = 'running')"
            " OR EXISTS (SELECT 1 FROM workflows"
            " WHERE next_run_at IS NOT NULL AND next_run_at <= ?)", (now.isoformat(),),
        ))
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return False  # nobody has made one here yet
        raise


def due_workflows(now: datetime) -> list[Workflow]:
    rows = _query(
        "SELECT * FROM workflows WHERE next_run_at IS NOT NULL AND next_run_at <= ?",
        (now.isoformat(),),
    )
    return [_workflow(row) for row in rows]
