"""SQLite persistence for agent sessions.

Follows the convention used across Neo's service stores: raw ``sqlite3``,
idempotent ``CREATE TABLE IF NOT EXISTS`` at startup, one connection per call,
and a column allowlist on updates.

The one structural departure is ``workspace_agent_events``: an append-only log
with a monotonic sequence number. It is what makes a run both streamable and
resumable from a single mechanism -- a reconnecting browser replays from the
last sequence it saw rather than re-reading the whole run.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings
from app.db.numbers import next_number
from app.services.agent_core import events
from app.services.agent_core.types import EXTERNAL_EXECUTORS
from app.services.disclosure.labels import Label, join, to_json

ACTIVE_STATUSES = {"queued", "running", "waiting_approval"}


def _db_path() -> str:
    url = get_settings().database_url
    return url.replace("sqlite:///", "", 1) if url.startswith("sqlite:///") else "neo_memory.db"


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(), timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def get_sidebar_project(project_id: str | int) -> dict | None:
    """Read one sidebar project, the same ones a chat can be filed under.

    Agent runs are filed against the chat store's projects so that a run and a
    conversation about the same work land in the same place in the sidebar. That
    table belongs to the ORM layer, but reading one row directly keeps the agent
    loop free of a session dependency.
    """

    try:
        identifier = int(project_id)
    except (TypeError, ValueError):
        return None
    conn = _connect()
    try:
        row = conn.execute("SELECT id, name FROM projects WHERE id = ?", (identifier,)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    # The prompt builder reads `title`; the chat store calls the column `name`.
    return {"id": row["id"], "title": row["name"]} if row else None


def initialize_agent_core_tables() -> None:
    conn = _connect()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS workspace_agent_sessions (
                id TEXT PRIMARY KEY,
                objective TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                mode TEXT NOT NULL DEFAULT 'normal',
                stop_reason TEXT,
                project_id TEXT,
                repo_id TEXT,
                task_id TEXT,
                agent_definition_id TEXT,
                agent_definition_snapshot_json TEXT,
                disabled_tools_json TEXT,
                skills_json TEXT,
                -- The chat this run is a turn of, and the assistant row that
                -- holds its place in that chat's transcript.
                chat_id INTEGER,
                anchor_message_id INTEGER,
                -- Which engine runs this session: Neo's own loop, or an external
                -- coding CLI driven as a subprocess.  Defaulted rather than
                -- nullable so every row predating external agents reads as 'neo'
                -- without a backfill pass.
                executor TEXT NOT NULL DEFAULT 'neo',
                -- The external CLI's own conversation id for the executor that
                -- ran most recently.  Claude Code takes one we assign; Codex
                -- mints its own and we record what it reports.
                external_session_id TEXT,
                -- Per-executor ids and usage, keyed by executor name, so an
                -- A -> B -> A sequence can resume each side independently.
                external_meta_json TEXT,
                -- Which model, and which reasoning effort, each engine was
                -- asked for -- keyed the same way. Snapshotted from the chat at
                -- creation: a run records what was asked for, and moving a chip
                -- afterwards must not rewrite it.
                external_models_json TEXT,
                external_efforts_json TEXT,
                -- The chain plan and which step is current, for a handoff.
                handoff_json TEXT,
                -- The private sources this run has read, which decide whether an
                -- outbound call needs the user's approval.
                egress_tags_json TEXT,
                -- The objective's provenance when the server supplied it (a task's
                -- text). NULL means the objective is what the user typed this turn.
                objective_label_json TEXT,
                todo_json TEXT,
                evidence_json TEXT,
                budgets_json TEXT,
                iterations INTEGER NOT NULL DEFAULT 0,
                tool_call_count INTEGER NOT NULL DEFAULT 0,
                consecutive_errors INTEGER NOT NULL DEFAULT 0,
                adjudications INTEGER NOT NULL DEFAULT 0,
                summary TEXT,
                error TEXT,
                client_request_id TEXT,
                worker_id TEXT,
                lease_token TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                heartbeat_at TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ix_agent_sessions_request
                ON workspace_agent_sessions(client_request_id)
                WHERE client_request_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS ix_agent_sessions_status
                ON workspace_agent_sessions(status, updated_at DESC);
            CREATE INDEX IF NOT EXISTS ix_agent_sessions_task
                ON workspace_agent_sessions(task_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS workspace_agent_messages (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                tool_calls_json TEXT,
                tool_call_id TEXT,
                name TEXT,
                source_label_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE UNIQUE INDEX IF NOT EXISTS ix_agent_messages_seq
                ON workspace_agent_messages(session_id, seq);

            CREATE TABLE IF NOT EXISTS workspace_agent_events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload_json TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ix_agent_events_session
                ON workspace_agent_events(session_id, seq);

            CREATE TABLE IF NOT EXISTS workspace_agent_approvals (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                arguments_hash TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                grantable INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_at TEXT,
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ix_agent_approvals_session
                ON workspace_agent_approvals(session_id, status);

            CREATE TABLE IF NOT EXISTS workspace_agent_grants (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                predicate_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ix_agent_grants_session
                ON workspace_agent_grants(session_id);

            CREATE TABLE IF NOT EXISTS workspace_agent_tool_calls (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT,
                status TEXT NOT NULL,
                content TEXT,
                error TEXT,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ix_agent_tool_calls_session
                ON workspace_agent_tool_calls(session_id, created_at);

            CREATE TABLE IF NOT EXISTS workspace_agent_file_snapshots (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                repo_id TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                existed_before INTEGER NOT NULL DEFAULT 1,
                before_text TEXT,
                -- Restoring LF into a file that was CRLF would leave the user a
                -- whole-file diff after an undo that was meant to leave nothing.
                before_newline TEXT NOT NULL DEFAULT '\n',
                -- What the run left behind, refreshed on every write. Undo
                -- compares the file against this to tell "the agent wrote this"
                -- from "someone has edited it since", and refuses the latter.
                after_sha256 TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(session_id, relative_path),
                FOREIGN KEY (session_id) REFERENCES workspace_agent_sessions(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS ix_agent_file_snapshots_session
                ON workspace_agent_file_snapshots(session_id, relative_path);
        """)
        # `CREATE TABLE IF NOT EXISTS` leaves an existing table alone, so the
        # columns the unified thread added have to be applied separately -- and
        # before anything indexes them. An index on `chat_id` inside the script
        # above would run against a table that does not have the column yet, so
        # every start against an existing database would fail there.
        existing = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(workspace_agent_sessions)").fetchall()
        }
        for name in ("chat_id", "anchor_message_id"):
            if name not in existing:
                conn.execute(f"ALTER TABLE workspace_agent_sessions ADD COLUMN {name} INTEGER")
        if "disabled_tools_json" not in existing:
            conn.execute("ALTER TABLE workspace_agent_sessions ADD COLUMN disabled_tools_json TEXT")
        if "skills_json" not in existing:
            conn.execute("ALTER TABLE workspace_agent_sessions ADD COLUMN skills_json TEXT")
        # The external-executor columns, added the same way and for the same
        # reason.  `executor` carries its default so existing rows -- every one
        # of which was Neo's own loop -- read correctly without an UPDATE.
        if "executor" not in existing:
            conn.execute(
                "ALTER TABLE workspace_agent_sessions"
                " ADD COLUMN executor TEXT NOT NULL DEFAULT 'neo'"
            )
        for name in (
            "external_session_id",
            "external_meta_json",
            "external_models_json",
            "external_efforts_json",
            "handoff_json",
            # The private sources this run has read. Persisted rather than held in
            # memory because a run suspends for an approval and resumes later, and
            # the restriction has to survive that gap.
            "egress_tags_json",
            "objective_label_json",
        ):
            if name not in existing:
                conn.execute(f"ALTER TABLE workspace_agent_sessions ADD COLUMN {name} TEXT")
        message_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(workspace_agent_messages)").fetchall()
        }
        if "source_label_json" not in message_columns:
            conn.execute("ALTER TABLE workspace_agent_messages ADD COLUMN source_label_json TEXT")
        snapshot_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(workspace_agent_file_snapshots)").fetchall()
        }
        if "snapshot_status" not in snapshot_columns:
            # 'captured', or 'unavailable' where the platform cannot take a safe
            # snapshot (Windows): the run touched the file and cannot undo it.
            conn.execute(
                "ALTER TABLE workspace_agent_file_snapshots"
                " ADD COLUMN snapshot_status TEXT NOT NULL DEFAULT 'captured'"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_agent_sessions_chat"
            " ON workspace_agent_sessions(chat_id, created_at)"
        )
        conn.commit()
    finally:
        conn.close()
    from app.services.agent_core import copies

    copies.initialize_tables()


def delete_chatless_sessions() -> int:
    """Drop runs that belong to no chat, once.

    Every run is now a turn of a conversation.  Sessions from before that have
    no chat to appear in and no surface left that could open them, so they are
    removed rather than left as rows only the database knows about.  The child
    tables go with them through their existing `ON DELETE CASCADE`.

    Guarded by a marker so a later run started outside a chat -- which would be
    a bug, not history -- is not silently deleted at the next restart.
    """

    conn = _connect()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS workspace_agent_migrations ("
            " name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        already = conn.execute(
            "SELECT 1 FROM workspace_agent_migrations WHERE name = ?",
            ("drop_chatless_sessions",),
        ).fetchone()
        if already:
            return 0
        cursor = conn.execute("DELETE FROM workspace_agent_sessions WHERE chat_id IS NULL")
        conn.execute(
            "INSERT INTO workspace_agent_migrations (name, applied_at) VALUES (?,?)",
            ("drop_chatless_sessions", now_iso()),
        )
        conn.commit()
        return int(cursor.rowcount or 0)
    finally:
        conn.close()


def delete_runs_of_gone_chats() -> int:
    """What a deleted chat's tasks were told, read and did goes with the chat. One that is still
    coming to its end goes the next time; a task on the task list keeps its own."""

    from app.services.agent_core import worker

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        gone = [row["id"] for row in conn.execute(
            "SELECT id FROM workspace_agent_sessions WHERE chat_id IS NOT NULL"
            " AND COALESCE(task_id, '') = '' AND chat_id NOT IN (SELECT id FROM chats)"
        )]
        ended = [(one,) for one in gone if not worker.is_active(one)]
        conn.executemany("DELETE FROM workspace_agent_sessions WHERE id = ?", ended)
        conn.commit()
        return len(ended)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return 0  # no chats in this database yet
    finally:
        conn.close()


def take_back_runs(chat_id: int, message_ids: list[int]) -> None:
    """The tasks under messages that were just taken out of a chat go too, and the coding apps do
    not go on with a conversation in which those messages were said."""

    from app.services.agent_core import worker

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        marks = ",".join("?" for _ in message_ids)
        under = [dict(row) for row in conn.execute(
            "SELECT id, task_id, external_session_id, external_meta_json"
            " FROM workspace_agent_sessions"
            f" WHERE chat_id = ? AND anchor_message_id IN ({marks})", (chat_id, *message_ids)
        )]
        # A task that was handed over talked with more than one app.
        over = {said for row in under for said in _conversations(row)}
        for row in conn.execute(
            "SELECT id, external_session_id, external_meta_json FROM workspace_agent_sessions"
            " WHERE chat_id = ?", (chat_id,)
        ).fetchall() if over else ():
            if not over & _conversations(row):
                continue
            meta = {
                app: {key: value for key, value in known.items()
                      if key not in _EXTERNAL_ID_KEYS or str(value) not in over}
                if isinstance(known, dict) else known
                for app, known in (_loads(row["external_meta_json"], {}) or {}).items()
            }
            conn.execute(
                "UPDATE workspace_agent_sessions SET external_meta_json = ?,"
                " external_session_id = ? WHERE id = ?",
                (json.dumps(meta), None if row["external_session_id"] in over
                 else row["external_session_id"], row["id"]),
            )
        for row in under:
            if not row["task_id"] and not worker.is_active(row["id"]):
                conn.execute("DELETE FROM workspace_agent_sessions WHERE id = ?", (row["id"],))
        conn.commit()
    finally:
        conn.close()


def _conversations(row: Any) -> set[str]:
    """What the coding apps call the conversations this task was a part of."""

    known = (_loads(row["external_meta_json"], {}) or {}).values()
    said = [one.get(key) for one in known if isinstance(one, dict) for key in _EXTERNAL_ID_KEYS]
    return {str(one) for one in (*said, row["external_session_id"]) if one}


def _loads(raw: Any, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


def _row_to_session(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["agent_definition_snapshot"] = _loads(
        data.pop("agent_definition_snapshot_json", None), None
    )
    data["disabled_tools"] = _loads(data.pop("disabled_tools_json", None), [])
    data["skills"] = _loads(data.pop("skills_json", None), [])
    data["todo"] = _loads(data.pop("todo_json", None), [])
    data["evidence"] = _loads(data.pop("evidence_json", None), [])
    data["budgets"] = _loads(data.pop("budgets_json", None), {}) or {}
    data["external_meta"] = _loads(data.pop("external_meta_json", None), {}) or {}
    data["external_models"] = _loads(data.pop("external_models_json", None), {}) or {}
    data["external_efforts"] = _loads(data.pop("external_efforts_json", None), {}) or {}
    data["handoff"] = _loads(data.pop("handoff_json", None), None)
    raw_egress = data.pop("egress_tags_json", None)
    data["egress_tags"] = _loads(raw_egress, []) or []
    # NULL means the run's starting context was never classified (a row from
    # before provenance was recorded); "[]" means it was, and nothing private was
    # in it. The two must not be read as the same thing: see ``AgentLoop.run``.
    data["egress_marked"] = raw_egress is not None
    data.setdefault("executor", "neo")
    return data


def _row_to_message(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["tool_calls"] = _loads(data.pop("tool_calls_json", None), [])
    from app.services.disclosure import from_json

    data["source_label"] = from_json(data.pop("source_label_json", None))
    return data


def insert_session(item: dict) -> dict:
    from app.services.agent_core import copies

    copies.wait_until_free(item.get("repo_id"))
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        copies.check_free(conn, item.get("repo_id"))
        if item.get("ask_if_busy") and item.get("chat_id") and item.get("repo_id"):
            if copies.folder_is_busy(item["repo_id"], but_chat=item["chat_id"], conn=conn):
                raise copies.FolderChoice()
        if (
            item.get("chat_id") and not item.get("chat_copy")
            and item.get("status", "queued") in ACTIVE_STATUSES
        ):
            if conn.execute(
                "SELECT 1 FROM workspace_copies WHERE chat_id = ?", (item["chat_id"],)
            ).fetchone():
                raise copies.CopyError("Start this task from the chat with the copy.")
        if item.get("chat_copy"):
            owner = conn.execute(
                "SELECT 1 FROM workspace_copies c JOIN chats ON chats.id = c.chat_id"
                " WHERE c.id = ? AND c.chat_id = ? AND c.state = 'ready'"
                " AND c.folder_repo_id = chats.repo_id",
                (item["chat_copy"], item["chat_id"]),
            ).fetchone()
            if not owner:
                raise copies.CopyError(copies.COPY_CHANGED, code="changed")
        conn.execute(
            """
            INSERT INTO workspace_agent_sessions (
                id, objective, title, status, mode, project_id, repo_id, task_id,
                agent_definition_id, agent_definition_snapshot_json, disabled_tools_json,
                skills_json,
                chat_id, anchor_message_id, executor, external_session_id,
                external_meta_json, external_models_json, external_efforts_json,
                handoff_json, todo_json, evidence_json, budgets_json,
                client_request_id, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                item["id"],
                item["objective"],
                item["title"],
                item.get("status", "queued"),
                item.get("mode", "normal"),
                item.get("project_id"),
                item.get("repo_id"),
                item.get("task_id"),
                item.get("agent_definition_id"),
                json.dumps(item.get("agent_definition_snapshot"))
                if item.get("agent_definition_snapshot")
                else None,
                json.dumps(item.get("disabled_tools") or []),
                json.dumps(item.get("skills") or []),
                item.get("chat_id"),
                item.get("anchor_message_id"),
                item.get("executor") or "neo",
                item.get("external_session_id"),
                json.dumps(item.get("external_meta") or {}),
                json.dumps(item.get("external_models") or {}),
                json.dumps(item.get("external_efforts") or {}),
                json.dumps(item.get("handoff")) if item.get("handoff") else None,
                json.dumps(item.get("todo") or []),
                json.dumps(item.get("evidence") or []),
                json.dumps(item.get("budgets") or {}),
                item.get("client_request_id"),
                item["created_at"],
                item["updated_at"],
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_session(item["id"]) or item


def get_session(session_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM workspace_agent_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return _row_to_session(row) if row else None
    finally:
        conn.close()


def get_session_by_request(client_request_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM workspace_agent_sessions WHERE client_request_id = ?",
            (client_request_id,),
        ).fetchone()
        return _row_to_session(row) if row else None
    finally:
        conn.close()


def list_sessions(
    *, limit: int = 25, task_id: str | None = None, chat_id: str | None = None
) -> list[dict]:
    conn = _connect()
    try:
        if task_id:
            rows = conn.execute(
                "SELECT * FROM workspace_agent_sessions WHERE task_id = ?"
                " AND NOT EXISTS (SELECT 1 FROM workspace_copies"
                " WHERE id = workspace_agent_sessions.repo_id)"
                " ORDER BY created_at DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        elif chat_id:
            rows = conn.execute(
                "SELECT * FROM workspace_agent_sessions WHERE chat_id = ?"
                " ORDER BY created_at DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM workspace_agent_sessions"
                " WHERE NOT EXISTS (SELECT 1 FROM workspace_copies"
                " WHERE id = workspace_agent_sessions.repo_id)"
                " ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_session(row) for row in rows]
    finally:
        conn.close()


_SESSION_COLUMNS = {
    "status",
    "mode",
    "stop_reason",
    "todo",
    "evidence",
    "budgets",
    "iterations",
    "tool_call_count",
    "consecutive_errors",
    "adjudications",
    "summary",
    "error",
    "worker_id",
    "lease_token",
    "started_at",
    "completed_at",
    "heartbeat_at",
    "agent_definition_snapshot",
    "chat_id",
    "anchor_message_id",
    "executor",
    "external_session_id",
    "external_meta",
    "external_models",
    "external_efforts",
    "handoff",
    "egress_tags",
    "objective_label_json",
}
_JSON_COLUMNS = {
    "todo": "todo_json",
    "evidence": "evidence_json",
    "budgets": "budgets_json",
    "agent_definition_snapshot": "agent_definition_snapshot_json",
    "external_meta": "external_meta_json",
    "external_models": "external_models_json",
    "external_efforts": "external_efforts_json",
    "handoff": "handoff_json",
    "egress_tags": "egress_tags_json",
}


def update_session(session_id: str, updates: dict) -> dict | None:
    clean = {key: value for key, value in updates.items() if key in _SESSION_COLUMNS}
    if not clean:
        return get_session(session_id)
    for key, column in _JSON_COLUMNS.items():
        if key in clean:
            clean[column] = json.dumps(clean.pop(key))
    clean["updated_at"] = now_iso()
    columns = ", ".join(f"{name} = ?" for name in clean)
    # Stop can be pressed in the middle of a step. What the step says when it is done must not
    # set the task going again.
    going = clean.get("status") in {"queued", "running", "waiting_approval"}
    over = " AND status NOT IN ('completed', 'failed', 'cancelled', 'interrupted')" if going else ""
    conn = _connect()
    try:
        conn.execute(
            f"UPDATE workspace_agent_sessions SET {columns} WHERE id = ?{over}",
            [*clean.values(), session_id],
        )
        conn.commit()
    finally:
        conn.close()
    return get_session(session_id)


def cancel_session(session_id: str) -> dict | None:
    """Cooperative cancel: flip the row and let the worker notice at its next check."""

    conn = _connect()
    try:
        conn.execute(
            "UPDATE workspace_agent_sessions SET status = 'cancelled', stop_reason = 'cancelled',"
            " completed_at = ?, updated_at = ? WHERE id = ?"
            " AND status IN ('queued', 'running', 'waiting_approval')",
            (now_iso(), now_iso(), session_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get_session(session_id)


def cancel_active_sessions() -> list[str]:
    """Cancel every unfinished session in this profile, as ``cancel_session`` does one.

    For a profile that is being deleted. Returns the ids it cancelled.
    """

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        ids = [
            str(row["id"])
            for row in conn.execute(
                "SELECT id FROM workspace_agent_sessions"
                " WHERE status IN ('queued', 'running', 'waiting_approval')"
            ).fetchall()
        ]
        conn.execute(
            "UPDATE workspace_agent_sessions SET status = 'cancelled', stop_reason = 'cancelled',"
            " completed_at = ?, updated_at = ?"
            " WHERE status IN ('queued', 'running', 'waiting_approval')",
            (now_iso(), now_iso()),
        )
        conn.commit()
    except sqlite3.OperationalError:
        conn.rollback()
        return []
    finally:
        conn.close()
    return ids


# --- transcript ---------------------------------------------------------------


#: The name on what Neo itself tells the model in the person's place: "You are not finished yet",
#: or what another plan did so far. It is for Neo's own eyes and never sent to a model.
BY_NEO = "neo"


def said_by_the_person(session_id: str) -> list[str]:
    """What the person said in a run, in order, without what Neo put there."""

    return [
        row["content"] or "" for row in list_messages(session_id)
        if row["role"] == "user" and row.get("name") != BY_NEO
    ]


def append_message(session_id: str, message: dict) -> dict:
    from app.services.disclosure import Label, to_json

    source_label = message.get("source_label")
    if not isinstance(source_label, Label):
        source_label = Label.unknown("unlabelled_agent_message")
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), -1) + 1 AS next FROM workspace_agent_messages"
            " WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        seq = int(row["next"])
        identifier = message.get("id") or new_id()
        conn.execute(
            """
            INSERT INTO workspace_agent_messages
                (id, session_id, seq, role, content, tool_calls_json, tool_call_id,
                 name, source_label_json, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                identifier,
                session_id,
                seq,
                message["role"],
                message.get("content") or "",
                json.dumps(message.get("tool_calls") or []) if message.get("tool_calls") else None,
                message.get("tool_call_id"),
                message.get("name"),
                to_json(source_label),
                message.get("created_at") or now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"id": identifier, "seq": seq, **message}


def list_messages(session_id: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_messages WHERE session_id = ? ORDER BY seq",
            (session_id,),
        ).fetchall()
        return [_row_to_message(row) for row in rows]
    finally:
        conn.close()


# --- events -------------------------------------------------------------------


def append_event(session_id: str, event_type: str, payload: dict | None = None) -> int:
    """Append to the run's own log, and mirror into its chat's log.

    The session log stays the run's record -- it backs
    ``GET /agent-sessions/{id}/events``, the CLI, and resumption -- while the
    chat log is what a thread mixing plain replies and agent turns is read from.
    Two sequences rather than one because each reader needs a cursor that only
    its own stream advances.
    """

    conn = _connect()
    try:
        cursor = conn.execute(
            "INSERT INTO workspace_agent_events (session_id, event_type, payload_json, created_at)"
            " VALUES (?,?,?,?)",
            (session_id, event_type, json.dumps(payload or {}, default=str), now_iso()),
        )
        conn.commit()
        seq = int(cursor.lastrowid or 0)
        row = conn.execute(
            "SELECT chat_id, anchor_message_id FROM workspace_agent_sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    if row and row["chat_id"] is not None:
        from app.services import chat_events

        chat_events.append(
            int(row["chat_id"]),
            event_type,
            payload,
            message_id=row["anchor_message_id"],
            agent_session_id=session_id,
        )
    return seq


def said_during(session_id: str) -> list[dict]:
    """What the person added while the run was working, in the order it was read."""

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT payload_json, created_at FROM workspace_agent_events"
            " WHERE session_id = ? AND event_type = ? ORDER BY rowid",
            (session_id, events.SAID),
        ).fetchall()
    finally:
        conn.close()
    return [
        {"content": _loads(row["payload_json"], {}).get("content") or "",
         "created_at": row["created_at"]}
        for row in rows
    ]


def active_status_by_chat() -> dict[int, str]:
    """The status of each chat's unfinished run, for the sidebar badge.

    Only unfinished runs are reported: a chat whose last agent turn is done is
    an ordinary chat again, and badging it would make every thread that ever
    used the agent look permanently special.
    """

    conn = _connect()
    try:
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        rows = conn.execute(
            "SELECT chat_id, status FROM workspace_agent_sessions"
            f" WHERE chat_id IS NOT NULL AND status IN ({placeholders})"
            " ORDER BY created_at",
            tuple(ACTIVE_STATUSES),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {int(row["chat_id"]): str(row["status"]) for row in rows}


def sessions_for_chat(chat_id: int) -> list[dict]:
    """Every run that is a turn of this chat, oldest first."""

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_sessions WHERE chat_id = ? ORDER BY created_at",
            (int(chat_id),),
        ).fetchall()
        return [_row_to_session(row) for row in rows]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def conversation_refusal(chat_id: int | None, anchor_message_id: int | None) -> str | None:
    """Why a run may not join this conversation, or ``None`` if it may.

    The chat decides what the run reads as its history, so it is checked rather
    than taken on trust: it must exist in this profile's own database, and the
    anchor row must belong to it. Profiles have separate databases, so a chat id
    from another profile simply does not exist here.
    """

    if chat_id is None and anchor_message_id is None:
        return None
    if chat_id is None:
        return "An anchor message needs the chat it belongs to."
    conn = _connect()
    try:
        if conn.execute("SELECT 1 FROM chats WHERE id = ?", (chat_id,)).fetchone() is None:
            return "That chat does not exist."
        if anchor_message_id is not None and conn.execute(
            "SELECT 1 FROM chat_messages WHERE id = ? AND chat_id = ?",
            (anchor_message_id, chat_id),
        ).fetchone() is None:
            return "That message is not part of this chat."
    finally:
        conn.close()
    return None


def create_chat_for_session(
    objective: str, title: str, *, objective_label: Label | None = None
) -> tuple[int, int]:
    """Open a conversation for a run that was not started from one.

    Every run is a turn of a chat -- that is the whole shape of the thing now --
    but a run can still be started from a task, or from the CLI, where no chat
    exists yet. Rather than let those become sessions nothing can open, they get
    a conversation of their own, indistinguishable afterwards from one begun by
    typing into the composer.

    Written directly for the same reason `update_anchor_message` is: this runs
    below the request layer, with no ORM session to hand.

    Returns the new chat's id and the assistant row holding the run's place.
    """

    now = now_iso()
    conn = _connect()
    try:
        # The effort is named rather than left to the column default: profiles
        # whose ``effort`` column was added while the default was "high" still
        # carry that default, and a new conversation must start in Low. The three
        # maps are named for the same reason: a database made while the default of
        # ``skill_overrides`` was wrong would put text there that nothing can read.
        chat_id = next_number(conn, "chats")
        conn.execute(
            "INSERT INTO chats (id, title, project_id, archived, pinned, agent_mode,"
            " disabled_tools, skill_overrides, external_models, external_efforts, effort,"
            " created_at, updated_at) VALUES (?,?,?,0,0,?,?,?,?,?,?,?,?)",
            (chat_id, title[:160], None, "normal", "[]", "{}", "{}", "{}", "low", now, now),
        )
        conn.execute(
            "INSERT INTO chat_messages (id, chat_id, role, content, metadata_json, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                next_number(conn, "chat_messages"),
                chat_id,
                "user",
                objective,
                json.dumps({
                    "provenance": "user_input",
                    # A server-supplied objective (a task's text) keeps that text's
                    # provenance in the transcript, so a later turn that forwards
                    # history cannot shed it by replaying this row.
                    "source_label": to_json(
                        join(Label.private(f"chat:{chat_id}"), objective_label)
                        if objective_label is not None
                        else Label.private(f"chat:{chat_id}")
                    ),
                }, sort_keys=True),
                now,
            ),
        )
        anchor_id = next_number(conn, "chat_messages")
        conn.execute(
            "INSERT INTO chat_messages"
            " (id, chat_id, role, content, response_kind, metadata_json, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                anchor_id,
                chat_id,
                "assistant",
                "",
                "agent_run",
                json.dumps({"source_label": to_json(Label.unknown("agent_anchor_pending"))}),
                now,
            ),
        )
        conn.commit()
        return chat_id, anchor_id
    finally:
        conn.close()


def set_anchor_session(message_id: int, session_id: str) -> None:
    """Point an anchor row at the run that fills it in."""

    note_on_anchor(message_id, "agent_session_id", session_id)


#: What memory did with the person's message, and what of it the task was told.
_MEMORY_NOTES = ("memory_extraction", "memory_use", "memory_plan")


def note_on_anchor(message_id: int, key: str, value: Any) -> None:
    """Add one fact to what is kept beside an answer, and leave the others."""

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT metadata_json FROM chat_messages WHERE id = ?", (int(message_id),)
        ).fetchone()
        if row is None:
            return
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        metadata[key] = value
        conn.execute(
            "UPDATE chat_messages SET metadata_json = ? WHERE id = ?",
            (json.dumps(metadata, sort_keys=True), int(message_id)),
        )
        conn.commit()
    finally:
        conn.close()


def executors_for(session_ids) -> dict[str, str]:
    """Which engine each of these sessions runs on.

    Used by the concurrency cap, which has to tell an external turn from a local
    one to apply the external sub-cap. Reads in one query rather than per id
    because it is called on the admission path, under a lock.
    """

    ids = [str(identifier) for identifier in session_ids if identifier]
    if not ids:
        return {}
    conn = _connect()
    try:
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT id, executor FROM workspace_agent_sessions WHERE id IN ({placeholders})",  # noqa: S608
            ids,
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    return {row["id"]: (row["executor"] or "neo") for row in rows}


#: Keys an external CLI's conversation handle may be recorded under. Engine
#: names deliberately absent: this module stays ignorant of which CLI is which.
_EXTERNAL_ID_KEYS = ("session_id", "thread_id")


def last_external_session_id(
    chat_id: int, executor: str, *, exclude: str | None = None, repo_id: str | None = None
) -> str | None:
    """The conversation id this executor last used in this chat.

    Continuity across turns: two consecutive Claude Code turns should continue
    one Claude conversation, not open a second. Scoped per executor and read from
    the most recent session that actually recorded one, so an intervening turn by
    a *different* executor -- or a failed run that never got an id -- does not
    break the chain.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, external_meta_json, external_session_id"
            " FROM workspace_agent_sessions"
            " WHERE chat_id = ? AND executor = ? AND external_session_id IS NOT NULL"
            " AND repo_id IS ? ORDER BY created_at DESC, rowid DESC LIMIT 20",
            (chat_id, executor, repo_id),
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()

    for row in rows:
        if exclude and row["id"] == exclude:
            continue
        meta = _loads(row["external_meta_json"], {}) or {}
        if (meta.get(executor) or {}).get("scoped_workspace"):
            continue
        # CLIs name their conversation handle differently -- one calls it a
        # session, another a thread. The shared store has no business knowing
        # which is which, so it accepts either and lets the external layer own
        # the naming (``ExecutorSpec.session_id_key``).
        recorded = next(
            (
                (meta.get(executor) or {}).get(key)
                for key in _EXTERNAL_ID_KEYS
                if (meta.get(executor) or {}).get(key)
            ),
            None,
        )
        if recorded:
            return str(recorded)
        if row["external_session_id"]:
            return str(row["external_session_id"])
    return None


def models_seen(executor: str, *, limit: int = 200) -> list[str]:
    """Every model id this executor has actually reported, most recent first.

    The honest half of "which models do I have?". Neither CLI will enumerate an
    account's models -- there is no subcommand for it, and an unknown one comes
    back rejected without a list of the known ones -- so the only models Neo can
    name with certainty are the ones it has watched a run use. A model in here
    ran on this machine, on this account, at least once.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT external_meta_json FROM workspace_agent_sessions"
            " WHERE executor = ? AND external_meta_json IS NOT NULL"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (executor, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()

    seen: list[str] = []
    for row in rows:
        meta = _loads(row["external_meta_json"], {}) or {}
        model = (meta.get(executor) or {}).get("model")
        # Ordered-unique rather than a set: the list is shown to a person, and
        # "the one I used last" belongs at the top of it.
        if isinstance(model, str) and model.strip() and model not in seen:
            seen.append(model.strip())
    return seen


def latest_external_meta(executor: str, key: str, *, limit: int = 40) -> tuple[Any, str | None]:
    """The newest value this executor recorded under ``key``, and when.

    A sibling of :func:`models_seen`, and for the same reason: the per-executor
    metadata a run leaves behind is the only record of things the CLI said in
    passing. Claude Code's rate-limit notice is one of those -- it arrives mid
    run, is true at that moment, and nothing else on the machine writes it down.

    The timestamp comes back with the value because a caller comparing this
    against another source needs to know which one is more recent; a usage
    figure with no "as of" is indistinguishable from a fresh one.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT external_meta_json, updated_at FROM workspace_agent_sessions"
            " WHERE executor = ? AND external_meta_json IS NOT NULL"
            " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (executor, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return None, None
    finally:
        conn.close()

    for row in rows:
        meta = _loads(row["external_meta_json"], {}) or {}
        value = (meta.get(executor) or {}).get(key)
        if value:
            return value, row["updated_at"]
    return None, None


def chat_history_before(chat_id: int, message_id: int, limit: int = 40) -> list[dict]:
    """The conversation a run is joining, as role/content rows.

    An agent turn in a chat is a turn of that chat, so it starts from what was
    already said rather than from its objective alone -- otherwise "now do that
    for the other module" means nothing.  Rows are read directly for the same
    reason `update_anchor_message` writes them directly: the loop has no
    request-scoped session.

    Only rows before the anchor are returned, so a run never reads its own
    output, and empty rows are dropped -- an agent turn still in flight has an
    anchor with no content yet, and a blank assistant turn teaches the model
    that empty replies are acceptable.
    """

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, role, content, response_kind, metadata_json FROM chat_messages"
            " WHERE chat_id = ? AND id < ? AND role IN ('user', 'assistant')"
            " AND content IS NOT NULL AND TRIM(content) != ''"
            " ORDER BY id DESC LIMIT ?",
            (int(chat_id), int(message_id), max(0, limit)),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [_history_row(row) for row in reversed(rows)]


def _history_row(row: sqlite3.Row) -> dict:
    """One transcript row, carrying the provenance a disclosure decision needs.

    Provenance is read from the row's own metadata, never guessed from its shape.
    A ``user`` row is the user's own words whatever else it carries, so it is
    recorded as such even for rows written before provenance existed. An
    ``assistant`` row with nothing recorded stays unattributed, which the
    disclosure gate treats as UNKNOWN and therefore withholds.
    """

    metadata: dict = {}
    raw = row["metadata_json"] if "metadata_json" in row.keys() else None
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                metadata = parsed
        except (ValueError, TypeError):
            metadata = {}
    item: dict = {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "response_kind": row["response_kind"] if "response_kind" in row.keys() else None,
    }
    if row["role"] == "user":
        item["provenance"] = "user_input"
    elif metadata.get("provenance"):
        item["provenance"] = str(metadata["provenance"])
    tags = metadata.get("label_tags")
    if isinstance(tags, list):
        item["label_tags"] = [str(t) for t in tags if isinstance(t, str)]
    if metadata.get("thread_id"):
        item["thread_id"] = str(metadata["thread_id"])
    if "source_label" in metadata:
        item["source_label"] = metadata["source_label"]
    if metadata.get("forgotten_memory"):
        item["forgotten_memory"] = True
    return item


def update_anchor_message(message_id: int, fields: dict) -> None:
    """Write a finished run's answer back onto its row in the chat transcript.

    The anchor is a `chat_messages` row owned by the ORM layer, but the loop
    that finishes a run has no request-scoped session.  Writing it directly
    follows the precedent set by `get_sidebar_project` above: the same database
    file, one narrow statement, and no session dependency in the agent loop.
    """

    allowed = {
        "content",
        "thinking",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "duration_ms",
        "provider_name",
        "model_name",
        "route_name",
        "finish_reason",
        # Who produced this answer, and under which disclosure scope. Recorded
        # here because a later turn's disclosure decision depends on it: an
        # answer an external engine wrote is not the user's own words, and one
        # that quoted granted private material carries those tags forward.
        "metadata_json",
    }
    clean = {key: value for key, value in fields.items() if key in allowed}
    if not clean or not message_id:
        return
    columns = ", ".join(f"{name} = ?" for name in clean)
    conn = _connect()
    try:
        if "metadata_json" in clean:
            # What memory did with the person's message is written while the task still runs.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT metadata_json FROM chat_messages WHERE id = ?", (int(message_id),)
            ).fetchone()
            noted = _loads(row["metadata_json"], {}) if row else {}
            kept = {key: noted[key] for key in _MEMORY_NOTES if key in noted}
            if kept:
                clean["metadata_json"] = json.dumps(
                    {**kept, **_loads(clean["metadata_json"], {})}
                )
        conn.execute(
            f"UPDATE chat_messages SET {columns} WHERE id = ?",
            [*clean.values(), int(message_id)],
        )
        conn.commit()
    except sqlite3.OperationalError:
        return
    finally:
        conn.close()


def list_events(session_id: str, after: int = 0, limit: int = 500) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_events WHERE session_id = ? AND seq > ?"
            " ORDER BY seq LIMIT ?",
            (session_id, after, limit),
        ).fetchall()
        return [
            {
                "seq": row["seq"],
                "type": row["event_type"],
                "created_at": row["created_at"],
                **_loads(row["payload_json"], {}),
            }
            for row in rows
        ]
    finally:
        conn.close()


# --- approvals ----------------------------------------------------------------


def insert_approval(item: dict) -> dict:
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO workspace_agent_approvals
                (id, session_id, call_id, tool_name, arguments_json, arguments_hash,
                 reason, grantable, status, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                item["id"],
                item["session_id"],
                item["call_id"],
                item["tool_name"],
                json.dumps(item.get("arguments") or {}),
                item["arguments_hash"],
                item.get("reason", ""),
                1 if item.get("grantable") else 0,
                item.get("status", "pending"),
                item["created_at"],
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_approval(item["id"]) or item


def _row_to_approval(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["arguments"] = _loads(data.pop("arguments_json", None), {})
    data["grantable"] = bool(data.get("grantable"))
    return data


def get_approval(approval_id: str) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM workspace_agent_approvals WHERE id = ?", (approval_id,)
        ).fetchone()
        return _row_to_approval(row) if row else None
    finally:
        conn.close()


def pending_approval(session_id: str) -> dict | None:
    """What the run asks the person now. A run that is over asks nothing any more."""

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM workspace_agent_approvals WHERE session_id = ? AND status = 'pending'"
            " AND EXISTS (SELECT 1 FROM workspace_agent_sessions WHERE id = ? AND status NOT IN"
            " ('completed', 'failed', 'cancelled', 'interrupted')) ORDER BY created_at LIMIT 1",
            (session_id, session_id),
        ).fetchone()
        return _row_to_approval(row) if row else None
    finally:
        conn.close()


def decide_approval(approval_id: str, approved: bool) -> dict | None:
    """Move a pending approval to a decision, once.

    The ``status = 'pending'`` predicate in the UPDATE is what makes the
    transition atomic: two concurrent approvals race on the same row and exactly
    one of them changes it.
    """

    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE workspace_agent_approvals SET status = ?, decided_at = ?"
            " WHERE id = ? AND status = 'pending'",
            ("approved" if approved else "rejected", now_iso(), approval_id),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_approval(approval_id)


def claim_approval(approval_id: str, arguments_hash: str) -> dict | None:
    """Consume an approved call exactly once, and only for the frozen arguments.

    This is the single-use gate. ``status = 'approved'`` in the WHERE clause means
    a second execution finds nothing to claim, and the hash predicate means an
    approval cannot be redirected onto different arguments than the user saw.
    """

    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE workspace_agent_approvals SET status = 'consumed', decided_at = ?"
            " WHERE id = ? AND status = 'approved' AND arguments_hash = ?",
            (now_iso(), approval_id, arguments_hash),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_approval(approval_id)


# --- grants -------------------------------------------------------------------


def insert_grant(item: dict) -> dict:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO workspace_agent_grants"
            " (id, session_id, tool_name, predicate_json, created_at)"
            " VALUES (?,?,?,?,?)",
            (
                item["id"],
                item["session_id"],
                item["tool_name"],
                json.dumps(item.get("predicate") or {}),
                item["created_at"],
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return item


def list_grants(session_id: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_grants WHERE session_id = ?", (session_id,)
        ).fetchall()
        return [
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "tool_name": row["tool_name"],
                "predicate": _loads(row["predicate_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]
    finally:
        conn.close()


# --- tool call audit ----------------------------------------------------------


def record_tool_call(session_id: str, result: dict) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO workspace_agent_tool_calls
                (id, session_id, call_id, tool_name, arguments_json, status, content,
                 error, duration_ms, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id(),
                session_id,
                result["call_id"],
                result["name"],
                json.dumps(result.get("arguments") or {}),
                result.get("status", "ok"),
                (result.get("content") or "")[:20000],
                result.get("error"),
                int(result.get("duration_ms") or 0),
                now_iso(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_tool_calls(session_id: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_tool_calls WHERE session_id = ? ORDER BY created_at",
            (session_id,),
        ).fetchall()
        return [{**dict(row), "arguments": _loads(row["arguments_json"], {})} for row in rows]
    finally:
        conn.close()


# --- worker leases ------------------------------------------------------------

#: A worker must refresh its lease within this window or be considered dead. It
#: is generous because a single tool call (a test run) can legitimately take
#: minutes without the loop getting a chance to heartbeat.
LEASE_SECONDS = 300

#: What an interrupted run says about itself, in the run view and the chat.
INTERRUPTED_DETAIL = (
    "Neo stopped while this run was in progress. Send the request again to continue."
)


def _stale_before() -> str:
    from datetime import timedelta

    return (datetime.now(UTC) - timedelta(seconds=LEASE_SECONDS)).isoformat()


def claim_session(session_id: str, worker_id: str, lease_token: str) -> dict | None:
    """Take ownership of a session, or return None if someone else holds it.

    The predicate is the whole mechanism: a session can be claimed only when it
    is startable and either unowned or held by a worker that has stopped
    heartbeating. Two workers racing on the same session means exactly one
    UPDATE matches.
    """

    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE workspace_agent_sessions"
            " SET worker_id = ?, lease_token = ?, heartbeat_at = ?, updated_at = ?"
            " WHERE id = ?"
            # 'waiting_approval' is claimable because resuming an approved call is
            # exactly what has to happen next; without it an approved session
            # would sit suspended forever with no worker willing to take it.
            "   AND status IN ('queued', 'running', 'waiting_approval')"
            "   AND (worker_id IS NULL OR heartbeat_at IS NULL OR heartbeat_at < ?)",
            (worker_id, lease_token, now_iso(), now_iso(), session_id, _stale_before()),
        )
        conn.commit()
        if cursor.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_session(session_id)


def heartbeat(session_id: str, lease_token: str) -> bool:
    conn = _connect()
    try:
        cursor = conn.execute(
            "UPDATE workspace_agent_sessions SET heartbeat_at = ? WHERE id = ? AND lease_token = ?",
            (now_iso(), session_id, lease_token),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def release_session(session_id: str, lease_token: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE workspace_agent_sessions SET worker_id = NULL, lease_token = NULL"
            " WHERE id = ? AND lease_token = ?",
            (session_id, lease_token),
        )
        conn.commit()
    finally:
        conn.close()


def interrupt_abandoned_sessions(
    *, only_stale: bool, keep: set[str] | frozenset[str] = frozenset()
) -> list[str]:
    """Mark runs no worker is advancing as interrupted; returns their ids.

    A process that dies leaves rows in 'running' that nothing will ever advance,
    and leaving them there shows the user a spinner for a run that no longer
    exists. ``only_stale=False`` is for startup: this process holds the data
    directory's lock, so every running row belongs to a dead one. ``only_stale=True``
    is the periodic sweep, which leaves alone anything still heartbeating or
    listed in ``keep`` (the sessions this process is running right now).
    """

    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        query = "SELECT id FROM workspace_agent_sessions WHERE status = 'running'"
        params: tuple = ()
        if only_stale:
            query += " AND (heartbeat_at IS NULL OR heartbeat_at < ?)"
            params = (_stale_before(),)
        else:
            # Neo's own run goes on after an answer, whenever that comes. Another program
            # (Claude Code, Codex) was itself waiting for it, and ended with the process. And
            # an answer that came just before the end was not carried out: with no question
            # left to answer, that run would wait for ever.
            query += (
                " OR (status = 'waiting_approval'"
                f" AND (executor IN ({', '.join('?' for _ in EXTERNAL_EXECUTORS)})"
                " OR NOT EXISTS (SELECT 1 FROM workspace_agent_approvals AS asked"
                " WHERE asked.session_id = workspace_agent_sessions.id"
                " AND asked.status = 'pending')))"
            )
            params = tuple(sorted(EXTERNAL_EXECUTORS))
        ids = [
            str(row["id"])
            for row in conn.execute(query, params).fetchall()
            if str(row["id"]) not in keep
        ]
        for session_id in ids:
            conn.execute(
                "UPDATE workspace_agent_sessions"
                " SET status = 'interrupted', stop_reason = 'interrupted',"
                "     error = ?, summary = COALESCE(summary, ?),"
                "     completed_at = ?, updated_at = ?, worker_id = NULL, lease_token = NULL"
                " WHERE id = ? AND status IN ('running', 'waiting_approval')",
                (INTERRUPTED_DETAIL, INTERRUPTED_DETAIL, now_iso(), now_iso(), session_id),
            )
        if not only_stale:
            # Whoever held a run that still waits is gone too. Held on to, it could not be
            # taken up right after the answer, and nothing would look at it again.
            held = conn.execute(
                "SELECT id FROM workspace_agent_sessions"
                " WHERE status = 'waiting_approval' AND worker_id IS NOT NULL"
            ).fetchall()
            conn.executemany(
                "UPDATE workspace_agent_sessions SET worker_id = NULL, lease_token = NULL"
                " WHERE id = ?",
                [(row["id"],) for row in held if str(row["id"]) not in keep],
            )
        conn.commit()
        return ids
    except sqlite3.OperationalError:
        # No such table: a database that has never held an agent run.
        conn.rollback()
        return []
    finally:
        conn.close()


def recover_interrupted_sessions() -> int:
    """Recovery for the database in context, when its profile is opened: every running row is
    abandoned, except what this process runs already (a workflow starts without a sign-in)."""

    from app.services.agent_core import worker

    return len(interrupt_abandoned_sessions(only_stale=False, keep=worker.active_ids()))


def insert_file_snapshot(item: dict) -> None:
    """Record a file's pre-edit state, keeping only the first touch per session.

    ``INSERT OR IGNORE`` against the ``(session_id, relative_path)`` unique index
    is what makes "before" mean before the run: a second write to the same file
    finds a row already there and leaves it alone.
    """

    conn = _connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO workspace_agent_file_snapshots"
            " (id, session_id, repo_id, relative_path, existed_before, before_text,"
            "  before_newline, after_sha256, created_at, snapshot_status)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                item["id"],
                item["session_id"],
                item["repo_id"],
                item["relative_path"],
                int(bool(item.get("existed_before", True))),
                item.get("before_text"),
                item.get("before_newline") or "\n",
                item.get("after_sha256"),
                item["created_at"],
                item.get("snapshot_status") or "captured",
            ),
        )
        conn.commit()
    finally:
        conn.close()


def record_snapshot_result(
    session_id: str, relative_path: str, after_sha256: str | None
) -> None:
    """Refresh what the run left behind, so undo can detect later outside edits."""

    conn = _connect()
    try:
        conn.execute(
            "UPDATE workspace_agent_file_snapshots SET after_sha256 = ?"
            " WHERE session_id = ? AND relative_path = ?",
            (after_sha256, session_id, relative_path),
        )
        conn.commit()
    finally:
        conn.close()


def list_file_snapshots(session_id: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM workspace_agent_file_snapshots WHERE session_id = ?"
            " ORDER BY relative_path",
            (session_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def clear_file_snapshots(session_id: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM workspace_agent_file_snapshots WHERE session_id = ?", (session_id,)
        )
        conn.commit()
    finally:
        conn.close()
