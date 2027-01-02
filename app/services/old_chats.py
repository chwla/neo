"""Chats from ChatGPT and Claude, out of the file each of them gives a person who asks.

Both hand over an archive with ``conversations.json`` in it: a list, which can be larger than
the memory of a small computer, so it is read one conversation at a time. Nothing leaves this
computer, and nothing from an old chat goes into memory by itself.

Bringing the same file in again adds only what is not here yet.
"""

from __future__ import annotations

import codecs
import json
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import IO, Any

from sqlalchemy import select, text

from app.db.session import SessionLocal
from app.models.chat import Chat, ChatMessage
from app.models.enums import ProjectStatus
from app.models.project import Project
from app.repositories.app_store import AppStore

CHATGPT, CLAUDE = "ChatGPT", "Claude"

_PIECE = 1024 * 1024
#: One conversation larger than this is not one a person had.
_LONGEST = 128 * _PIECE
#: All of the text in one file, unpacked. An archive that unpacks to more is a trap.
_MOST_TEXT = 8 * 1024 * _PIECE
_LONGEST_MESSAGE = 400_000
_COMMIT_EVERY = 25

_INSIDE = re.compile(r"(?:^|/)conversations(?:[-_]?\d+)?\.json$", re.IGNORECASE)
#: Marks that only meant something on ChatGPT's own page.
_MARKS = re.compile(
    "\ue200[^\ue201]*\ue201|[\ue000-\uf8ff]|"
    "\u3010[^\u3010\u3011]{1,40}\u2020[^\u3011]{0,80}\u3011"
)


class NotOldChats(ValueError):
    """The file holds no chats of a kind Neo can read; says so in words."""


@dataclass
class OldChat:
    source: str
    their_id: str
    title: str
    began: datetime
    ended: datetime
    #: (role, text, when, the AI that wrote it)
    messages: list[tuple[str, str, datetime, str | None]] = field(default_factory=list)


# --------------------------------------------------------------------------- reading the file


def _streams(file: IO[bytes]) -> list[tuple[zipfile.ZipFile | None, str]]:
    """Where the conversations are: parts of an archive, or the file itself."""

    file.seek(0)
    if zipfile.is_zipfile(file):
        archive = zipfile.ZipFile(file)
        inside = sorted(name for name in archive.namelist() if _INSIDE.search(name))
        if not inside:
            raise NotOldChats(
                "There are no chats in this file. Choose the .zip that ChatGPT or Claude sent you."
            )
        return [(archive, name) for name in inside]
    file.seek(0)
    start = file.read(4096).lstrip(b"\xef\xbb\xbf \t\r\n")
    if not start.startswith(b"["):
        raise NotOldChats(
            "Neo can't read this file. Choose the .zip that ChatGPT or Claude sent you, or the "
            "conversations.json in it."
        )
    return [(None, "")]


def _items(stream: IO[bytes], room: list[int]) -> Iterator[Any]:
    """The items of one long JSON list, one after the other; None for one that is broken."""

    decoder, reads = json.JSONDecoder(), codecs.getincrementaldecoder("utf-8-sig")("replace")
    held, at, ended = "", 0, False

    def more(least: int) -> None:
        nonlocal held, at, ended
        parts, have = [held[at:]], len(held) - at
        while have < least and not ended:
            piece = stream.read(_PIECE)
            room[0] -= len(piece)
            if room[0] < 0:
                raise NotOldChats("This file unpacks to more text than Neo takes in at once.")
            ended = not piece
            parts.append(reads.decode(piece, final=ended))
            have += len(parts[-1])
        held, at = "".join(parts), 0

    more(1)
    first = True
    while True:
        while True:
            while at < len(held) and held[at] in " \t\r\n,":
                at += 1
            if at < len(held) or ended:
                break
            more(1)
        if first:
            if held[at : at + 1] != "[":
                return
            at, first = at + 1, False
            continue
        if at >= len(held) or held[at] == "]":
            return
        while True:
            try:
                item, at = decoder.raw_decode(held, at)
                break
            except (json.JSONDecodeError, RecursionError):
                if ended or len(held) - at > _LONGEST:
                    yield None
                    return
                more(max((len(held) - at) * 2, _PIECE))
        yield item


def _when(value: Any) -> datetime | None:
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, UTC)
        if isinstance(value, str) and value:
            said = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return said if said.tzinfo else said.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _said(value: Any) -> str:
    return _MARKS.sub("", value).strip()[:_LONGEST_MESSAGE] if isinstance(value, str) else ""


def _finished(chat: OldChat, updated: datetime | None) -> OldChat:
    """Whatever one side said in several goes is one message, and the last one dates the chat."""

    joined: list[tuple[str, str, datetime, str | None]] = []
    for role, words, when, by in chat.messages:
        if joined and joined[-1][0] == role:
            before = joined.pop()
            joined.append((role, f"{before[1]}\n\n{words}", before[2], by or before[3]))
        else:
            joined.append((role, words, when, by))
    chat.messages = joined
    chat.ended = max(updated or chat.began, joined[-1][2] if joined else chat.began)
    return chat


def _from_chatgpt(raw: dict[str, Any]) -> OldChat | None:
    tree = raw.get("mapping")
    if not isinstance(tree, dict):
        return None
    # An edited question leaves its first version behind as a branch. The one that counts is
    # the one the conversation ended on.
    path, at = [], raw.get("current_node")
    if at not in tree:
        ends = [key for key, node in tree.items() if not (node or {}).get("children")]
        at = ends[-1] if ends else ""
    seen: set[str] = set()
    while at in tree and at not in seen:
        seen.add(at)
        path.append(tree[at] or {})
        at = path[-1].get("parent")
    began = _when(raw.get("create_time")) or datetime.now(UTC)
    chat = OldChat(CHATGPT, str(raw.get("conversation_id") or raw.get("id") or ""),
                   str(raw.get("title") or ""), began, began)
    last = began
    for node in reversed(path):
        message = node.get("message") or {}
        role = (message.get("author") or {}).get("role")
        about, content = message.get("metadata") or {}, message.get("content") or {}
        if (role not in ("user", "assistant") or about.get("is_visually_hidden_from_conversation")
                or content.get("content_type") not in ("text", "multimodal_text")
                or message.get("recipient", "all") != "all"):
            continue
        parts = [
            _said(part) if isinstance(part, str)
            else "(a picture)" if "image" in str((part or {}).get("content_type")) else
            _said((part or {}).get("text"))
            for part in content.get("parts") or [] if isinstance(part, (str, dict))
        ]
        words = "\n\n".join(part for part in parts if part)
        if words:
            last = max(last, _when(message.get("create_time")) or last)
            by = str(about.get("model_slug") or CHATGPT) if role == "assistant" else None
            chat.messages.append((role, words, last, by))
    return _finished(chat, _when(raw.get("update_time")))


def _from_claude(raw: dict[str, Any]) -> OldChat | None:
    every = raw.get("chat_messages")
    if not isinstance(every, list):
        return None
    every = [message for message in every if isinstance(message, dict)]
    by_id = {message.get("uuid"): message for message in every}
    if every and any(message.get("parent_message_uuid") in by_id for message in every):
        path, message, seen = [], every[-1], set()
        while message is not None and message.get("uuid") not in seen:
            seen.add(message.get("uuid"))
            path.append(message)
            message = by_id.get(message.get("parent_message_uuid"))
        every = path[::-1]
    began = _when(raw.get("created_at")) or datetime.now(UTC)
    chat = OldChat(CLAUDE, str(raw.get("uuid") or ""), str(raw.get("name") or ""), began, began)
    last = began
    for message in every:
        role = {"human": "user", "assistant": "assistant"}.get(str(message.get("sender")))
        blocks = [block for block in message.get("content") or [] if isinstance(block, dict)]
        words = "\n\n".join(
            part for part in (_said(b.get("text")) for b in blocks if b.get("type") == "text")
            if part
        ) or _said(message.get("text"))
        names = [
            str(file.get("file_name")) for kind in ("attachments", "files")
            for file in message.get(kind) or [] if isinstance(file, dict) and file.get("file_name")
        ]
        if names:
            words = f"(with {', '.join(dict.fromkeys(names))})\n\n{words}".strip()
        if role and words:
            last = max(last, _when(message.get("created_at")) or last)
            chat.messages.append((role, words, last, CLAUDE if role == "assistant" else None))
    return _finished(chat, _when(raw.get("updated_at")))


def _old_chat(raw: Any) -> OldChat | None:
    if not isinstance(raw, dict):
        return None
    try:
        return _from_chatgpt(raw) or _from_claude(raw)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def read(file: IO[bytes]) -> Iterator[OldChat | None]:
    """The chats in ``file``; None for one that cannot be read."""

    room = [_MOST_TEXT]
    for archive, name in _streams(file):
        if archive is None:
            file.seek(0)
        stream = archive.open(name) if archive is not None else file
        try:
            for raw in _items(stream, room):
                yield _old_chat(raw)
        except (zipfile.BadZipFile, EOFError, OSError, RuntimeError) as exc:
            raise NotOldChats(
                "This file is damaged. Download it again, then choose it here."
            ) from exc
        finally:
            if archive is not None:
                stream.close()


# --------------------------------------------------------------------------- keeping them


def initialize_old_chat_tables() -> None:
    db = SessionLocal()
    try:
        _table(db)
        db.commit()
    finally:
        db.close()


def _table(db) -> None:
    db.execute(text(
        "CREATE TABLE IF NOT EXISTS old_chats ("
        " source TEXT NOT NULL, their_id TEXT NOT NULL,"
        " chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,"
        " PRIMARY KEY (source, their_id)) WITHOUT ROWID"
    ))
    # Deleting a chat looks for it here.
    db.execute(text("CREATE INDEX IF NOT EXISTS ix_old_chats_chat ON old_chats (chat_id)"))


def _folder(db, source: str) -> int:
    name = f"From {source}"
    found = db.scalar(
        select(Project.id).where(Project.name == name, Project.status == ProjectStatus.ACTIVE)
    )
    if found is None:
        found = AppStore(db).create_project(
            name, f"Chats brought in from {source}. Search chats finds every one of them.", 1
        ).id
    return found


def bring_in(file: IO[bytes]) -> Iterator[dict[str, Any]]:
    """Add the chats in ``file``, saying how far it is now and then, and at the end."""

    count = {"brought": 0, "here_already": 0, "empty": 0, "unreadable": 0}
    folders: dict[str, int] = {}
    db = SessionLocal()
    try:
        _table(db)
        here = db.execute(text("SELECT source, their_id FROM old_chats"))
        known = {(row[0], row[1]) for row in here}
        for old in read(file):
            if old is None or not old.their_id:
                count["unreadable"] += 1
                continue
            if not old.messages:
                count["empty"] += 1
                continue
            if (old.source, old.their_id) in known:
                count["here_already"] += 1
                continue
            if old.source not in folders:
                folders[old.source] = _folder(db, old.source)
            title = " ".join(old.title.split()) or " ".join(old.messages[0][1].split())
            chat = Chat(title=title[:160] or "Old chat", project_id=folders[old.source],
                        created_at=old.began, updated_at=old.ended)
            db.add(chat)
            db.flush()
            db.add_all(
                ChatMessage(chat_id=chat.id, role=role, content=words, created_at=when,
                            provider_name=old.source if role == "assistant" else None,
                            model_name=by)
                for role, words, when, by in old.messages
            )
            db.execute(text("INSERT INTO old_chats VALUES (:source, :theirs, :chat)"),
                       {"source": old.source, "theirs": old.their_id, "chat": chat.id})
            known.add((old.source, old.their_id))
            count["brought"] += 1
            if count["brought"] % _COMMIT_EVERY == 0:
                # Now and then, so that whatever else Neo writes meanwhile gets its turn.
                db.commit()
                yield {"type": "progress", **count}
        db.commit()
    finally:
        db.close()
    yield {"type": "done", "sources": sorted(folders), **count}
