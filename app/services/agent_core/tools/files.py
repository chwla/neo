"""File tools: read, list, glob, grep, create directories, write, edit, delete.

These are the agent's hands. Everything resolves through
``agent_core.workspace``, so containment is enforced in one place rather than
per tool, and neither tool knows which kind of workspace it is in: ``repo_root``
returns the managed copy or the user's own folder, and the same containment
rules apply to both.

The one place the difference shows is the journal. A write into a live folder is
a write to the user's real file, so it is bracketed by a snapshot -- what the
file held before, and what the run left in it -- which is what makes the change
list, the diff and undo possible. A managed copy needs none of that: the copy is
itself the before-image.
"""

from __future__ import annotations

import fnmatch
import io
import re
from pathlib import Path

from app.core import textio
from app.core.fs_errors import permission_message
from app.core.paths import is_reparse_point, walk_contained
from app.services.agent_core import journal
from app.services.agent_core.tools.base import AgentTool, ToolContext, ok
from app.services.agent_core.types import Evidence
from app.services.agent_core.workspace import WorkspaceError, is_live, repo_root, resolve
from app.services.isolation import safe_fs
from app.services.memory.credentials import PLACEHOLDER
from app.services.memory.outbound import OMITTED

MAX_READ_BYTES = 200_000
#: So much of one line at a time: an answer of a tool is cut in its middle above 16,000 letters.
MAX_PART_BYTES = 15_000
MAX_UTF16_BYTES = 50_000_000
#: So much of one file is searched, and so much of one line is looked at in one piece.
MAX_SEARCHED_BYTES = 500_000_000
MAX_LINE_BYTES = 1_000_000
MAX_MATCHES = 100
MAX_ENTRIES = 400
#: Text is what the agent can reason about; a binary blob would only burn
#: context. Detection is by NUL byte, which is how git decides the same thing.
_BINARY_PROBE = 8192


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            start = handle.read(_BINARY_PROBE)
    except OSError:
        return False
    if start[:2] in textio.UTF16_BOMS:  # half of such a text is zeros
        return "\x00" in start.decode("utf-16", errors="ignore")
    return b"\x00" in start


def _opened(path: Path):
    """The file to read from, as it is. Only UTF-16, which Windows PowerShell writes, is turned
    into UTF-8 first: its lines do not end where a line end stands in its bytes."""

    with path.open("rb") as handle:
        if handle.read(2) not in textio.UTF16_BOMS:
            return path.open("rb")
    if path.stat().st_size > MAX_UTF16_BYTES:
        raise WorkspaceError("That file is UTF-16 text and too large to read. Save it as UTF-8.")
    return io.BytesIO(textio.read_text(path).encode("utf-8", errors="replace"))


#: Not the person's own work, and thousands of files: a search that went through them gave a
#: hundred hits from packages and never came to the project. Looked through when they are named.
NOT_SEARCHED = frozenset({
    ".git", "node_modules", ".venv", "venv", "site-packages", "__pycache__", ".next", ".nuxt",
    ".svelte-kit", ".cache", ".parcel-cache", ".turbo", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".gradle", "Pods", "DerivedData", "bower_components",
})
#: Mostly made from the rest, so it comes after the rest.
_MADE = frozenset({"dist", "build", "out", "target", "coverage", "vendor"})


def _iter_files(root: Path, named: str = "", skipped: set[str] | None = None):
    """Every file the agent may see, in a stable order.

    Through ``walk_contained``, which never enters a symlink or a junction: a
    walk that follows one reads a folder outside the workspace, whatever the
    per-path checks in ``workspace.resolve`` would have said about it.

    ``named`` is what was asked for; a folder of ``NOT_SEARCHED`` in it is looked through.
    """

    asked = set(named.split("/"))
    found = walk_contained(root, skip_dirs=NOT_SEARCHED - asked, skipped=skipped)
    paths = [(path, path.relative_to(root)) for path in found]
    paths.sort(key=lambda one: (not _MADE.isdisjoint(one[1].parts[:-1]), one[1].as_posix()))
    yield from (path for path, _ in paths)


def _left_out(skipped: set[str]) -> str:
    """For the AI: an answer that is not about everything says so."""

    names = ", ".join(sorted(skipped - {".git", "__pycache__"}))
    return f"\n(not searched: {names}; name one in the path to look there)" if names else ""


def read_file(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    path = resolve(root, str(arguments.get("path", "")), must_exist=True)
    if _is_binary(path):
        raise WorkspaceError("That file is binary and cannot be read as text.")
    offset = max(int(arguments.get("offset") or 0), 0)
    part = max(int(arguments.get("part") or 0), 0)
    # Read no more than is shown: loading a multi-gigabyte file whole to show its
    # first 200 KB is how one tool call could exhaust the server's memory.
    with _opened(path) as handle:
        if part:
            return _part_of_a_line(handle, offset, part)
        raw = handle.read(MAX_READ_BYTES + 1)
        skipped = 0
        if offset and len(raw) > MAX_READ_BYTES:
            skipped = _go_to_line(handle, offset)
            raw = handle.read(MAX_READ_BYTES + 1)
        if len(raw) > MAX_READ_BYTES and b"\n" not in raw[:MAX_READ_BYTES]:
            return _part_of_a_line(handle, offset, 0)
    truncated = len(raw) > MAX_READ_BYTES
    if truncated:
        raw = raw[:MAX_READ_BYTES]
        raw = raw[: raw.rfind(b"\n") + 1]
    text = textio.decode(raw)
    lines = text.split("\n") if text else []
    if len(lines) > 1 and (truncated or not lines[-1]):
        lines.pop()  # nothing, or half a line, which comes whole with what follows
    limit = int(arguments.get("limit") or len(lines))
    window = lines[offset - skipped : offset - skipped + limit]
    if window and len(window[0].encode()) > MAX_PART_BYTES:
        with _opened(path) as handle:
            return _part_of_a_line(handle, offset, 0)
    numbered = "\n".join(f"{offset + index + 1}\t{line}" for index, line in enumerate(window))
    if not numbered:
        return f"(the file ends before line {offset + 1})" if offset else "(empty file)"
    after = offset + len(window)
    more = truncated or len(lines) > offset - skipped + len(window)
    return f"{numbered}\n... (the file goes on; offset {after} continues)" if more else numbered


def _part_of_a_line(handle, offset: int, part: int) -> str:
    """One line that is longer than what is shown at once, such as a minified script, in parts."""

    _go_to_line(handle, offset)
    for _ in range(part):
        before = handle.read(MAX_PART_BYTES)
        if len(before) < MAX_PART_BYTES or b"\n" in before:
            return f"(line {offset + 1} has no part {part})"
    raw = handle.read(MAX_PART_BYTES)
    # A letter of several bytes belongs to the part it begins in.
    while raw and part and raw[0] & 0xC0 == 0x80:
        raw = raw[1:]
    line, ends, then = raw.partition(b"\n")
    after = b"" if ends else handle.read(4)
    for byte in after:
        if byte & 0xC0 != 0x80:
            break
        line += bytes([byte])
    shown = f"{offset + 1}\t{textio.decode(line)}"
    if after:
        return (
            f"{shown}\n... (line {offset + 1} goes on; offset {offset} with part {part + 1} "
            "continues)"
        )
    if ends and (then or handle.read(1)):
        return f"{shown}\n... (the file goes on; offset {offset + 1} continues)"
    return shown


def _go_to_line(handle, offset: int) -> int:
    """Put a large file at its line number ``offset`` (0-based), without keeping what is before."""

    handle.seek(0)
    passed = 0
    while chunk := handle.read(1024 * 1024):
        found = chunk.count(b"\n")
        if passed + found < offset:
            passed += found
            continue
        at = -1
        for _ in range(offset - passed):
            at = chunk.index(b"\n", at + 1)
        handle.seek(at + 1 - len(chunk), 1)
        break
    return offset


def list_dir(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    raw = str(arguments.get("path") or "").strip()
    target = root if raw in {"", ".", "/"} else resolve(root, raw)
    if not target.exists() or not target.is_dir():
        raise WorkspaceError(f"'{raw or '.'}' is not a directory.")
    entries = []
    # Links are left out: nothing under one can be read or written, so listing
    # it would only invite a call that is refused.
    children = [child for child in sorted(target.iterdir()) if not is_reparse_point(child)]
    for child in children[:MAX_ENTRIES]:
        entries.append(f"{child.name}/" if child.is_dir() else child.name)
    if len(children) > MAX_ENTRIES:
        entries.append(f"... ({len(children) - MAX_ENTRIES} more here; glob finds one by name)")
    return "\n".join(entries) or "(empty directory)"


def _fits(pattern: str):
    """Whether a path matches. "**/" also means the folder itself, as it does everywhere else."""

    forms = {pattern, pattern.removeprefix("**/"), pattern.replace("/**/", "/")}
    return lambda relative: any(fnmatch.fnmatch(relative, form) for form in forms)


def glob_files(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    pattern = str(arguments.get("pattern") or "").strip()
    if not pattern:
        raise WorkspaceError("A glob pattern is required.")
    fits, skipped = _fits(pattern), set()
    matches = [
        relative for path in _iter_files(root, pattern, skipped)
        if fits(relative := path.relative_to(root).as_posix())
    ]
    shown = matches[:MAX_MATCHES]
    if len(matches) > MAX_MATCHES:
        shown.append(f"... ({len(matches) - MAX_MATCHES} more; use a narrower pattern)")
    return ("\n".join(shown) or "(no files matched)") + _left_out(skipped)


def grep(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    raw_pattern = str(arguments.get("pattern") or "").strip()
    if not raw_pattern:
        raise WorkspaceError("A search pattern is required.")
    try:
        expression = re.compile(raw_pattern, re.IGNORECASE if arguments.get("ignore_case") else 0)
    except re.error as exc:
        raise WorkspaceError(f"Invalid regular expression: {exc}") from exc
    include = str(arguments.get("include") or "").strip()

    results: list[str] = []
    fits, skipped = _fits(include), set()
    unread: list[str] = []

    def not_whole() -> str:
        named = ", ".join(unread[:5]) + (f" and {len(unread) - 5} more" if unread[5:] else "")
        return f"\n(not searched to the end: {named})" if unread else ""

    for path in _iter_files(root, include, skipped):
        relative = path.relative_to(root).as_posix()
        if include and not fits(relative):
            continue
        if _is_binary(path):
            continue
        try:
            with _opened(path) as handle:
                for number, line in _lines(handle):
                    if line is None:
                        unread.append(relative)
                    elif (hit := expression.search(line)) is not None:
                        results.append(f"{relative}:{number}: {_around(line, hit)}")
                        if len(results) >= MAX_MATCHES:
                            return (
                                "\n".join(results) + f"\n... (stopped at {MAX_MATCHES} matches)"
                                + not_whole()
                            )
        except (OSError, WorkspaceError):
            unread.append(relative)
    return ("\n".join(results) or "(no matches)") + not_whole() + _left_out(skipped)


def _lines(handle):
    """The lines of a file with their numbers, and never more than one piece of them in memory.
    ``None`` instead of a line where the file is too large to go on."""

    number, read = 1, 0
    while raw := handle.readline(MAX_LINE_BYTES):
        read += len(raw)
        if read > MAX_SEARCHED_BYTES:
            yield number, None
            return
        yield number, textio.decode(raw).rstrip("\n")
        number += raw.endswith(b"\n")


def _around(line: str, hit: re.Match) -> str:
    """The line, or the part of a long one where it was found."""

    if len(line) <= 200 or hit.end() <= 200:
        return line.strip()[:200]
    return f"...{line[max(hit.start() - 80, 0) : hit.start() + 120].strip()}"


def create_directory(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    raw = arguments.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise WorkspaceError("`path` must be a non-empty relative path.")
    path = resolve(root, raw)
    relative = path.relative_to(root).as_posix()
    try:
        if safe_fs.supported():
            safe_fs.mkdir(root, relative)
        else:
            # Windows uses the same containment and reparse-point checks as
            # other workspace tools. Only create the leaf, never its parents.
            path.mkdir(exist_ok=True)
        if not resolve(root, relative).is_dir():
            raise WorkspaceError(f"'{relative}' is not a directory.")
    except PermissionError as exc:
        raise WorkspaceError(permission_message(relative, exc, target=path.parent)) from exc
    except FileNotFoundError as exc:
        raise WorkspaceError(f"The parent folder for '{relative}' does not exist.") from exc
    except FileExistsError as exc:
        raise WorkspaceError(f"'{relative}' already exists and is not a directory.") from exc

    call_id = context.extras["call_id"]
    detail = f"Verified directory {relative}/ in the attached workspace."
    if not is_live(context.repo_id):
        detail += " Empty directories in a managed copy are not included in file delivery."
    return ok(call_id, "create_directory", detail, Evidence(
        kind="file_verify", tool_call_id=call_id, passed=True, detail=detail
    ))


COMPLETE_TASK_PARAMETER = {
    "type": "boolean",
    "description": (
        "Set true on the LAST file operation if it completes the entire user request. "
        "A successful verified save ends the task without another model call. "
        "Leave false if requested work, tests, explanation, or delivery remains."
    ),
}


def _verified_save(path, expected: str, context: ToolContext, name: str, detail: str):
    # Match the text writer's newline normalization and encoding preservation.
    # This checks persistence only; it must never claim compilation or tests passed.
    actual = textio.read_editable(path).text
    if actual != expected.replace("\r\n", "\n").replace("\r", "\n"):
        raise WorkspaceError(f"Saved contents of '{path.name}' did not match the requested text.")
    call_id = context.extras["call_id"]
    detail += " Saved contents checked; execution was not checked."
    return ok(call_id, name, detail, Evidence(
        kind="file_verify", tool_call_id=call_id, passed=True, detail=detail
    ))


def write_file(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    path = resolve(root, str(arguments.get("path", "")))
    content = arguments.get("content")
    if not isinstance(content, str):
        raise WorkspaceError("`content` must be a string.")
    existed = path.exists()
    if PLACEHOLDER in content or OMITTED in content:
        try:
            _refuse_holes(content, textio.read_editable(path).text if path.is_file() else "")
        except textio.NotTextError as exc:
            raise WorkspaceError(str(exc)) from exc
    relative = path.relative_to(root).as_posix()
    live = is_live(context.repo_id)
    if live:
        journal.record_before(context.session_id, context.repo_id, root, relative)
    # A file Neo is replacing keeps the line endings it already had; a new one
    # gets LF. Either way the platform never gets to decide. The write is atomic:
    # if it is refused, what was there before is still there.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        textio.write_text(path, content)
    except PermissionError as exc:
        raise WorkspaceError(permission_message(relative, exc, target=path)) from exc
    except textio.NotTextError as exc:
        raise WorkspaceError(str(exc)) from exc
    if live:
        journal.record_after(context.session_id, root, relative)
    return _verified_save(
        path, content, context, "write_file",
        f"{'Updated' if existed else 'Created'} {relative} ({len(content)} characters).",
    )


def _refuse_holes(text: str, before: str) -> None:
    """A model elsewhere sees "[withheld]" where a password stands. Written back, that would
    replace the password itself."""

    if any(text.count(hole) > before.count(hole) for hole in (PLACEHOLDER, OMITTED)):
        raise WorkspaceError(
            f"Part of this file was kept from you ({PLACEHOLDER}) because it looks like a "
            "password or key. Saving this would destroy it, so nothing was changed. Use "
            "edit_file on the other lines and leave that part out of old_string and new_string."
        )


def edit_file(arguments: dict, context: ToolContext):
    """Replace an exact substring.

    Uniqueness is required rather than replacing the first hit: an ambiguous
    match means the agent does not actually know which site it is changing, and
    silently picking one is how an edit lands in the wrong place.
    """

    root = repo_root(context.repo_id)
    path = resolve(root, str(arguments.get("path", "")), must_exist=True)
    old = arguments.get("old_string")
    new = arguments.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        raise WorkspaceError("`old_string` and `new_string` must both be strings.")
    if not old:
        raise WorkspaceError("`old_string` must not be empty; use write_file to create a file.")
    if old == new:
        raise WorkspaceError("`old_string` and `new_string` are identical.")
    _refuse_holes(new, old)

    # Read in the encoding the file is actually in. Decoding a cp1252 file as
    # UTF-8 "with replacement" and writing it back destroyed every accented
    # character in it, far from the line being edited.
    try:
        current = textio.read_editable(path)
    except textio.NotTextError as exc:
        raise WorkspaceError(str(exc)) from exc
    text = current.text
    occurrences = text.count(old)
    if occurrences == 0:
        raise WorkspaceError("`old_string` was not found in that file.")
    replace_all = bool(arguments.get("replace_all"))
    if occurrences > 1 and not replace_all:
        raise WorkspaceError(
            f"`old_string` appears {occurrences} times. Include more surrounding context "
            "to make it unique, or pass replace_all=true."
        )
    relative = path.relative_to(root).as_posix()
    live = is_live(context.repo_id)
    if live:
        journal.record_before(context.session_id, context.repo_id, root, relative)
    try:
        textio.write_text(
            path, text.replace(old, new), newline=current.newline, encoding=current.encoding
        )
    except PermissionError as exc:
        raise WorkspaceError(permission_message(relative, exc, target=path)) from exc
    except textio.NotTextError as exc:
        raise WorkspaceError(str(exc)) from exc
    if live:
        journal.record_after(context.session_id, root, relative)
    return _verified_save(
        path, text.replace(old, new), context, "edit_file",
        f"Edited {relative} ({occurrences} replacement{'s' if occurrences != 1 else ''}).",
    )


def delete_file(arguments: dict, context: ToolContext):
    root = repo_root(context.repo_id)
    path = resolve(root, str(arguments.get("path", "")), must_exist=True)
    relative = path.relative_to(root).as_posix()
    live = is_live(context.repo_id)
    # The snapshot's "before" is what undo restores, and a missing after_sha256 is exactly
    # what tells session_changes/undo the file was removed rather than rewritten.
    if live:
        journal.record_before(context.session_id, context.repo_id, root, relative)
    try:
        path.unlink()
    except PermissionError as exc:
        raise WorkspaceError(permission_message(relative, exc, target=path)) from exc
    if live:
        journal.record_gone(context.session_id, relative)
    return f"Deleted {relative}."


def _text(handler):
    def run(arguments: dict, context: ToolContext):
        return handler(arguments, context)

    return run


TOOLS = [
    AgentTool(
        name="create_directory",
        description=(
            "Create and verify an empty directory inside the attached workspace. "
            "The parent directory must already exist."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the workspace root."},
                "complete_task": COMPLETE_TASK_PARAMETER,
            },
            "required": ["path"],
        },
        risk="workspace_write",
        requires_repo=True,
        handler=create_directory,
        path_arguments=("path",),
        summary=lambda a: f"Create folder {a.get('path')}",
        supports_undo=False,
    ),
    AgentTool(
        name="read_file",
        description="Read a text file from the repository, with line numbers.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the repository root."},
                "offset": {"type": "integer", "description": "First line to return (0-based)."},
                "limit": {"type": "integer", "description": "How many lines to return."},
                "part": {
                    "type": "integer", "description": "Of one very long line: which part of it.",
                },
            },
            "required": ["path"],
        },
        risk="read",
        requires_repo=True,
        handler=_text(read_file),
        path_arguments=("path",),
        summary=lambda a: f"Read {a.get('path')}",
    ),
    AgentTool(
        name="list_dir",
        description="List the entries of a directory in the repository.",
        parameters={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory relative to the repository root; '.' is the root.",
                }
            },
        },
        risk="read",
        requires_repo=True,
        handler=_text(list_dir),
        path_arguments=("path",),
        summary=lambda a: f"List {a.get('path') or '.'}",
    ),
    AgentTool(
        name="glob",
        description="Find files whose path matches a glob pattern, e.g. 'app/**/*.py'.",
        parameters={
            "type": "object",
            "properties": {"pattern": {"type": "string"}},
            "required": ["pattern"],
        },
        risk="read",
        requires_repo=True,
        handler=_text(glob_files),
        summary=lambda a: f"Find files matching {a.get('pattern')}",
    ),
    AgentTool(
        name="grep",
        description="Search file contents with a regular expression.",
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "include": {
                    "type": "string",
                    "description": "Only search paths matching this glob.",
                },
                "ignore_case": {"type": "boolean"},
            },
            "required": ["pattern"],
        },
        risk="read",
        requires_repo=True,
        handler=_text(grep),
        summary=lambda a: f"Search for {a.get('pattern')}",
    ),
    AgentTool(
        name="write_file",
        description="Create or overwrite a file in the repository.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"}, "content": {"type": "string"},
                "complete_task": COMPLETE_TASK_PARAMETER,
            },
            "required": ["path", "content"],
        },
        risk="workspace_write",
        requires_repo=True,
        handler=_text(write_file),
        path_arguments=("path",),
        summary=lambda a: f"Write {a.get('path')}",
    ),
    AgentTool(
        name="edit_file",
        description="Replace an exact, unique substring inside an existing file.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
                "replace_all": {"type": "boolean"},
                "complete_task": COMPLETE_TASK_PARAMETER,
            },
            "required": ["path", "old_string", "new_string"],
        },
        risk="workspace_write",
        requires_repo=True,
        handler=_text(edit_file),
        path_arguments=("path",),
        summary=lambda a: f"Edit {a.get('path')}",
    ),
    AgentTool(
        name="delete_file",
        description="Delete a file from the repository.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        risk="workspace_write",
        requires_repo=True,
        handler=_text(delete_file),
        path_arguments=("path",),
        summary=lambda a: f"Delete {a.get('path')}",
    ),
]
