"""Texts a person uses again and again, kept in their profile's database."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from typing import Any

from app.services.chat_prefs import _connect

#: More than anybody keeps, and few enough to look through as one types.
MOST = 200
MOST_NAME, MOST_TEXT = 80, 20_000


class TooMany(ValueError):
    """There is no room for another one."""


def initialize_saved_prompt_tables() -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS saved_prompts ("
            " id TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL,"
            " used_at TEXT NOT NULL)"
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def name_for(text: str) -> str:
    """The first words of it, for one that was given no name."""

    line = " ".join(text.split())
    if len(line) <= 40:
        return line
    return line[:40].rsplit(" ", 1)[0] + "\u2026"


def every() -> list[dict[str, Any]]:
    """All of them, the one used last first."""

    with closing(_connect()) as conn:
        try:
            rows = conn.execute("SELECT id, name, text FROM saved_prompts ORDER BY used_at DESC")
            return [dict(row) for row in rows]
        except sqlite3.OperationalError:
            return []


def keep(name: str, text: str, identifier: str | None = None) -> dict[str, Any] | None:
    """Save a new one, or change the one with this ``identifier``: None if that is gone."""

    name = " ".join(name.split()) or name_for(text)
    with closing(_connect()) as conn, conn:
        if identifier:
            changed = conn.execute(
                "UPDATE saved_prompts SET name = ?, text = ? WHERE id = ?", (name, text, identifier)
            ).rowcount
            return {"id": identifier, "name": name, "text": text} if changed else None
        if conn.execute("SELECT COUNT(*) FROM saved_prompts").fetchone()[0] >= MOST:
            raise TooMany(f"You have {MOST} saved prompts. Delete one first.")
        identifier = uuid.uuid4().hex
        conn.execute("INSERT INTO saved_prompts (id, name, text, used_at) VALUES (?,?,?,?)",
                     (identifier, name, text, _now()))
    return {"id": identifier, "name": name, "text": text}


def used(identifier: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("UPDATE saved_prompts SET used_at = ? WHERE id = ?", (_now(), identifier))


def forget(identifier: str) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM saved_prompts WHERE id = ?", (identifier,))
