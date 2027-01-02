"""A chat's own copy of a folder, and the way its changes get into the person's folder.

Two chats that work in one folder get in each other's way. So a chat can have a copy, and the
person brings what it changed into their folder when they like it, or takes it out again.

The folder is written to in one way only, for bringing in and for taking out alike: the whole
list is compared with what is there, the bytes before and after are stored, a record says what
is about to happen, and only then are the files exchanged one by one. If anything goes wrong,
or Neo is closed in between, the same record puts everything back. So the folder has all of it
or none of it.

While that happens, and only then, no task can start in that folder; and it does not begin
while one is running there. Both are decided inside one database transaction.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from concurrent.futures import Future
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import cache, partial
from pathlib import Path, PurePosixPath

from app.core.config import active_profile_storage_dir, get_settings
from app.core.paths import (
    is_reparse_point,
    is_within,
    private_dir_mode,
    remove_tree,
    restrict_to_owner,
)
from app.services import waiting
from app.services.agent_core import store
from app.services.agent_core.copy_files import (
    EARLIER,
    Base,
    Changes,
    CopyError,
    Entry,
    Item,
    changes,
    follow,
    make,
    read,
    state,
)
from app.services.agent_core.delivery import FileChange
from app.services.git.executor import git_available, run_git
from app.services.isolation import fs_ops, launch, safe_fs
from app.services.profile_accounts import active_profile
from app.services.repos import store as repos_store
from app.services.repos.safety import prepare_managed_root, validate_live_root
from app.services.repos.scanner import IGNORED_DIRS

_LOG = logging.getLogger(__name__)

#: How long a task waits for Neo to finish writing into its folder before it is refused.
WAIT_SECONDS = 30.0
#: A copy nobody used for this long, with nothing left to bring in, gives its space back.
QUIET = timedelta(days=3)
_WORKING = ("queued", "running", "waiting_approval")
#: One file of a record: path, then hash and permissions before, then after. None is "no file".
_File = tuple[str, str | None, int | None, str | None, int | None]
#: Records that keep a folder and a copy to themselves.
_INTERRUPTED = ("writing", "written", "stuck")
_HOLDING = ("held", *_INTERRUPTED)
_ACTIVE: set[str] = set()
_ROLLBACK: dict[str, tuple[list[_File], list[str]]] = {}
_UNRELEASED: dict[str, set[str]] = {}
_LOCK = threading.Lock()
_PENDING: dict[str, Future] = {}
_IGNORES: dict[str, tuple[tuple, dict[str, bool]]] = {}
COPY_CHANGED = "This chat no longer works in a copy. Look where it works now, then send it again."
_PROCESS = str(uuid.uuid4())

_BUSY = "Neo is changing files in this folder right now. Try again in a moment."
_GONE = "The folder this copy was made from is not there any more, or was replaced."

PERSON_ONLY = "Only you can bring changes in or undo them. Use the copy above the message box."

#: What a chat with a copy tells the AI.
FOR_THE_AI = (
    "You are working in a copy that may lack the folder's history, private files and installed "
    "packages. Changes reach the person's folder only when they bring them in."
)


def instructions(copy: dict) -> str:
    text = FOR_THE_AI
    if not launch.sandbox_available():
        text += " On this computer, Neo cannot run commands or tests in a copy."
    left = json.loads(copy["left_out_json"])
    if not left.get("count"):
        return text
    names = json.dumps(left["names"], ensure_ascii=False)
    return f"{text}\nLeft out ({left['count']}, names only): {names}"


def without_folder(copy: dict, text: str) -> str:
    path = copy["folder_path"]
    for spelling in {path, path.replace("\\", "/"), json.dumps(path)[1:-1]}:
        text = re.sub(re.escape(spelling), ".", text, flags=re.IGNORECASE)
    return text


def child_environment(copy: dict, env: dict[str, str]) -> dict[str, str]:
    clean = {}
    for key, value in env.items():
        if key.upper() == "PATH":
            value = os.pathsep.join(
                part for part in value.split(os.pathsep)
                if part and without_folder(copy, part) == part
            )
        if without_folder(copy, value) == value:
            clean[key] = value
    return clean


def initialize_tables() -> None:
    conn = store._connect()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS workspace_copies (
                id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL UNIQUE,
                folder_repo_id TEXT NOT NULL, folder_path TEXT NOT NULL,
                folder_identity TEXT NOT NULL, state TEXT NOT NULL,
                left_out_json TEXT NOT NULL DEFAULT '{}', process TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workspace_copy_writes (
                id TEXT PRIMARY KEY, copy_id TEXT NOT NULL, folder_path TEXT NOT NULL,
                kind TEXT NOT NULL, state TEXT NOT NULL, process TEXT NOT NULL,
                files_json TEXT NOT NULL DEFAULT '[]', folders_json TEXT NOT NULL DEFAULT '{}',
                undoes TEXT, note_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,
                reached INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


# --- records ------------------------------------------------------------------


@contextmanager
def _alone() -> Iterator[sqlite3.Connection]:
    """One transaction that nobody else's can come between."""

    conn = store._connect()
    try:
        # What is deleted here names files of the person's, so it leaves the disk as well.
        conn.execute("PRAGMA secure_delete=ON")
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _rows(sql: str, params: Iterable = ()) -> list[dict]:
    conn = store._connect()
    try:
        return [dict(row) for row in conn.execute(sql, tuple(params)).fetchall()]
    finally:
        conn.close()


def _run(sql: str, params: Iterable = ()) -> None:
    with _alone() as conn:
        conn.execute(sql, tuple(params))


def _marks(values: Iterable) -> str:
    return ", ".join("?" for _ in values)


def of_chat(chat_id: int | None) -> dict | None:
    if chat_id is None:
        return None
    found = _rows("SELECT * FROM workspace_copies WHERE chat_id = ?", (chat_id,))
    return found[0] if found else None


def of_repo(repo_id: str | None) -> dict | None:
    found = _rows("SELECT * FROM workspace_copies WHERE id = ?", (repo_id or "",))
    return found[0] if found else None


def _overlap(one: str, other: str) -> bool:
    if not one or not other:
        return False
    first, second = Path(one), Path(other)
    return is_within(first, second) or is_within(second, first)


def _live_path(conn: sqlite3.Connection, repo_id: str | None) -> str:
    row = conn.execute(
        "SELECT workspace_path FROM workspace_repos WHERE id = ? AND access = 'live'",
        (repo_id or "",),
    ).fetchone()
    return str(row["workspace_path"]) if row else ""


class FolderChoice(CopyError):
    def __init__(self) -> None:
        super().__init__("Another task is working in this folder.", code="folder_busy")


def check_copy(chat_id: int, expected: str | None) -> None:
    if expected is not None and (of_chat(chat_id) or {}).get("id") != expected:
        raise CopyError(COPY_CHANGED, code="changed")


def _release(records: list[str]) -> None:
    try:
        _run(
            f"DELETE FROM workspace_copy_writes WHERE state = 'held' AND id IN ({_marks(records)})",
            records,
        )
    except Exception:
        _UNRELEASED.setdefault(store._db_path(), set()).update(records)
        raise
    if previous := _UNRELEASED.get(store._db_path()):
        previous.difference_update(records)


def _finish_first(copy_id: str, folder: str) -> None:
    if previous := _UNRELEASED.get(store._db_path()):
        _release(list(previous))
    for row in _rows(
        f"SELECT * FROM workspace_copy_writes WHERE state IN ({_marks(_INTERRUPTED)})",
        _INTERRUPTED,
    ):
        if row["copy_id"] == copy_id or _overlap(folder, row["folder_path"]):
            _try_recover(row)
            if row["id"] not in _ACTIVE:
                remaining = _rows(
                    "SELECT * FROM workspace_copy_writes WHERE id = ?", (row["id"],)
                )
                if remaining and remaining[0]["state"] in _INTERRUPTED:
                    _refuse_hold(remaining[0])


def _refuse_hold(row: sqlite3.Row | dict) -> None:
    if row["state"] in _INTERRUPTED and row["id"] not in _ACTIVE:
        name = Path(row["folder_path"]).name
        raise CopyError(
            f"Neo was interrupted while it changed files in {name}. "
            "Connect that folder again, and Neo puts them right.", code="unfinished",
        )
    raise CopyError(_BUSY, code="busy")


def check_free(conn: sqlite3.Connection, repo_id: str | None) -> None:
    """Refuse a task where Neo is writing. Called inside the transaction that adds the task."""

    if not repo_id:
        return
    path = _live_path(conn, repo_id)
    for row in conn.execute(
        f"SELECT id, copy_id, folder_path, state FROM workspace_copy_writes WHERE state IN "
        f"({_marks(_HOLDING)})",
        _HOLDING,
    ).fetchall():
        if row["copy_id"] == repo_id or _overlap(path, row["folder_path"]):
            _refuse_hold(row)


def wait_until_free(repo_id: str | None) -> None:
    """Bringing in takes a moment. A task that starts just then waits for it."""

    until = time.monotonic() + WAIT_SECONDS
    while repo_id:
        conn = store._connect()
        try:
            _finish_first(repo_id, _live_path(conn, repo_id))
            check_free(conn, repo_id)
            return
        except CopyError as exc:
            if exc.code != "busy" or time.monotonic() > until:
                raise
        finally:
            conn.close()
        time.sleep(0.1)


def folder_is_busy(
    repo_id: str, *, but_chat: int | None = None, conn: sqlite3.Connection | None = None,
) -> bool:
    """Whether another chat's task is working in this folder, or in one inside or around it."""

    if conn is None:
        db = store._connect()
        try:
            return folder_is_busy(repo_id, but_chat=but_chat, conn=db)
        finally:
            db.close()
    path = _live_path(conn, repo_id)
    return bool(path) and any(
        chat != but_chat and _overlap(path, _live_path(conn, repo))
        for repo, chat in _at_work(conn)
    )


def _at_work(conn: sqlite3.Connection) -> list[tuple[str, int | None]]:
    """Folder and chat of every task that may still write something."""

    from app.services.agent_core import worker

    # Stopping can leave a final write in progress. A worker only notifying the
    # queue has finished writing and must not block the next task it starts.
    ending = sorted(run for run in worker.active_ids() if worker.is_active(run))
    rows = conn.execute(
        "SELECT repo_id, chat_id FROM workspace_agent_sessions WHERE repo_id IS NOT NULL AND "
        f"(status IN ({_marks(_WORKING)}) OR id IN ({_marks(ending)}))",
        (*_WORKING, *ending),
    ).fetchall()
    return [(str(row["repo_id"]), row["chat_id"]) for row in rows]


def _begin(copy_id: str, folder: str, kind: str, *, undoes: str | None = None) -> str:
    """Take the folder and the copy, or say who has them."""

    if kind not in {"leave", "rest"}:
        _finish_first(copy_id, folder)
    elif previous := _UNRELEASED.get(store._db_path()):
        _release(list(previous))
    record = store.new_id()
    with _alone() as conn:
        for row in conn.execute(
            "SELECT id, copy_id, folder_path, state, kind FROM workspace_copy_writes"
            f" WHERE state IN ({_marks(_HOLDING)})",
            _HOLDING,
        ).fetchall():
            if kind == row["kind"] == "follow" and row["copy_id"] != copy_id:
                continue
            if row["copy_id"] == copy_id or _overlap(folder, row["folder_path"]):
                if kind == "leave" and row["state"] in _INTERRUPTED and row["id"] not in _ACTIVE:
                    continue
                _refuse_hold(row)
        for repo_id, _chat in _at_work(conn):
            if repo_id == copy_id:
                raise CopyError(
                    "This chat is still working. Wait until it is done, or stop it.",
                    code="working",
                )
            if folder and _overlap(folder, _live_path(conn, repo_id)):
                raise CopyError(
                    "Another task is working in your folder. Try again when it is done.",
                    code="folder_busy",
                )
        conn.execute(
            "INSERT INTO workspace_copy_writes"
            " (id, copy_id, folder_path, kind, state, process, undoes, created_at)"
            " VALUES (?, ?, ?, ?, 'held', ?, ?, ?)",
            (record, copy_id, folder, kind, _PROCESS, undoes, store.now_iso()),
        )
    return record


@contextmanager
def _holding(
    copy_id: str, folder: str, kind: str, *, undoes: str | None = None
) -> Iterator[str]:
    """Hold both for as long as the block runs. What was written stays on record."""

    record = _begin(copy_id, folder, kind, undoes=undoes)
    _ACTIVE.add(record)
    try:
        yield record
    finally:
        _ACTIVE.discard(record)
        _release([record])


@contextmanager
def folder_held(repo_id: str) -> Iterator[None]:
    """For anything else that writes into a person's folder on their word, such as an undo."""

    conn = store._connect()
    try:
        path = _live_path(conn, repo_id)
    finally:
        conn.close()
    _finish_first(repo_id, path)
    record = store.new_id()
    with _alone() as conn:
        check_free(conn, repo_id)
        conn.execute(
            "INSERT INTO workspace_copy_writes"
            " (id, copy_id, folder_path, kind, state, process, created_at)"
            " VALUES (?, '', ?, 'other', 'held', ?, ?)",
            (record, path, _PROCESS, store.now_iso()),
        )
    try:
        yield
    finally:
        _release([record])


# --- places -------------------------------------------------------------------


def _store_dir(copy_id: str) -> Path:
    """Where the base lives: in the profile's own storage, which no task may open."""

    storage = active_profile_storage_dir.get()
    root = Path(storage) if storage else Path(get_settings().workspace_repos_dir).parent
    place = root / "copies"
    place.mkdir(parents=True, exist_ok=True, mode=private_dir_mode())
    restrict_to_owner(place)
    return place / copy_id


def _base(copy_id: str) -> Base:
    return Base(_store_dir(copy_id))


def _work(copy_id: str) -> Path:
    return Path(get_settings().workspace_repos_dir).resolve() / copy_id


def _identity(folder: Path) -> tuple[int, int]:
    return tuple(safe_fs.root_identity(folder))


def _folder(copy: dict) -> tuple[Path, tuple[int, int]]:
    """The person's folder, if it still is the one the copy was made from."""

    folder = Path(copy["folder_path"])
    remembered = tuple(json.loads(copy["folder_identity"]))
    try:
        validate_live_root(str(folder))
        if _identity(folder) != remembered:
            raise CopyError(_GONE, code="gone")
    except (OSError, ValueError) as exc:
        raise CopyError(_GONE, code="gone") from exc
    return folder, remembered


def _ready(chat_id: int) -> dict:
    copy = of_chat(chat_id)
    if copy is None or copy["state"] not in {"ready", "resting"}:
        raise CopyError("This chat has no copy.", code="none")
    return copy


def _carry_label(source: str, target: str, *paths: Path) -> None:
    """What may be read only here stays so when it is copied."""

    storage = active_profile_storage_dir.get()
    if not storage:
        return
    from app.services.disclosure import public
    from app.services.disclosure.artifacts import ArtifactLabels

    labels = ArtifactLabels(Path(storage) / "artifact-labels.json")
    identities = []
    for path in paths:
        info = path.stat()
        identities.append(f"folder:{info.st_dev}:{info.st_ino}")
    if labels.get(f"repo:{target}").is_unknown():
        labels.raise_label(f"repo:{target}", public(f"workspace:{target}"))
    inherited = labels.get(f"repo:{source}")
    if inherited.is_private() or (
        inherited.is_unknown() and inherited.reason != "no_artifact_record"
    ):
        for name in (f"repo:{target}", *identities):
            labels.raise_label(name, inherited)


def _check_history(work: Path) -> None:
    git = work / ".git"
    for path in (work, git, git / "objects", git / "objects/info", git / "refs", git / "info"):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path in (work, git):
                raise
            continue
        if not stat.S_ISDIR(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("The copy's Git folder is not a plain folder.")
    for path in (git / "commondir", git / "objects/info/alternates"):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise ValueError("The copy shares Git files with another folder.")
    for name in (".git/config", ".git/config.worktree"):
        try:
            config = safe_fs.read_file(work, name, max_bytes=1024 * 1024)
        except FileNotFoundError:
            continue
        # An included config can redirect the worktree just as a local setting can.
        if re.search(
            rb"(?im)^\s*(?:\[include(?:if)?\b|(?:\[core\]\s*|core\.)?worktree\b)",
            config.removeprefix(b"\xef\xbb\xbf"),
        ):
            raise ValueError("The copy's Git settings may point outside it.")


def _own_history(work: Path, *, first: bool = False) -> None:
    """A small repository of the copy's own, so that coding engines can work in it.

    It knows nothing about the folder, and losing it costs nothing: what changed is found by
    comparing files, not by asking git.
    """

    if not git_available():
        return
    try:
        first = first or not os.path.lexists(work / ".git")
        if first:
            safe_fs.mkdir(work, ".git")
        _check_history(work)
        git = partial(run_git, work, bind_worktree=True)
        if first:
            git(["init", "--template="])
            git(["config", "--local", "user.name", "Neo"])
            git(["config", "--local", "user.email", "neo@localhost"])
            names = sorted(IGNORED_DIRS - {".git"})
            safe_fs.write_text(work, ".git/info/exclude", "\n".join([*names, EARLIER, ""]))
        git(["add", "-f" if first else "-A", "--", "."])
        if first or git(["status", "--porcelain=v1"]).stdout:
            git(["commit", "--allow-empty", "--no-gpg-sign", "-m", "Starting files"])
    except (OSError, RuntimeError, ValueError):
        _LOG.warning("copy_history_failed", exc_info=True)


# --- making, following, leaving -----------------------------------------------


def start(chat_id: int, folder_repo_id: str) -> dict:
    """Give this chat a copy of the folder. The one it has is as good."""

    if (active_profile() or {}).get("is_guest"):
        raise CopyError("Sign in to a profile to work in a copy.")
    repo = repos_store.get_repo(folder_repo_id)
    if repo is None or repo.get("access") != repos_store.LIVE:
        raise CopyError("Only a folder on this computer can be copied.")
    copy = of_chat(chat_id)
    if copy is not None:
        if copy["folder_repo_id"] != folder_repo_id:
            raise CopyError("This chat already works in a copy of another folder.")
        if copy["state"] == "ready":
            _finish_first(copy["id"], copy["folder_path"])
            return copy
        if copy["state"] != "resting":
            raise CopyError("The copy is being made. Try again in a moment.", code="busy")
    _let_others_rest(chat_id)
    _finish_first(copy["id"] if copy else folder_repo_id, repo["workspace_path"])
    folder = validate_live_root(repo["workspace_path"])
    root = Path(get_settings().workspace_repos_dir)
    prepare_managed_root(root)
    copy_id = copy["id"] if copy else store.new_id()
    with _holding(copy_id, "", "make"):
        _enter(copy, copy_id, chat_id, repo, folder)
        work, base = _work(copy_id), _base(copy_id)
        try:
            _empty(work)
            work.mkdir(mode=private_dir_mode())
            base.blobs.mkdir(parents=True, exist_ok=True)
            _carry_label(folder_repo_id, copy_id, work)
            left = make(folder, work, base)
            _own_history(work, first=True)
        except BaseException:
            if copy is None:
                _remove(copy_id)
            else:
                _empty(work)
                _run("UPDATE workspace_copies SET state = 'resting' WHERE id = ?", (copy_id,))
            raise
        _run(
            "UPDATE workspace_copies SET state = 'ready', left_out_json = ? WHERE id = ?",
            (json.dumps({"count": left.count, "names": left.names}), copy_id),
        )
    return of_chat(chat_id) or {}


def _enter(copy: dict | None, copy_id: str, chat_id: int, repo: dict, folder: Path) -> None:
    """Record that this copy is being made, before anything of it is."""

    now, identity = store.now_iso(), json.dumps(_identity(folder))
    busy = CopyError("The copy is being made. Try again in a moment.", code="busy")
    with _alone() as conn:
        if copy is not None:
            again = conn.execute(
                "UPDATE workspace_copies SET state = 'refilling', folder_path = ?,"
                " folder_identity = ?, process = ? WHERE id = ? AND state = 'resting'",
                (str(folder), identity, _PROCESS, copy_id),
            )
            if again.rowcount != 1:
                raise busy
            return
        conn.execute(
            "INSERT INTO workspace_repos (id, name, original_path, workspace_path, access,"
            " status, created_at, updated_at) VALUES (?, ?, ?, ?, 'copy', 'ready', ?, ?)",
            (copy_id, repo["name"], f"copy:{copy_id}", str(_work(copy_id)), now, now),
        )
        try:
            conn.execute(
                "INSERT INTO workspace_copies (id, chat_id, folder_repo_id, folder_path,"
                " folder_identity, state, process, created_at)"
                " VALUES (?, ?, ?, ?, ?, 'making', ?, ?)",
                (copy_id, chat_id, repo["id"], str(folder), identity, _PROCESS, now),
            )
        except sqlite3.IntegrityError as exc:
            raise busy from exc


def for_task(chat_id: int | None) -> str | None:
    """The copy a new task of this chat works in, brought up to date first."""

    copy = of_chat(chat_id)
    if copy is None:
        return None
    until = time.monotonic() + 10
    while True:
        try:
            return _for_task(copy)
        except CopyError as exc:
            if exc.code != "busy" or time.monotonic() >= until:
                raise
            time.sleep(0.1)
            current = of_chat(chat_id)
            if not current or current["id"] != copy["id"]:
                raise CopyError(COPY_CHANGED, code="changed") from exc
            copy = current


def _for_task(copy: dict) -> str:
    if copy["state"] == "resting":
        start(int(copy["chat_id"]), copy["folder_repo_id"])
        return copy["id"]
    if copy["state"] != "ready":
        raise CopyError("The copy is being made. Try again in a moment.", code="busy")
    try:
        with _holding(copy["id"], copy["folder_path"], "follow"):
            folder, _known = _folder(copy)
            work = _work(copy["id"])
            _carry_label(copy["folder_repo_id"], copy["id"], work)
            if follow(folder, work, _base(copy["id"]), needed=partial(_needed, copy["id"])):
                _own_history(work)
    except CopyError as exc:
        # A folder that is in use or away is no reason not to work in the copy.
        if exc.code not in {"folder_busy", "gone"}:
            raise
    return copy["id"]


def _empty(work: Path) -> None:
    if work.exists() or work.is_symlink():
        remove_tree(work)
    if work.exists():
        raise CopyError("Neo could not remove the old copy. Close programs that use it.")


def _remove(copy_id: str) -> None:
    """Everything of a copy: files, base, stored bytes, records. Can be done again."""

    _IGNORES.pop(copy_id, None)
    _run("UPDATE workspace_copies SET state = 'leaving' WHERE id = ?", (copy_id,))
    for _, path, _meta in _private_runs(copy_id):
        _empty(path)
    _empty(_work(copy_id))
    kept = _store_dir(copy_id)
    if kept.exists():
        remove_tree(kept)
    with _alone() as conn:
        conn.execute("DELETE FROM workspace_copy_writes WHERE copy_id = ?", (copy_id,))
        conn.execute("DELETE FROM workspace_copies WHERE id = ?", (copy_id,))
        used = conn.execute(
            "SELECT 1 FROM workspace_agent_sessions WHERE repo_id = ? LIMIT 1", (copy_id,)
        ).fetchone()
        if used:
            conn.execute("UPDATE workspace_repos SET deleted = 1 WHERE id = ?", (copy_id,))
        else:
            conn.execute("DELETE FROM workspace_repos WHERE id = ?", (copy_id,))


def _let_others_rest(chat_id: int) -> None:
    """Copies whose work is all in the folder give their space back. What an undo needs stays."""

    lately = (datetime.now(UTC) - QUIET).isoformat()
    for copy in _rows(
        "SELECT * FROM workspace_copies WHERE state = 'ready' AND chat_id != ? AND created_at < ?"
        " AND NOT EXISTS (SELECT 1 FROM workspace_agent_sessions AS task"
        " WHERE task.repo_id = workspace_copies.id AND task.updated_at > ?)",
        (chat_id, lately, lately),
    ):
        try:
            with _holding(copy["id"], "", "rest"):
                work, base = _work(copy["id"]), _base(copy["id"])
                if undo_choices(copy["chat_id"]) or unfinished([copy["chat_id"]]):
                    continue
                _run("UPDATE workspace_copies SET state = 'resting' WHERE id = ?", (copy["id"],))
                _empty(work)
                base.save({})
                base.tidy(_needed(copy["id"]))
        except (CopyError, OSError, ValueError):
            continue


def _needed(copy_id: str) -> set[str]:
    """The contents an undo would put back or take out."""

    return {
        digest
        for row in _rows(
            "SELECT files_json FROM workspace_copy_writes WHERE copy_id = ?"
            " AND state NOT IN ('held', 'taken_back')",
            (copy_id,),
        )
        for _path, before, _mode, after, _new_mode in json.loads(row["files_json"])
        for digest in (before, after)
        if digest
    }


# --- what the person sees -----------------------------------------------------


def _changes(copy: dict, *, exact: bool = False) -> Changes:
    if copy["state"] == "resting":
        return Changes()
    found = changes(_work(copy["id"]), _base(copy["id"]), exact=exact)
    unwanted = _named_by_gitignore(
        Path(copy["folder_path"]),
        [item.path for item in found.items if item.kind == "new" and not item.reason],
        copy_id="" if exact else copy["id"], ignores=found.ignores,
    )
    if unwanted:
        by_path = {item.path: item for item in found.items}
        for path in unwanted:
            item = by_path[path]
            if item.moved_from:
                item.reason = "The .gitignore of your folder leaves it out."
                by_path[item.moved_from].reason = (
                    f"It was moved to {path}, which cannot be brought in."
                )
        found.left_out += sorted(path for path in unwanted if not by_path[path].moved_from)
        found.items = [
            item for item in found.items if item.path not in unwanted or item.moved_from
        ]
    return found


def _named_by_gitignore(
    folder: Path, paths: list[str], *, copy_id: str = "", ignores: tuple = (),
) -> set[str]:
    if not paths or not git_available() or not (folder / ".git").exists():
        return set()
    answers: dict[str, bool] = {}
    if copy_id:
        folders = {parent for path in paths for parent in PurePosixPath(path).parents}
        names = {
            ".git/info/exclude", *(path for path, _ in ignores),
            *((parent / ".gitignore").as_posix() for parent in folders),
        }
        stamps = []
        for name in sorted(names):
            try:
                info = (folder / name).lstat()
            except OSError:
                stamps.append((name,))
            else:
                stamps.append((name, info.st_size, info.st_mtime_ns, info.st_ino))
        ignores = (ignores, tuple(stamps))
        with _LOCK:
            stamp, cached = _IGNORES.get(copy_id, ((), {}))
            if stamp == ignores:
                answers = cached
            _IGNORES[copy_id] = (ignores, answers)
    pending = [name for name in paths if name not in answers]
    # Leave room for Git's options, the environment and quoting on Windows.
    limit = 28000 if os.name == "nt" else min(os.sysconf("SC_ARG_MAX") // 2, 1024 * 1024)
    first = 0
    while first < len(pending):
        end, size = first, 0
        while end < len(pending) and size + len(os.fsencode(pending[end])) + 3 <= limit:
            size += len(os.fsencode(pending[end])) + 3
            end += 1
        some = pending[first:max(end, first + 1)]
        first += len(some)
        try:
            result = run_git(
                folder, ["-c", "core.quotePath=false", "check-ignore", "--no-index", "--", *some],
                check=False, raw_stdout=True,
            )
            if result.returncode not in {0, 1} or getattr(result, "truncated", False):
                raise RuntimeError("Git could not check the list.")
        except (OSError, RuntimeError, ValueError):
            _LOG.warning("copy_check_ignore_failed", exc_info=True)
            continue
        named = set(result.stdout.splitlines())
        answers.update((name, name in named) for name in some)
    return {name for name in paths if answers.get(name)}


def _shown(item: Item) -> dict:
    return {
        "path": item.path,
        "kind": "moved" if item.moved_from else item.kind,
        "from": item.moved_from,
        "reason": item.reason,
        "runnable": bool(
            item.after and item.after.exe and not (item.before and item.before.exe)
        ),
    }


def _list(found: Changes) -> list[dict]:
    moved = {item.moved_from for item in found.items}
    return [_shown(item) for item in found.items if item.path not in moved]


def status(chat_id: int, *, working: bool = False) -> dict | None:
    """The line above the message box: which folder, how much changed, what happened last."""

    copy = of_chat(chat_id)
    if copy is None:
        return None
    shown = {
        "repo_id": copy["id"],
        "folder_repo_id": copy["folder_repo_id"],
        "folder": PurePosixPath(Path(copy["folder_path"]).as_posix()).name,
        "state": copy["state"],
        "left_out": json.loads(copy["left_out_json"]),
        "changes": [],
        "last": _last(copy["id"]),
    }
    if not working and copy["state"] == "ready":
        key = copy["id"]
        with _LOCK:
            first = key not in _PENDING
            pending = _PENDING.setdefault(key, Future())
        if first:
            try:
                pending.set_result(_list(_changes(copy)))
            except BaseException as exc:
                pending.set_exception(exc)
            finally:
                with _LOCK:
                    _PENDING.pop(key)
        shown["changes"] = pending.result()
    return shown


def _last(copy_id: str) -> dict | None:
    rows = _rows(
        "SELECT * FROM workspace_copy_writes WHERE copy_id = ? AND kind IN ('bring', 'undo')"
        " AND state NOT IN ('held', 'writing', 'written') ORDER BY created_at DESC, rowid DESC"
        " LIMIT 1",
        (copy_id,),
    )
    if not rows:
        return None
    row = rows[0]
    files = json.loads(row["files_json"])
    return {
        "id": row["id"],
        "kind": row["kind"],
        "state": row["state"],
        "files": len(files),
        "removed": sum(file[3] is None for file in files),
        "note": json.loads(row["note_json"]),
        "at": row["created_at"],
        "undoable": row["kind"] == "bring" and row["state"] == "done",
    }


def undo_choices(chat_id: int) -> list[dict]:
    copy = of_chat(chat_id)
    if not copy:
        return []
    rows = _rows(
        "SELECT id, created_at, files_json FROM workspace_copy_writes"
        " WHERE copy_id = ? AND kind = 'bring' AND state = 'done'"
        " ORDER BY created_at DESC, rowid DESC", (copy["id"],)
    )
    return [
        {"id": row["id"], "at": row["created_at"],
         "files": [{"path": file[0]} for file in json.loads(row["files_json"])]}
        for row in rows
    ]


def _review_digest(copy: dict, found: Changes) -> str:
    return hashlib.sha256(f"{copy['id']}:{found.digest}".encode()).hexdigest()


def _reviewed(copy: dict, seen: str) -> Changes:
    found = _changes(copy, exact=True)
    if _review_digest(copy, found) != seen:
        raise CopyError(
            "The copy has changed since you looked. Look through the list again.",
            code="changed",
        )
    return found


def review(chat_id: int) -> dict:
    """Everything that would be brought in, compared with the folder as it is now."""

    copy = _ready(chat_id)
    found = _changes(copy, exact=True)
    try:
        folder, _known = _folder(copy)
        clashes = _compare(folder, found, set())[1]
    except CopyError as exc:
        clashes = [{"path": "", "reason": str(exc)}]
    return {
        "changes": _list(found),
        "left_out": found.left_out,
        "clashes": clashes,
        "digest": _review_digest(copy, found),
    }


def as_file_changes(chat_id: int) -> list[FileChange]:
    """The same list for the view that shows changed lines."""

    copy = _ready(chat_id)
    base, work, shown = _base(copy["id"]), _work(copy["id"]), []
    for item in _changes(copy).items:
        before = _text(base.bytes_of(item.before.sha)) if item.before and not item.reason else ""
        after = ""
        if item.after and not item.reason and ":" not in item.after.sha:
            try:
                after = _text(read(work, item.path)[0])
            except OSError:
                after = None
        status_ = {"new": "created", "changed": "modified"}.get(item.kind, "deleted")
        plain = before is not None and after is not None
        shown.append(
            FileChange(
                relative_path=item.path, original_relative_path=item.path, status=status_,
                drifted=bool(item.reason), reason=item.reason,
                managed_text=after if plain else "", original_text=before if plain else "",
            )
        )
    return shown


def _text(data: bytes) -> str | None:
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


# --- bringing in and taking out -----------------------------------------------

def _compare(
    folder: Path, found: Changes, leave: set[str]
) -> tuple[list[_File], list[dict]]:
    """What has to be written, and what gets in the way.

    A file the folder already has just like the copy is on the list with nothing to do.
    """

    files: list[_File] = []
    clashes: list[dict] = []
    current = cache(partial(state, folder))
    known = {item.path: item.before for item in found.items}
    for item in found.items:
        if item.reason or item.path in leave:
            continue
        old, new = item.before, item.after
        try:
            there = current(item.path)
            source = None
            if item.moved_from:
                source = current(item.moved_from) or (None, _last_mode(known[item.moved_from]))
        except (OSError, ValueError):
            clashes.append({"path": item.path, "reason": "Something else is in its place."})
            continue
        exe = bool(there and there[1] & 0o100)
        if (there is None) if new is None else (
            there is not None and there[0] == new.sha and exe == new.exe
        ):
            files.append((item.path, *(there or (None, None)), *(there or (None, None))))
            continue
        reason = ""
        if there is None:
            reason = "It was deleted in your folder." if old else ""
        elif old is None:
            reason = "Your folder already has a file with this name."
        elif there[0] != old.sha:
            reason = "It was changed in your folder too."
        elif exe != old.exe or there[1] > 0o777:
            reason = "Its permissions were changed in your folder."
        elif not safe_fs.writable(folder, item.path):
            reason = "It is write-protected in your folder."
        if reason:
            clashes.append({"path": item.path, "reason": reason})
            continue
        mode = (source or there or (None, 0o644))[1]
        if new is not None and new.exe != bool(mode & 0o100):
            mode = mode | (mode & 0o444) >> 2 if new.exe else mode & ~0o111
        files.append((
            item.path, there[0] if there else None, there[1] if there else None,
            new.sha if new else None, mode if new else None,
        ))
    return files, clashes


def _last_mode(entry: Entry | None) -> int:
    """The permissions a file had that is gone from the folder. Only the owner's if unknown."""

    seen = entry.folder_seen if entry else ()
    return seen[4] & 0o777 if len(seen) > 4 else 0o600


def bring(chat_id: int, *, seen: str, leave_out: Iterable[str] = ()) -> dict:
    """Put the changes the person has just looked at into their folder: all, or none."""

    copy = _ready(chat_id)
    with _holding(copy["id"], copy["folder_path"], "bring") as record:
        folder, identity = _folder(copy)
        found = _reviewed(copy, seen)
        leave = _whole_moves(found, set(leave_out))
        files, clashes = _compare(folder, found, leave)
        if clashes:
            raise CopyError(
                "Nothing was changed in your folder.", code="clash", files=clashes
            )
        if not files:
            raise CopyError("There is nothing to bring in.", code="nothing")
        base, work = _base(copy["id"]), _work(copy["id"])
        for path, before, _mode, new, _new_mode in files:
            if before:
                _keep_for_sure(base, folder, path, before)
            if new:
                _keep_for_sure(base, work, path, new)
        _carry_label(copy["id"], copy["folder_repo_id"], folder)
        gone = [path for path, _b, _m, new, _n in files if new is None]
        empty = [parent for parent in _folders_of(gone) if not (work / parent).is_dir()]
        _write(record, base, folder, identity, files, empty)
        _settle(record, base, _met(base, files))
    return {"files": len(files), "last": _last(copy["id"])}


def _whole_moves(found: Changes, leave: set[str]) -> set[str]:
    unknown = leave - {item.path for item in found.items}
    if unknown:
        raise CopyError("These files are not in the list: " + ", ".join(sorted(unknown)) + ".")
    for item in found.items:
        if item.moved_from and {item.path, item.moved_from} & leave:
            leave |= {item.path, item.moved_from}
    return leave


def _keep_for_sure(base: Base, root: Path, path: str, digest: str) -> None:
    """These bytes are on the disk before anything is written over them."""

    data = read(root, path)[0]
    if base.keep(data, sure=True) != digest:
        raise CopyError("A file changed while Neo looked at it. Try again.", code="changed")


def _folders_of(paths: Iterable[str]) -> list[str]:
    """Every folder above these paths, the deepest first."""

    found = {
        "/".join(PurePosixPath(path).parts[:depth])
        for path in paths
        for depth in range(1, len(PurePosixPath(path).parts))
    }
    return sorted(found, key=lambda folder: (-folder.count("/"), folder))


def _write(
    record: str, base: Base, folder: Path, identity: tuple[int, int], files: list[_File],
    empty: list[str],
) -> None:
    """Write the record, then the files. If one fails, put back what was written."""

    files.sort(key=lambda one: (one[3] is None, one[1] is not None, one[0]))
    made = [
        parent for parent in _folders_of(path for path, _b, _m, new, _n in files if new)
        if not os.path.lexists(folder / parent)
    ]
    _run(
        "UPDATE workspace_copy_writes SET state = 'writing', files_json = ?, folders_json = ?"
        " WHERE id = ?",
        (json.dumps(files), json.dumps({"made": made, "empty": empty}), record),
    )
    reached = 0
    try:
        with closing(store._connect()) as conn:
            for index, file in enumerate(files):
                with conn:
                    conn.execute(
                        "UPDATE workspace_copy_writes SET reached = ? WHERE id = ?",
                        (index + 1, record),
                    )
                reached = index + 1
                _exchange(base, folder, identity, file, temporary=_temporary(record, index))
                if file[3] is not None:
                    files[index] = (*file[:4], safe_fs.file_mode(folder, file[0]))
    except Exception as exc:
        _LOG.warning("copy_write_failed record=%s", record, exc_info=True)
        parents = set(_folders_of(file[0] for file in files[:reached]))
        if isinstance(exc, fs_ops.FSOperationRefused) and exc.reason == "untouched":
            reached -= 1
        attempted = files[:reached]
        made = [path for path in made if path in parents]
        try:
            _run(
                "UPDATE workspace_copy_writes SET state = 'stuck', files_json = ?,"
                " folders_json = ?, reached = ? WHERE id = ?",
                (json.dumps(attempted), json.dumps({"made": made}), reached, record),
            )
        except Exception:
            # A full disk can also stop us recording how far we got.
            _ROLLBACK[record] = attempted, made
            _LOG.warning("copy_progress_failed record=%s", record, exc_info=True)
        left = _put_back(
            record, base, folder, identity, attempted, made,
            kept=_why(exc) if "Neo kept both " in str(exc) else "",
        )
        if left:
            raise CopyError(
                "Neo could not finish, and could not put everything back. " + _why(exc),
                code="partly", files=left,
            ) from exc
        raise CopyError(
            "Neo could not write into your folder. Nothing was changed there. " + _why(exc),
            code="failed",
        ) from exc
    _run(
        "UPDATE workspace_copy_writes SET state = 'written', files_json = ? WHERE id = ?",
        (json.dumps(files), record),
    )


def _temporary(record: str, index: int) -> str:
    return f".neo-write-{record.replace('-', '')}-{index}"


def _why(exc: Exception) -> str:
    detail = exc.detail if isinstance(exc, fs_ops.FSOperationRefused) else ""
    if "Neo kept both " in str(exc):
        return "Neo kept both " + str(exc).split("Neo kept both ", 1)[1]
    if detail == "exists":
        return "A file with the same name appeared there just now."
    if detail == "busy" or "open in another program" in str(exc):
        return "The file is open in another program."
    if detail == "permission" or isinstance(exc, PermissionError):
        return "Neo is not allowed to write there."
    if detail == "full" or (isinstance(exc, OSError) and exc.errno == 28):
        return "The disk is full."
    return "A file may be open in another program."


def _holds(there: tuple[str, int] | None, file: _File, side: int) -> bool:
    return there == ((file[side], file[side + 1]) if file[side] is not None else None)


def _exchange(
    base: Base, folder: Path, identity: tuple[int, int], file: _File, *, temporary: str,
) -> None:
    path, before, mode, after, new_mode = file
    if before == after and mode == new_mode:
        return
    try:
        replacement = base.bytes_of(after) if after else None
        expected = base.bytes_of(before) if before else None
    except (CopyError, OSError) as exc:
        raise fs_ops.FSOperationRefused("Cannot read the saved file.", reason="untouched") from exc
    fs_ops.apply(
        folder, path, replacement=replacement, expected=expected,
        permission_mode=new_mode if after else None,
        exact=True, expected_mode=mode, identity=identity, temporary=temporary,
    )


def _resolve_file(
    base: Base, folder: Path, identity: tuple[int, int], file: _File, temporary: str,
    *, forward: bool,
) -> list[dict]:
    path, before, mode, after, new_mode = file
    back = f"{temporary}-back"
    notes = []
    if safe_fs.exists(folder, PurePosixPath(path).with_name(back)):
        reverse = (path, after, new_mode, before, mode)
        notes = _resolve_exchange(base, folder, identity, reverse, back, forward=True)
    result = _resolve_exchange(base, folder, identity, file, temporary, forward=forward)
    return notes or result


def _resolve_exchange(
    base: Base, folder: Path, identity: tuple[int, int], file: _File, temporary: str,
    *, forward: bool,
) -> list[dict]:
    """Restore a displaced save only when the target shows the exchange took place."""

    path, before, mode, after, _ = file
    safe_fs.recover_link(folder, path, temporary, identity)
    there = state(folder, path)
    temporary_path = PurePosixPath(path).with_name(temporary)
    aside = state(folder, str(temporary_path))
    changed = [{"path": path, "reason": "It was changed in the meantime."}]
    original, done = _holds(there, file, 1), _holds(there, file, 3)
    if aside is None:
        if original:
            return []
        if not done:
            return changed
        if not forward:
            _exchange(
                base, folder, identity, (path, after, file[4], before, mode),
                temporary=f"{temporary}-back",
            )
        return []

    staged = _holds(aside, file, 3)
    displaced = _holds(aside, file, 1)
    if not done and not staged and (not displaced or original) and after is not None:
        size = os.lstat(folder / temporary_path).st_size
        staged = hashlib.sha256(base.bytes_of(after)[:size]).hexdigest() == aside[0]
    discard = staged or (displaced and done and forward)
    kept = safe_fs.resolve_temporary(
        folder, path, temporary, identity, aside[0], discard=discard,
        keep=not done and (not displaced or there is not None), ours=after if done else None,
    )
    if kept:
        other = PurePosixPath(path).with_name(kept).as_posix()
        return [{"path": path, "reason": f"Neo kept both {path} and {other}."}]
    if (staged and original) or (not staged and displaced and done):
        return []
    return changed


def _put_back(
    record: str, base: Base, folder: Path, identity: tuple[int, int], files: list[_File],
    made: list[str], *, kept: str = "",
) -> list[dict]:
    left: list[dict] = []
    unsure = False
    for index in reversed(range(len(files))):
        file = files[index]
        try:
            left.extend(_resolve_file(
                base, folder, identity, file, _temporary(record, index), forward=False,
            ))
        except Exception as exc:
            _LOG.warning("copy_put_back_failed record=%s", record, exc_info=True)
            unsure = True
            left.append({"path": file[0], "reason": "Neo could not write it. " + _why(exc)})
    if kept:
        left.insert(0, {"path": files[-1][0], "reason": kept})
    _drop_empty(folder, identity, made)
    outcome = "stuck" if unsure else "partly" if left else "taken_back"
    _run(
        "UPDATE workspace_copy_writes SET state = ?, note_json = ?, files_json = ? WHERE id = ?",
        (outcome, json.dumps(left), json.dumps(files), record),
    )
    _ROLLBACK.pop(record, None)
    return left


def _drop_empty(folder: Path, identity: tuple[int, int], folders: list[str]) -> None:
    for relative in folders:
        try:
            safe_fs.remove_empty(folder, relative, identity)
        except OSError:
            continue


def _settle(record: str, base: Base, met: Iterable[tuple[str, Entry | None]]) -> None:
    """The folder has it now, so the base has it too. Can be done again after a crash."""

    row = _rows("SELECT * FROM workspace_copy_writes WHERE id = ?", (record,))[0]
    entries, work = base.load(), _work(row["copy_id"])
    met = dict(met)
    for path, entry in met.items():
        if entry is None:
            entries.pop(path, None)
            continue
        try:
            now, seen = read(work, path)[1:]
        except OSError:
            now, seen = None, ()
        same = now is not None and (now.sha, now.exe) == (entry.sha, entry.exe)
        entries[path] = Entry(entry.sha, entry.size, entry.exe, seen if same else ())
    base.save(entries)
    folders = json.loads(row["folders_json"])
    if row["state"] == "written" and folders.get("empty"):
        folder = Path(row["folder_path"])
        _drop_empty(folder, _identity(folder), folders["empty"])
    if row["kind"] == "bring":
        try:
            _clean_earlier(work, record, met)
        except (CopyError, OSError):
            _LOG.warning("copy_earlier_cleanup_failed record=%s", record, exc_info=True)
    _own_history(work)
    with _alone() as conn:
        conn.execute("UPDATE workspace_copy_writes SET state = 'done' WHERE id = ?", (record,))
        if row["undoes"]:
            conn.execute(
                "UPDATE workspace_copy_writes SET state = 'undone' WHERE id = ?", (row["undoes"],)
            )


def undo(chat_id: int, bring_id: str) -> dict:
    """Take out what was brought in, if the files are still as they were brought in."""

    copy = _ready(chat_id)
    with _holding(copy["id"], copy["folder_path"], "undo", undoes=bring_id) as record:
        rows = _rows(
            "SELECT * FROM workspace_copy_writes WHERE id = ? AND copy_id = ? AND kind = 'bring'"
            " AND state = 'done'",
            (bring_id, copy["id"]),
        )
        if not rows:
            raise CopyError("This can no longer be undone.", code="nothing")
        folder, identity = _folder(copy)
        base = _base(copy["id"])
        files: list[_File] = []
        clashes = []
        for file in json.loads(rows[0]["files_json"]):
            path, before, mode, after, new_mode = file
            if before == after and mode == new_mode:
                continue  # the folder had it already, so it was not brought in
            try:
                there = state(folder, path)
            except (OSError, ValueError):
                there = ("", 0)
            if _holds(there, file, 3):
                files.append((path, after, there[1] if there else None, before, mode))
            else:
                clashes.append({"path": path, "reason": "It was changed since."})
        if clashes:
            raise CopyError(
                "Nothing was changed in your folder.", code="clash", files=clashes
            )
        _write(record, base, folder, identity, files,
               json.loads(rows[0]["folders_json"]).get("made", []))
        _settle(record, base, _met(base, files))
    return {"files": len(files), "last": _last(copy["id"])}


def _met(base: Base, files: Iterable[_File]) -> list[tuple[str, Entry | None]]:
    """What the folder holds once a record is carried out, as the base writes it down."""

    return [
        (path, Entry(after, len(base.bytes_of(after)), bool((mode or 0) & 0o100))
         if after else None)
        for path, _before, _old, after, mode in files
    ]


# --- both sides changed -------------------------------------------------------


def combine(
    chat_id: int, paths: Iterable[str], *, seen: str, key: str | None = None,
) -> dict:
    """Start these files again from the folder's version, and keep the copy's beside it.

    The person's edit is what the work goes on from, so nothing the AI forgets can cost it.
    """

    copy = _ready(chat_id)
    wanted = set(paths)
    with _holding(copy["id"], copy["folder_path"], "combine"):
        folder, _known = _folder(copy)
        found = _reviewed(copy, seen)
        clashing = {clash["path"] for clash in _compare(folder, found, set())[1]} & wanted
        if not clashing:
            raise CopyError("These files no longer clash.", code="changed")
        work, base = _work(copy["id"]), _base(copy["id"])
        entries = base.load()
        _carry_label(copy["folder_repo_id"], copy["id"], work)
        number = 1
        while safe_fs.exists(work, f"{EARLIER}/{number}"):
            number += 1
        identity = _identity(work)
        lines = []
        replacements: list[tuple[Item, int | None, Entry | None]] = []
        for item in found.items:
            if item.path not in clashing:
                continue
            earlier = ""
            mode = None
            if item.after is not None:
                earlier = f"{EARLIER}/{number}/{item.path}"
                mode = safe_fs.file_mode(work, item.path)
                data, entry, _ = read(work, item.path)
                if entry.sha != item.after.sha:
                    raise CopyError("The file changed. Try again.", code="changed")
                safe_fs.exact_replace(work, earlier, data, None, None, mode, identity)
            if safe_fs.exists(folder, item.path):
                data, entry, _seen = read(folder, item.path)
                base.keep(data, sure=True)
                lines.append(f"- {item.path}" + (
                    f" (my earlier version: {earlier})" if earlier else " (I had deleted it)"
                ))
            else:
                entry = None
                lines.append(f"- {item.path} was deleted (my earlier version: {earlier})")
            replacements.append((item, mode, entry))

        text = (
            "These files were changed in my folder in the meantime. The copy now has the "
            "newest version of each. Make your changes to them again, and keep what is new in "
            "them:\n" + "\n".join(lines)
        )
        try:
            waiting.add(
                chat_id, {"prompt": text, "mode": "agent", "chat_copy": copy["id"]}, key=key,
            )
        except waiting.TooMany as exc:
            raise CopyError(str(exc), code="full") from exc
        for item, mode, entry in replacements:
            safe_fs.exact_replace(
                work, item.path, base.bytes_of(entry.sha) if entry else None,
                item.after.sha if item.after else None, mode,
                (0o755 if entry.exe else 0o644) if entry else None, identity,
            )
            if entry:
                entries[item.path] = entry
            else:
                entries.pop(item.path, None)
            # One by one: what is not reached yet stays on the list as a clash.
            base.save(entries)
        _own_history(work)
    return {"files": sorted(clashing), "text": text}


# --- deleting -----------------------------------------------------------------


def _private_runs(
    copy_id: str | None, chat_id: int | None = None,
) -> Iterator[tuple[str, Path, dict]]:
    from app.services.isolation.roots import data_root

    storage = active_profile_storage_dir.get()
    if not storage:
        return
    parent = data_root() / "workspaces" / Path(storage).name / "scoped"
    for row in _rows(
        "SELECT id, repo_id, status, external_meta_json FROM workspace_agent_sessions"
        " WHERE ((? IS NULL AND repo_id = ?) OR chat_id = ?)"
        " AND external_meta_json LIKE '%scoped_workspace%' ORDER BY id",
        (chat_id, copy_id, chat_id),
    ):
        if row["id"] in {"", ".", ".."} or Path(row["id"]).name != row["id"]:
            continue
        path = parent / row["id"]
        if is_reparse_point(parent) or is_reparse_point(path):
            raise CopyError("Neo cannot safely open the private task’s files.")
        for meta in json.loads(row["external_meta_json"]).values():
            if isinstance(meta, dict) and meta.get("scoped_workspace") == str(path):
                yield row["id"], path, {**meta, "repo": row["repo_id"], "state": row["status"]}
                break


def _metadata(root: Path) -> dict[str, tuple]:
    result = {}
    waiting = [root]
    while waiting:
        folder = waiting.pop()
        for name in sorted(os.listdir(folder)):
            path = folder / name
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode) and not is_reparse_point(path):
                waiting.append(path)
            else:
                result[path.relative_to(root).as_posix()] = (
                    info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino,
                )
    return result


def _earlier(work: Path) -> dict[str, tuple]:
    root = work / EARLIER
    if not os.path.lexists(root):
        return {}
    if is_reparse_point(root) or not root.is_dir():
        raise CopyError("Neo cannot safely open the earlier versions.")
    earlier = {}
    for name, meta in _metadata(root).items():
        digest = hashlib.sha256()
        if stat.S_ISREG(meta[0]):
            safe_fs.read_file(root, name, consume=digest.update)
        earlier[name] = (*meta, digest.hexdigest())
    return earlier


def _clean_earlier(work: Path, record: str, paths: Iterable[str]) -> None:
    replaced = _earlier(work)
    if not replaced:
        return
    identity = _identity(work)
    temporary = {path: _temporary(record, i) for i, path in enumerate(paths)}
    # A crash can leave an earlier version between the rename and the unlink.
    pending = {
        str(PurePosixPath(path).with_name(name)): path for path, name in temporary.items()
    }
    for earlier, meta in replaced.items():
        number, _, path = earlier.partition("/")
        if not number.isdecimal() or not stat.S_ISREG(meta[0]):
            continue
        prefix, _, saved = path.rpartition("-")
        if prefix in pending and saved == meta[-1]:
            original = pending[prefix]
            safe_fs.resolve_temporary(
                work, f"{EARLIER}/{number}/{original}", PurePosixPath(path).name,
                identity, saved, discard=True,
            )
        elif path in temporary:
            safe_fs.exact_replace(
                work, f"{EARLIER}/{earlier}", None, meta[-1],
                safe_fs.file_mode(work, f"{EARLIER}/{earlier}"), None, identity,
                temporary=f"{temporary[path]}-{meta[-1]}",
            )
    _drop_empty(work, identity, _folders_of(
        f"{EARLIER}/{earlier}" for earlier in replaced))


def keep_what_hangs_on(
    chat_id: int, message_ids: Iterable[int], discard: str | None = None
) -> None:
    """Before these messages go: a private task under one of them may have changed files nobody
    has taken. Its message has the only button that leads there."""

    under = set(message_ids)
    runs = {row["id"] for row in store.sessions_for_chat(chat_id)
            if row.get("anchor_message_id") in under}
    found = list(_private_work(None, chat_id, runs))
    digest = "|".join(mark for mark, _ in found)
    if found and digest != discard:
        files = [
            {"path": path, "chat_id": chat_id, "folder": "", "kind": "private"}
            for _, paths in found for path in paths or []
        ]
        raise CopyError(
            "These changes would be lost.", code="copy_work",
            files=[{"files": files, "digest": digest}],
        )


def take_back(chat_id: int, message_ids: list[int]) -> None:
    """These messages are gone, and so are the tasks under them, with what they did in private."""

    gone = set(message_ids)
    under = {row["id"] for row in store.sessions_for_chat(chat_id)
             if row.get("anchor_message_id") in gone}
    private = [path for run, path, _meta in _private_runs(None, chat_id) if run in under]
    if under:
        store.take_back_runs(chat_id, message_ids)
    for path in private:
        _empty(path)


def _private_work(
    copy_id: str | None, chat_id: int | None, only: set[str] | None = None,
) -> Iterator[tuple[str, list[str] | None]]:
    from app.services.agent_core import worker
    from app.services.agent_core.workspace import repo_root
    from app.services.disclosure.scoped_copy import executables
    from app.services.repos.migration import _manifest

    for run, path, meta in _private_runs(copy_id, chat_id):
        if only is not None and run not in only:
            continue
        try:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            if meta["state"] in _WORKING or worker.is_active(run):
                raise CopyError("Wait for the private task to finish, or stop it.", code="working")
            # Only noted for runs that began since Neo looks at it.
            known = meta.get("source_executables")
            runnable = set(executables(path)) if known is not None else set()
            try:
                after = _manifest(path, strict=True)
            except ValueError:
                metadata = _metadata(path)
                digest = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()
                yield f"{run}:{digest}", sorted(metadata)
                continue
        except OSError:
            yield f"{run}:unread", None
            continue
        encoded = json.dumps(after, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        turned = runnable ^ (set(known or ()) & set(after))
        if digest == meta.get("reviewed"):
            continue
        if digest == meta.get("source_manifest_hash") and not turned:
            continue
        try:
            before = _manifest(repo_root(meta["repo"]))
        except (ValueError, OSError):
            before = {}
        names = sorted(
            name for name in before.keys() | after.keys()
            if (before.get(name) != after.get(name) or name in turned)
            and not name.startswith(".git/")
        )
        if names:
            # A file that was changed already can become a program after the question was asked.
            named = json.dumps([names, sorted(runnable & set(after))])
            listing = hashlib.sha256(named.encode()).hexdigest()
            yield f"{run}:{digest}:{listing}", names


def unfinished(chat_ids: Iterable[int], *, deleting: bool = False) -> dict | None:
    """Work that exists only in these chats' copies, or None. The digest names exactly it."""

    files: list[dict] = []
    marks: list[str] = []
    for chat_id in sorted(set(chat_ids)):
        copy = of_chat(chat_id)
        if not copy and not deleting:
            continue
        name = Path(copy["folder_path"]).name if copy else ""
        incomplete = False
        for mark, paths in _private_work(copy and copy["id"], chat_id if deleting else None):
            marks.append(mark)
            if paths is None:
                incomplete = True
                files.append({
                    "path": "", "chat_id": chat_id, "folder": name,
                    "reason": "Neo could not look at everything in this private task.",
                })
                continue
            files.extend(
                {"path": path, "chat_id": chat_id, "folder": name, "kind": "private"}
                for path in paths
            )
        if not copy or copy["state"] != "ready":
            continue
        for row in _rows(
            "SELECT * FROM workspace_copy_writes WHERE copy_id = ?"
            f" AND state IN ({_marks(_INTERRUPTED)}) ORDER BY id",
            (copy["id"], *_INTERRUPTED),
        ):
            marks.append(hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest())
            files.extend(
                {"path": file[0], "folder": name, "chat_id": chat_id, "kind": "interrupted"}
                for file in json.loads(row["files_json"]) or [[""]]
            )
        earlier = _earlier(_work(copy["id"]))
        if earlier:
            marks.append(hashlib.sha256(json.dumps(earlier, sort_keys=True).encode()).hexdigest())
            files.extend(
                {"path": f"{EARLIER}/{path}", "folder": name, "chat_id": chat_id, "kind": "earlier"}
                for path in sorted(earlier)
            )
        found = _changes(copy, exact=True)
        if incomplete or found.unread or found.cut:
            for task in _rows(
                "SELECT id, updated_at FROM workspace_agent_sessions WHERE repo_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1", (copy["id"],),
            ):
                marks.append(f"{task['id']}:{task['updated_at']}")
        if found.unread or found.cut:
            reason = "Neo could not look at everything here"
            files.append({"path": "", "folder": name, "chat_id": chat_id, "reason": reason})
            marks.append(hashlib.sha256(reason.encode()).hexdigest())
        if found.items or found.unread or found.cut:
            files += [{**row, "folder": name, "chat_id": chat_id} for row in _list(found)]
            marks.append(f"{copy['id']}:{found.digest}")
    return {"files": files, "digest": "|".join(marks)} if files else None


def leave_profile(discard: str | None) -> None:
    rows = _rows(
        "SELECT chat_id FROM workspace_copies UNION SELECT chat_id FROM workspace_agent_sessions"
        " WHERE chat_id IS NOT NULL AND external_meta_json LIKE '%scoped_workspace%'"
    )
    leave([row["chat_id"] for row in rows], discard=discard, deleting=True)


def leave(
    chat_ids: Iterable[int], *, discard: str | None = None, deleting: bool = False
) -> None:
    """Remove these chats' copies. Work that is nowhere else needs the person's word for it."""

    chats = sorted(set(chat_ids))
    held: list[str] = []
    reserved: list[str] = []
    try:
        for chat_id in chats:
            copy = of_chat(chat_id)
            if copy is not None:
                held.append(_begin(copy["id"], "", "leave"))
                reserved.append(copy["id"])
        work = unfinished(chats, deleting=deleting)
        if work is not None and work["digest"] != discard:
            raise CopyError(
                "These changes would be lost.", code="copy_work", files=[work],
            )
        for copy_id in reserved:
            _remove(copy_id)
        if deleting:
            for chat_id in chats:
                for _, path, _meta in _private_runs(None, chat_id):
                    _empty(path)
    finally:
        if held:
            _release(held)


# --- after Neo was closed -----------------------------------------------------


def recover_safely() -> None:
    try:
        initialize_tables()
        recover()
    except Exception:
        _LOG.exception("copy_recovery_failed")


def recover() -> None:
    """Finish or take back what was going on when Neo was closed. Before any task can start."""

    if previous := _UNRELEASED.get(store._db_path()):
        _release(list(previous))
    _run(
        "DELETE FROM workspace_copy_writes WHERE state = 'held' AND process != ?", (_PROCESS,)
    )
    for row in _rows(
        f"SELECT * FROM workspace_copy_writes WHERE state IN ({_marks(_INTERRUPTED)})",
        _INTERRUPTED,
    ):
        _try_recover(row)
    for copy in _rows(
        "SELECT * FROM workspace_copies WHERE state NOT IN ('ready', 'resting')"
        " AND process != ?",
        (_PROCESS,),
    ):
        try:
            if copy["state"] == "refilling":
                _empty(_work(copy["id"]))
                _run("UPDATE workspace_copies SET state = 'resting' WHERE id = ?", (copy["id"],))
            else:
                _remove(copy["id"])
        except (CopyError, OSError):
            _LOG.warning("copy_removal_failed copy=%s", copy["id"], exc_info=True)


def _try_recover(row: dict) -> None:
    record = row["id"]
    with _LOCK:
        if record in _ACTIVE:
            return
        _ACTIVE.add(record)
    try:
        # Serialize the claim with leaving. All file operations run after this transaction.
        with _alone() as conn:
            current = conn.execute(
                "SELECT * FROM workspace_copy_writes WHERE id = ? AND NOT EXISTS"
                " (SELECT 1 FROM workspace_copy_writes WHERE copy_id = ? AND kind = 'leave'"
                " AND state = 'held')", (record, row["copy_id"]),
            ).fetchone()
        if current and current["state"] in _INTERRUPTED:
            _recover_one(dict(current))
    except Exception:
        _LOG.exception("copy_recovery_failed record=%s", record)
    finally:
        _ACTIVE.discard(record)


def _recover_one(row: dict) -> None:
    copy = of_repo(row["copy_id"])
    if copy is None:
        _run("DELETE FROM workspace_copy_writes WHERE id = ?", (row["id"],))
        return
    base = _base(copy["id"])
    files = [tuple(file) for file in json.loads(row["files_json"])]
    folder, identity = _folder(copy)
    record = row["id"]
    made = json.loads(row["folders_json"]).get("made", [])
    if record in _ROLLBACK:
        files, made = _ROLLBACK[record]
        _put_back(record, base, folder, identity, files, made)
        return
    forward = row["state"] != "stuck" and row["reached"] == len(files)
    files = files[:row["reached"]]
    if row["state"] == "writing":
        parents = set(_folders_of(file[0] for file in files))
        made = [path for path in made if path in parents]
    if forward:
        for index, file in enumerate(files):
            path = PurePosixPath(file[0])
            temporary = path.with_name(_temporary(record, index))
            if safe_fs.exists(folder, path.with_name(f"{temporary.name}-back")):
                forward = False
                break
            safe_fs.recover_link(folder, file[0], temporary.name, identity)
            aside = state(folder, temporary.as_posix())
            if (row["state"] == "writing" and not _holds(state(folder, file[0]), file, 3)) or (
                aside is not None and not _holds(aside, file, 1)
            ):
                forward = False
                break
    if not forward:
        _put_back(record, base, folder, identity, files, made)
        return
    notes = []
    for index, file in enumerate(files):
        notes.extend(_resolve_file(
            base, folder, identity, file, _temporary(record, index), forward=True,
        ))
    _run(
        "UPDATE workspace_copy_writes SET state = 'written', note_json = ? WHERE id = ?",
        (json.dumps(notes), record),
    )
    _settle(record, base, _met(base, files))
