"""The files behind a chat's own copy of a folder: what is in it, and what changed.

Three places are involved. The *folder* is the person's own. The *copy* is where the chat's
tasks work. The *base* is what both had in common the last time they met: a list of paths with
the hash of each file, and the bytes of every one of them, kept where no task can reach.

Everything the person is told, and everything that is written into their folder, comes from
comparing these three by content. Nothing is concluded from what a run says it did, so a crash,
a lost record or an engine that writes behind Neo's back cannot make work invisible.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.core.paths import IS_WINDOWS
from app.services.isolation import fs_helper, safe_fs
from app.services.repos.scanner import IGNORED_DIRS, IGNORED_NAMES
from app.services.rules.safety import HARD_FORBIDDEN

MAX_FILES = 20_000
MAX_TOTAL_BYTES = 500 * 1024 * 1024
#: A copied file is held in memory for a moment, so a bigger one is left out and named.
MAX_FILE_BYTES = 64 * 1024 * 1024
#: The largest file the confined writer puts into the person's folder.
MAX_BRING_BYTES = fs_helper.MAX_DATA_BYTES
#: How many names a search for a moved file may look at before it gives up.
MAX_SEARCHED = 50_000

#: Where the copy keeps its own version of a file that was changed on both sides.
EARLIER = ".neo-earlier"

_PLACES = {name.casefold() for name in (*IGNORED_DIRS, *HARD_FORBIDDEN, EARLIER)}
_NAMES = {name.casefold() for name in IGNORED_NAMES}
_SHARED_ENV = {".env.example", ".env.sample", ".env.template"}
_PRIVATE = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.kdbx",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", ".netrc", "_netrc", ".npmrc", ".pypirc",
    ".git-credentials",
)
#: Left behind by the computer or by an interrupted write. Nobody's work.
_NOISE = (".ds_store", "thumbs.db", ".neo-write-*")
#: Empty files are too common here to be evidence of a move, even under the same name.
_INSTALLED = {"node_modules", ".venv", "venv", "env", "__pycache__", "site-packages"}
_SECRET = re.compile(
    r"(?:credentials|api[_.-]?keys?|secrets?|tokens?|passwords?)"
    r"(?:\.(?:txt|json|ya?ml|toml|ini|cfg))?"
)


class CopyError(Exception):
    """Something the person has to know. ``files`` are the paths it is about."""

    def __init__(self, message: str, *, code: str = "copy", files: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.files = files or []


@dataclass(frozen=True)
class Entry:
    """One file of the base."""

    sha: str
    size: int
    exe: bool = False
    #: What the file system said about the copy's and the folder's file when they were last
    #: known to hold these bytes. The same again means the same bytes, without reading them.
    copy_seen: tuple = ()
    folder_seen: tuple = ()


@dataclass
class Item:
    """One difference between the base and the copy."""

    path: str
    kind: str  # "changed" | "new" | "deleted"
    before: Entry | None = None
    after: Entry | None = None
    #: The path this file had before it was moved here.
    moved_from: str = ""
    #: Why it cannot be put into the folder. Empty when it can.
    reason: str = ""


@dataclass
class Changes:
    items: list[Item] = field(default_factory=list)
    #: New files nobody misses: in ignored places, or named by the folder's own .gitignore.
    left_out: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    cut: bool = False
    ignores: tuple = ()

    @property
    def digest(self) -> str:
        """Names exactly this list: every path, every content, every reason."""

        rows = [
            [
                item.path, item.kind, item.moved_from, item.reason,
                [item.after.sha, item.after.exe] if item.after else None,
                [item.before.sha, item.before.exe] if item.before else None,
            ]
            for item in self.items
        ]
        if self.unread or self.cut:
            rows.append([self.cut, sorted(self.unread)])
        return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


# --- reading ------------------------------------------------------------------


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _seen(info: os.stat_result) -> tuple:
    # On Windows ctime is when the file was made, which a copy keeps.
    changed = 0 if IS_WINDOWS else info.st_ctime_ns
    return (info.st_size, info.st_mtime_ns, changed, info.st_ino, stat.S_IMODE(info.st_mode))


def _is_exe(info: os.stat_result) -> bool:
    return not IS_WINDOWS and bool(info.st_mode & 0o100)


def _noise(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name.casefold(), pattern) for pattern in _NOISE)


def private_name(name: str) -> bool:
    key = name.casefold()
    if key in _SHARED_ENV or _noise(key):
        return False
    if _SECRET.fullmatch(key):
        return True
    return key in _NAMES or any(fnmatch.fnmatchcase(key, pattern) for pattern in _PRIVATE)


def kept_out(relative: str) -> bool:
    """Whether a path lies where Neo neither copies from nor writes to."""

    parts = PurePosixPath(relative).parts
    return any(part.casefold() in _PLACES for part in parts) or (
        private_name(parts[-1]) or _noise(parts[-1])
    )


def same_name(relative: str) -> str:
    """What two paths have in common when some computers take them for the same one."""

    return unicodedata.normalize("NFC", relative).casefold()


@dataclass
class Listing:
    files: dict[str, os.stat_result] = field(default_factory=dict)
    #: Links, devices and files that are shared under a second name.
    odd: list[str] = field(default_factory=list)
    #: Ignored folders, by their own path only.
    ignored: list[str] = field(default_factory=list)
    private: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    #: There is more than could be looked at, so a missing name proves nothing.
    cut: bool = False


def look_through(root: Path, *, limit: int) -> Listing:
    """Every file below ``root``. Links are named and never followed."""

    found = Listing()
    seen = 0
    waiting = [""]
    while waiting:
        folder = waiting.pop()
        try:
            names = sorted(os.listdir(root / folder if folder else root))
        except OSError:
            found.unread.append(folder or ".")
            continue
        for name in names:
            relative = f"{folder}/{name}" if folder else name
            seen += 1
            if seen > limit:
                found.cut = True
                return found
            try:
                info = os.lstat(root / relative)
            except OSError:
                found.unread.append(relative)
                continue
            is_dir = stat.S_ISDIR(info.st_mode)
            redirects = stat.S_ISLNK(info.st_mode) or (
                IS_WINDOWS and bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            )
            if not is_dir and _noise(name):
                continue
            if not is_dir and private_name(name):
                found.private.append(relative)
            elif name.casefold() in _PLACES:
                found.ignored.append(relative)
            elif redirects:
                found.odd.append(relative)
            elif is_dir:
                waiting.append(relative)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                found.odd.append(relative)
            else:
                found.files[relative] = info
    return found


def read(root: Path, relative: str) -> tuple[bytes, Entry, tuple]:
    """A file's bytes, what they are, and what the file system said then. Never through a link."""

    before = os.lstat(root / relative)
    data = safe_fs.read_file(root, relative, max_bytes=MAX_FILE_BYTES)
    after = os.lstat(root / relative)
    if _seen(before) != _seen(after):
        raise safe_fs.UnsafePath("The file was being written while Neo read it.")
    return data, Entry(sha256(data), len(data), _is_exe(after)), _seen(after)


def state(root: Path, relative: str) -> tuple[str, int] | None:
    """Hash and permissions of a file in the folder, or None where nothing is."""

    digest = hashlib.sha256()
    try:
        safe_fs.read_file(root, relative, consume=digest.update)
    except FileNotFoundError:
        return None
    return digest.hexdigest(), safe_fs.file_mode(root, relative)


# --- the base -----------------------------------------------------------------


class Base:
    """The common state, on disk: one list, and one file per content.

    The bytes are written first and never changed; the list is replaced in one step. So whatever
    moment Neo is closed in, the list names a state that is completely there.
    """

    def __init__(self, store: Path):
        self.store = store
        self.blobs = store / "blobs"
        self.list = store / "base.json"

    def load(self) -> dict[str, Entry]:
        raw = json.loads(self.list.read_text(encoding="utf-8"))
        return {
            path: Entry(row[0], row[1], bool(row[2]), tuple(row[3]), tuple(row[4]))
            for path, row in raw.items()
        }

    def save(self, entries: dict[str, Entry]) -> None:
        rows = {
            path: [item.sha, item.size, item.exe, item.copy_seen, item.folder_seen]
            for path, item in sorted(entries.items())
        }
        _write_whole(self.list, json.dumps(rows, ensure_ascii=False).encode("utf-8"))

    def keep(self, data: bytes, *, sure: bool = False) -> str:
        """Store these bytes and return their name.

        ``sure`` means that they are on the disk when this returns. It is asked for before
        something is written over them, and left out for a whole folder, where it takes long.
        """

        digest = sha256(data)
        target = self._blob(digest)
        if sure or not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_whole(target, data, sure=sure)
        return digest

    def bytes_of(self, digest: str) -> bytes:
        data = self._blob(digest).read_bytes()
        if sha256(data) != digest:
            raise CopyError("Neo's own record of this copy is damaged. Nothing was changed.")
        return data

    def tidy(self, needed: set[str]) -> None:
        """Forget contents that neither the list nor an undo refers to."""

        needed = needed | {item.sha for item in self.load().values()}
        for blob in self.blobs.glob("*/*"):
            if blob.name not in needed:
                blob.unlink(missing_ok=True)

    def _blob(self, digest: str) -> Path:
        return self.blobs / digest[:2] / digest


def _write_whole(target: Path, data: bytes, *, sure: bool = True) -> None:
    """The file is there completely or not at all; if ``sure``, also after a power cut."""

    temporary = target.with_name(f".{target.name}.{secrets.token_hex(6)}")
    try:
        with open(temporary, "xb") as stream:
            stream.write(data)
            stream.flush()
            if sure:
                os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    if sure and not IS_WINDOWS:
        handle = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)


def _put(root: Path, relative: str, data: bytes, exe: bool) -> tuple:
    """Write one file of the copy and return what the file system says about it."""

    safe_fs.write_file(root, relative, data, permission_mode=0o755 if exe else 0o644)
    return _seen(os.lstat(root / relative))


# --- making and following -----------------------------------------------------


@dataclass
class LeftOut:
    names: list[str] = field(default_factory=list)
    count: int = 0

    def add(self, names: Iterable[str]) -> None:
        for name in names:
            self.count += 1
            if len(self.names) < 50:
                self.names.append(name)


def _to_copy(listing: Listing) -> int:
    return sum(i.st_size for i in listing.files.values() if i.st_size <= MAX_FILE_BYTES)


def make(folder: Path, copy: Path, base: Base) -> LeftOut:
    """Fill an empty copy and its base from the folder."""

    listing = look_through(folder, limit=MAX_SEARCHED)
    total = _to_copy(listing)
    if listing.cut or len(listing.files) > MAX_FILES or total > MAX_TOTAL_BYTES:
        raise CopyError(
            f"This folder is too big for a copy: at most {MAX_FILES:,} files and "
            f"{MAX_TOTAL_BYTES // (1024 * 1024)} MB. Wait for the other task, or attach a "
            "smaller folder.",
            code="too_big",
        )
    left = LeftOut()
    for names in (listing.private, listing.ignored, listing.odd, listing.unread):
        left.add(names)
    entries: dict[str, Entry] = {}
    taken: set[str] = set()
    for relative, info in listing.files.items():
        # Two names that some computers take for one cannot both be kept apart later.
        if info.st_size > MAX_FILE_BYTES or same_name(relative) in taken:
            left.add([relative])
            continue
        try:
            data, entry, theirs = read(folder, relative)
        except OSError:
            left.add([relative])
            continue
        taken.add(same_name(relative))
        base.keep(data)
        seen = _put(copy, relative, data, entry.exe)
        entries[relative] = Entry(entry.sha, entry.size, entry.exe, seen, theirs)
    base.save(entries)
    return left


def _now(root: Path, relative: str, known: Entry | None, seen: tuple) -> Entry | None:
    """What a file is now; not read again when nothing about it has moved."""

    try:
        info = os.lstat(root / relative)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if known is not None and seen and _seen(info) == seen and _is_exe(info) == known.exe:
        return known
    return read(root, relative)[1]


def _same(one: Entry | None, other: Entry | None) -> bool:
    if one is None or other is None:
        return one is other
    return one.sha == other.sha and one.exe == other.exe


def follow(
    folder: Path, copy: Path, base: Base, *, needed: Callable[[], set[str]] | None = None,
) -> int:
    """Take over what changed in the folder, for files the copy has not changed itself.

    Returns how many files were taken over. A file changed on both sides keeps both versions:
    the base stays what it was, so bringing it in finds the difference.
    """

    entries = base.load()
    listing = look_through(folder, limit=MAX_SEARCHED)
    if (
        listing.cut or len(listing.files) > MAX_FILES
        or _to_copy(listing) > MAX_TOTAL_BYTES
    ):
        return 0
    odd = {*listing.odd, *listing.ignored, *listing.private, *listing.unread}
    if "." in odd:
        return 0
    identity = safe_fs.root_identity(copy)
    names = {same_name(path) for path in entries}
    taken = 0
    leftover = False
    for relative in sorted(set(entries) | set(listing.files)):
        known = entries.get(relative)
        info = listing.files.get(relative)
        if known is None and (same_name(relative) in names or info.st_size > MAX_FILE_BYTES):
            continue
        if info is None and (
            relative in odd or any(str(p) in odd for p in PurePosixPath(relative).parents)
        ):
            continue  # it is there, only no longer as a plain file
        try:
            theirs = _now(folder, relative, known, known.folder_seen if known else ())
            if _same(theirs, known):
                continue
            data, there = None, ()
            if theirs is not None:
                data, theirs, there = read(folder, relative)
                base.keep(data)
            leftover = True
            mode = 0o755 if known and known.exe else 0o644
            if known and len(known.copy_seen) > 4 and not IS_WINDOWS:
                mode = known.copy_seen[4]
            safe_fs.exact_replace(
                copy, relative, data, known.sha if known else None, mode if known else None,
                (0o755 if theirs.exe else 0o644) if theirs else None, identity,
            )
            if theirs is None:
                entries.pop(relative, None)
            else:
                here = _seen(os.lstat(copy / relative))
                entries[relative] = Entry(theirs.sha, theirs.size, theirs.exe, here, there)
        except OSError:
            continue
        names.add(same_name(relative))
        taken += 1
    if taken:
        base.save(entries)
    if leftover and needed is not None:
        base.tidy(needed())
    return taken


# --- what changed -------------------------------------------------------------

_TOO_BIG = f"It is larger than {MAX_BRING_BYTES // (1024 * 1024)} MB."
_NOT_PLAIN = "It is a link or something other than a plain file."
_TWO_NAMES = "Its name differs from another one only in upper and lower case."
_FILE_AND_FOLDER = "A file and a folder have the same name."
_UNREAD = "Neo could not read it."
_PRIVATE_FILE = "Neo leaves private files alone."
_TOO_MANY = "There are too many files to be sure it was deleted."


def changes(copy: Path, base: Base, *, exact: bool = False) -> Changes:
    """Every difference between the base and the copy.

    ``exact`` reads every file again. Without it a file whose size, times and number are the ones
    Neo wrote it with counts as unchanged, which is what a list on the screen needs.
    """

    entries = base.load()
    listing = look_through(copy, limit=MAX_SEARCHED)
    items: dict[str, Item] = {}
    for relative, info in listing.files.items():
        known = entries.get(relative)
        if (
            known is not None and not exact and _seen(info) == known.copy_seen
            and _is_exe(info) == known.exe
        ):
            continue
        # Both versions must fit the writer, including the one an undo would restore.
        size = max(info.st_size, known.size if known else 0)
        reason = _TOO_BIG if size > MAX_BRING_BYTES else ""
        try:
            if info.st_size > MAX_BRING_BYTES:
                # It cannot be brought in anyway. Read in full only before it would be lost.
                now = _hashed(copy, relative, info) if exact else _marked("large", info)
            else:
                now = read(copy, relative)[1]
        except OSError:
            listing.unread.append(relative)
            now, reason = _marked("unread", info), _UNREAD
        if not _same(now, known):
            items[relative] = Item(
                relative, "changed" if known else "new", known, now, reason=reason
            )
    for names, reason in ((listing.odd, _NOT_PLAIN), (listing.private, _PRIVATE_FILE)):
        for relative in names:
            try:
                info = os.lstat(copy / relative)
                now = _marked("odd", info)
                if exact and names is listing.private and stat.S_ISREG(info.st_mode):
                    try:
                        now = _hashed(copy, relative, info)
                    except OSError:
                        listing.unread.append(relative)
            except OSError:
                listing.unread.append(relative)
                continue
            known = entries.get(relative)
            items[relative] = Item(
                relative, "changed" if known else "new", known, now, reason=reason
            )
    unread = set(listing.unread)
    for relative, known in entries.items():
        if relative not in listing.files and relative not in items:
            reason = _TOO_BIG if known.size > MAX_BRING_BYTES else ""
            path = PurePosixPath(relative)
            if relative in unread or any(str(parent) in unread for parent in path.parents):
                reason = _UNREAD
            items[relative] = Item(relative, "deleted", known, None, reason=reason)
    if listing.cut:
        for item in items.values():
            if item.kind == "deleted":
                item.reason = _TOO_MANY
    _find_moves(copy, items, listing)
    _refuse_twins(items, entries)
    _keep_pairs_together(items)
    return Changes(
        [items[path] for path in sorted(items)],
        [name for name in listing.ignored if PurePosixPath(name).name != EARLIER][:50],
        listing.unread, listing.cut,
        tuple((p, _seen(i)) for p, i in listing.files.items() if _leaf(p) == ".gitignore"),
    )


def _hashed(root: Path, relative: str, info: os.stat_result) -> Entry:
    digest = hashlib.sha256()
    safe_fs.read_file(root, relative, consume=digest.update)
    return Entry(digest.hexdigest(), info.st_size, _is_exe(info))


def _marked(kind: str, info: os.stat_result) -> Entry:
    """Stands for contents that were not read. Another version gets another mark."""

    return Entry(f"{kind}:" + ":".join(map(str, _seen(info))), info.st_size)


def _leaf(path: str) -> str:
    return PurePosixPath(path).name


def _find_moves(copy: Path, items: dict[str, Item], listing: Listing) -> None:
    gone = {path: item for path, item in items.items() if item.kind == "deleted"}
    if not gone:
        return
    by_hash: dict[str, list[str]] = {}
    by_name: dict[tuple[str, str], list[str]] = {}
    for path in sorted(gone, reverse=True):
        entry = gone[path].before
        by_name.setdefault((entry.sha, _leaf(path)), []).append(path)
        if entry.size:
            by_hash.setdefault(entry.sha, []).append(path)
    for kind in ("new", "changed"):
        candidates = sorted(
            (item for item in items.values() if item.kind == kind), key=lambda one: one.path,
        )
        for same_leaf in (True, False):
            for item in candidates:
                if item.moved_from:
                    continue
                digest = item.after.sha
                matches = (
                    by_name.get((digest, _leaf(item.path))) if same_leaf else by_hash.get(digest)
                )
                while matches and matches[-1] not in gone:
                    matches.pop()
                if matches:
                    item.moved_from = matches.pop()
                    gone.pop(item.moved_from)
            if not gone:
                return
    # Such places are not in a new copy, so whatever is there came during the work.
    empty = {_leaf(path) for path, item in gone.items() if not item.before.size}
    sizes = {item.before.size for item in gone.values() if item.before.size}
    for relative, info in _in_ignored(copy, listing):
        path = PurePosixPath(relative)
        if info.st_size:
            if info.st_size not in sizes:
                continue
        elif path.name not in empty or any(
            part.casefold() in _INSTALLED for part in path.parts[:-1]
        ):
            continue
        try:
            digest = _hashed(copy, relative, info).sha
        except OSError:
            listing.unread.append(relative)
            continue
        alike = by_hash.pop(digest, []) if info.st_size else by_name.pop((digest, path.name), [])
        reason = f"It may have become {relative}, which cannot be brought in."
        if len(path.parts) > 2 and path.parts[0] == EARLIER and path.parts[1].isdecimal():
            destination = "/".join(path.parts[2:])
            reason = f"It was moved to {destination}, which is not combined yet."
        for source in alike:
            if source in gone:
                gone.pop(source).reason = reason
    if listing.unread or listing.cut:
        for item in gone.values():
            item.reason = "Neo could not look at everything here, so it may have been moved."


def _in_ignored(copy: Path, listing: Listing) -> Iterator[tuple[str, os.stat_result]]:
    waiting = [
        name for name in (*listing.private, *listing.ignored)
        if _leaf(name).casefold() != ".git"
    ]
    waiting.sort(key=lambda name: name == EARLIER)
    seen = 0
    while waiting:
        relative = waiting.pop()
        seen += 1
        if seen > MAX_SEARCHED:
            listing.cut = True
            return
        try:
            info = os.lstat(copy / relative)
            if IS_WINDOWS and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            if stat.S_ISDIR(info.st_mode):
                waiting.extend(f"{relative}/{name}" for name in os.listdir(copy / relative))
            elif stat.S_ISREG(info.st_mode):
                yield relative, info
        except OSError:
            listing.unread.append(relative)


def _parents(path: str) -> Iterator[str]:
    parts = PurePosixPath(path).parts
    for depth in range(1, len(parts)):
        yield same_name("/".join(parts[:depth]))


def _refuse_twins(items: dict[str, Item], entries: dict[str, Entry]) -> None:
    """Paths that get in each other's way, on some computers or on every one."""

    named: dict[str, set[str]] = {}
    for path in (*entries, *items):
        named.setdefault(same_name(path), set()).add(path)
    files_before = {same_name(path) for path in entries}
    folders_before = {parent for path in entries for parent in _parents(path)}
    new = {same_name(path) for path, item in items.items() if item.kind == "new"}
    folders_new = {
        parent for path, item in items.items() if item.kind == "new" for parent in _parents(path)
    }
    for path, item in items.items():
        name, parents = same_name(path), set(_parents(path))
        if len(named[name]) > 1:
            item.reason = item.reason or _TWO_NAMES
        elif (item.kind == "new" and (parents & files_before or name in folders_before)) or (
            item.kind == "deleted" and (parents & new or name in folders_new)
        ):
            item.reason = item.reason or _FILE_AND_FOLDER


def _keep_pairs_together(items: dict[str, Item]) -> None:
    """Both halves of a move can be brought in, or neither.

    A file that was moved and then rewritten looks like one that was deleted and another that is
    new. So while something new cannot be brought in, no deletion is either.
    """

    moved = {item.moved_from for item in items.values() if item.moved_from}
    for item in items.values():
        if item.moved_from:
            source = items[item.moved_from]
            item.reason = item.reason or source.reason
            if item.reason:
                source.reason = source.reason or (
                    f"It was moved to {item.path}, which cannot be brought in."
                )
    stuck = next((path for path in sorted(items) if items[path].kind == "new"
                  and items[path].reason and not items[path].moved_from), "")
    for path, item in items.items():
        if stuck and item.kind == "deleted" and not item.reason and path not in moved:
            item.reason = f"It may have become {stuck}, which cannot be brought in."


__all__ = [
    "Base", "Changes", "CopyError", "EARLIER", "Entry", "Item", "LeftOut", "changes", "follow",
    "kept_out", "make", "private_name", "read", "state",
]
