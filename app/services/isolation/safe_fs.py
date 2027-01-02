"""Filesystem writes that cannot be redirected out of the tree they target.

Undo, restore and delivery all write to paths inside a workspace an agent has just
been editing, so every component of those paths is attacker-chosen. Two standard
approaches are not enough here:

* ``O_NOFOLLOW`` on the final component misses a *parent* that is a symlink, which
  is the easier attack to set up -- ``escape/private.db`` where ``escape`` points
  somewhere else entirely.
* ``realpath`` then write is a check against a path, and the path can change in
  between. The window is small and entirely winnable: a loop that swaps a directory
  for a symlink thousands of times a second is the normal way this is exploited.

So the walk here is anchored. Each component is opened relative to the directory
descriptor of the one before it, with ``O_NOFOLLOW`` and ``O_DIRECTORY``, which means
the kernel -- not a prior check -- enforces that nothing on the way is a link. The
final file is opened from that descriptor, and the object that is actually open is
inspected (type, link count, device) before a single byte is written. Nothing is
decided by a name.

Writes are atomic: content goes to a temporary file in the same directory and is
renamed over the target, so a crash or a refusal never leaves a half-written file.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path, PurePosixPath

#: Components that can never be part of a safe relative path.
_REFUSED_PARTS = {"", ".", ".."}


class UnsafePath(OSError):
    """The path could not be used without risking a write outside the tree."""


class PlatformUnsupported(UnsafePath, ValueError):
    """This platform cannot do anchored operations at all.

    Also a ``ValueError`` -- as ``io.UnsupportedOperation`` is both -- so every route
    that turns a ``ValueError`` into a 400 reports the reason instead of a 500.
    """


#: Windows has no ``openat`` -- ``dir_fd``, ``O_DIRECTORY`` and ``O_NOFOLLOW`` do not
#: exist there -- but it has the same primitive: a handle-relative open that does
#: not follow links. ``_safe_fs_windows`` builds the walk from that, and every
#: operation below hands over to it. Only if those entry points cannot be loaded
#: at all is the platform refused, up front, with a reason a person can act on --
#: never a weaker write by path presented as this one.
_WINDOWS = os.name == "nt"
_windows = None
if _WINDOWS:
    try:
        from app.services.isolation import _safe_fs_windows as _windows

        _windows._load()
    except Exception:  # noqa: BLE001 - any failure here means "cannot anchor"
        _windows = None
_SUPPORTED = not _WINDOWS or _windows is not None
PLATFORM_UNSUPPORTED_MESSAGE = (
    "Undo, patch apply, delivery and checkpoints are not available on this computer: "
    "Neo could not load the Windows file operations that keep a restoring write "
    "inside the folder."
)


def supported() -> bool:
    """Whether anchored in-tree operations work on this platform."""

    return _SUPPORTED


def _relative_parts(relative: str | os.PathLike[str]) -> tuple[str, ...]:
    text = str(relative).replace("\\", "/")
    if text.startswith("/"):
        raise UnsafePath(f"{text!r} is absolute; only paths inside the tree are allowed")
    parts = tuple(part for part in PurePosixPath(text).parts)
    if not parts:
        raise UnsafePath("an empty path cannot be written")
    for part in parts:
        if part in _REFUSED_PARTS:
            raise UnsafePath(f"{text!r} contains {part!r}, which can leave the tree")
    return parts


class _WindowsWalk:
    """Open handles for a path's directories on Windows, closed on the way out.

    The same shape as :class:`_Walk`, with handles in place of descriptors. A
    refusal from the handle layer arrives as a ``ValueError`` and leaves as
    :class:`UnsafePath`; a missing directory stays a ``FileNotFoundError``.
    """

    def __init__(
        self, root, parts: tuple[str, ...], *, create: bool,
        identity: tuple[int, int] | None = None,
    ):
        self._identity = identity
        self._root = root
        self._parts = parts
        self._create = create
        self._handles: list[int] = []

    def __enter__(self) -> tuple[int, str]:
        if _windows is None:
            raise PlatformUnsupported(PLATFORM_UNSUPPORTED_MESSAGE)
        if isinstance(self._root, int):
            raise UnsafePath("a tree root must be named by its path on Windows")
        try:
            handle = _windows.open_root(self._root)
            self._handles.append(handle)
            if self._identity is not None:
                info = _windows._info(handle)
                if (info.volume, info.index) != self._identity:
                    raise UnsafePath("The folder has been replaced.")
            for name in self._parts[:-1]:
                handle = _windows.open_dir(handle, name, create=self._create)
                self._handles.append(handle)
            _windows.check_name(self._parts[-1])
            return handle, self._parts[-1]
        except BaseException as exc:
            self.__exit__(None, None, None)
            self._handles.clear()
            raise _windows_refusal(exc) from exc

    def __exit__(self, *exc_info) -> None:
        for handle in reversed(self._handles):
            _windows.close(handle)


def _windows_refusal(exc: BaseException) -> BaseException:
    """Translate the handle layer's refusals into this module's exceptions."""

    if isinstance(exc, UnsafePath) or not isinstance(exc, Exception):
        return exc
    if isinstance(exc, ValueError):
        return UnsafePath(str(exc))
    if isinstance(exc, FileNotFoundError | PermissionError):
        return exc
    if isinstance(exc, OSError):
        return UnsafePath(f"the path could not be opened: {exc}")
    return exc


def _windows_plain_file(info, name: str) -> None:
    """Refuse a target that is not a plain, unshared file."""

    if info.is_reparse_point:
        raise UnsafePath(f"{name!r} is a link or junction; writing it would follow it out")
    if info.is_directory:
        raise UnsafePath(f"{name!r} is a directory, not a file")
    if info.links != 1:
        raise UnsafePath(
            f"{name!r} has {info.links} hard links, so writing it would also write "
            "whatever else points at the same data"
        )


def _open_root(root: int | str | os.PathLike[str]) -> int:
    if not _SUPPORTED:
        raise PlatformUnsupported(PLATFORM_UNSUPPORTED_MESSAGE)
    if isinstance(root, int):
        fd = os.dup(root)
        try:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise UnsafePath("the supplied root descriptor is not a directory")
        except BaseException:
            os.close(fd)
            raise
        return fd
    path = Path(root)
    if not path.is_absolute() or ".." in path.parts:
        raise UnsafePath("the tree root must be an absolute path without traversal")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open("/", flags)
        for component in path.parts[1:]:
            try:
                child = os.open(component, flags, dir_fd=fd)
            finally:
                os.close(fd)
            fd = child
        try:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise UnsafePath("the tree root is not a directory")
        except BaseException:
            os.close(fd)
            raise
        return fd
    except OSError as exc:
        raise UnsafePath(f"the tree root {root} could not be opened: {exc}") from exc


def root_identity(root: int | str | os.PathLike[str]) -> tuple[int, int]:
    """Device and inode of an anchored root, for cross-process binding."""

    if _WINDOWS:
        with _WindowsWalk(root, ("-",), create=False) as (handle, _name):
            info = _windows._info(handle)
            return info.volume, info.index
    fd = _open_root(root)
    try:
        info = os.fstat(fd)
        return info.st_dev, info.st_ino
    finally:
        os.close(fd)


def _open_child_dir(parent_fd: int, name: str, *, create: bool) -> int:
    """Open ``name`` under ``parent_fd`` as a directory, never following a link."""

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            raise UnsafePath(f"{name!r} is a symbolic link, so it may leave the tree") from exc
        if exc.errno == errno.ENOTDIR:
            raise UnsafePath(f"{name!r} is not a directory") from exc
        if exc.errno == errno.ENOENT and not create:
            raise FileNotFoundError(name) from exc
        if exc.errno != errno.ENOENT or not create:
            raise UnsafePath(f"{name!r} could not be opened: {exc}") from exc
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        # Another writer created it; fall through and open what is there now.
        pass
    except OSError as exc:
        raise UnsafePath(f"{name!r} could not be created: {exc}") from exc
    try:
        return os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise UnsafePath(f"{name!r} could not be opened after creation: {exc}") from exc


class _Walk:
    """Open descriptors for a path's directories, closing them on the way out."""

    def __init__(self, root: str | os.PathLike[str], parts: tuple[str, ...], *, create: bool):
        self._root = root
        self._parts = parts
        self._create = create
        self._fds: list[int] = []

    def __enter__(self) -> tuple[int, str]:
        # A refusal part-way down raises from here, and Python never calls
        # ``__exit__`` for a context that did not enter -- so whatever was opened
        # must be closed before re-raising. Without this every refused path leaked
        # its descriptors, and refusing is exactly what this walk exists to do.
        try:
            fd = _open_root(self._root)
            self._fds.append(fd)
            for name in self._parts[:-1]:
                fd = _open_child_dir(fd, name, create=self._create)
                self._fds.append(fd)
            return fd, self._parts[-1]
        except BaseException:
            self.__exit__(None, None, None)
            self._fds.clear()
            raise

    def __exit__(self, *exc_info) -> None:
        for fd in reversed(self._fds):
            try:
                os.close(fd)
            except OSError:
                pass


def _check_target(dir_fd: int, name: str) -> os.stat_result | None:
    """Refuse a target that is not a plain, unshared file -- if it exists at all."""

    try:
        info = os.lstat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UnsafePath(f"{name!r} could not be inspected: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise UnsafePath(f"{name!r} is a symbolic link; writing it would follow it out")
    if stat.S_ISDIR(info.st_mode):
        raise UnsafePath(f"{name!r} is a directory, not a file")
    if not stat.S_ISREG(info.st_mode):
        raise UnsafePath(
            f"{name!r} is not a regular file (it is a device, socket or pipe)"
        )
    if info.st_nlink != 1:
        raise UnsafePath(
            f"{name!r} has {info.st_nlink} hard links, so writing it would also write "
            "whatever else points at the same data"
        )
    return info


def write_file(
    root: str | os.PathLike[str],
    relative: str | os.PathLike[str],
    data: bytes,
    *,
    create_parents: bool = True,
    permission_mode: int | None = None,
    _exact_mode: bool = False,
) -> None:
    """Write ``data`` to ``relative`` inside ``root``, atomically and anchored.

    The existing file is never opened for writing: content is written to a new
    temporary file in the same directory and renamed over the target. An existing
    inode is therefore never truncated, which is what keeps a hardlinked or
    unexpectedly-shared target from being damaged before it is noticed.
    """

    parts = _relative_parts(relative)
    if _WINDOWS:
        # ``permission_mode`` has no meaning here: Windows files carry no mode
        # bits, and the new file inherits the folder's access list as any other.
        with _WindowsWalk(root, parts, create=create_parents) as (handle, name):
            try:
                before = _windows.inspect(handle, name)
                if before is not None:
                    _windows_plain_file(before, name)
                _windows.write(handle, name, data, unchanged_since=before)
            except Exception as exc:
                raise _windows_refusal(exc) from exc
        return
    with _Walk(root, parts, create=create_parents) as (dir_fd, name):
        before = _check_target(dir_fd, name)
        temporary = f".neo-write-{secrets.token_hex(6)}"
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=dir_fd,
        )
        try:
            try:
                remaining = memoryview(data)
                while remaining:
                    written = os.write(fd, remaining)
                    if written <= 0:
                        raise OSError("anchored write made no progress")
                    remaining = remaining[written:]
                if permission_mode is not None:
                    if not _exact_mode and permission_mode not in {0o600, 0o644, 0o755}:
                        raise UnsafePath("unsupported restored file mode")
                    os.fchmod(fd, permission_mode)
                elif before is not None:
                    os.fchmod(fd, stat.S_IMODE(before.st_mode))
                os.fsync(fd)
            finally:
                os.close(fd)
            # Re-checked immediately before the rename: the target may have been
            # swapped while the temporary file was being written.
            after = _check_target(dir_fd, name)
            if (before is None) != (after is None) or (
                before is not None
                and after is not None
                and (
                    before.st_dev,
                    before.st_ino,
                    before.st_size,
                    before.st_mtime_ns,
                    before.st_ctime_ns,
                ) != (
                    after.st_dev,
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                )
            ):
                raise UnsafePath("the target changed during the anchored write")
            os.rename(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            try:
                os.unlink(temporary, dir_fd=dir_fd)
            except OSError:
                pass
            raise
        try:
            os.fsync(dir_fd)
        except OSError:
            pass


def write_text(
    root: str | os.PathLike[str],
    relative: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str = "\n",
) -> None:
    """``write_file`` for text, preserving the caller's line ending exactly."""

    body = text.replace("\r\n", "\n").replace("\r", "\n")
    if newline != "\n":
        body = body.replace("\n", newline)
    write_file(root, relative, body.encode(encoding))


def read_file(
    root: str | os.PathLike[str],
    relative: str | os.PathLike[str],
    *,
    max_bytes: int | None = None,
    consume: Callable[[bytes], None] | None = None,
) -> bytes:
    """Read a file through the same anchored walk, refusing links on the way."""

    parts = _relative_parts(relative)
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False) as (handle, name):
            try:
                data, info = _windows.read(handle, name, max_bytes=max_bytes, consume=consume)
            except Exception as exc:
                raise _windows_refusal(exc) from exc
            # Decided from the handle that was read, so there is no gap between
            # checking the file and opening it.
            _windows_plain_file(info, name)
            return data
    with _Walk(root, parts, create=False) as (dir_fd, name):
        before = _check_target(dir_fd, name)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
        try:
            opened = os.fstat(fd)
            if (
                before is None
                or not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            ):
                raise UnsafePath("the target changed while being opened for an anchored read")
            size = 0
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise UnsafePath("The file is too large to read.")
                if consume is None:
                    chunks.append(chunk)
                else:
                    consume(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)


def file_mode(root: str | os.PathLike[str], relative: str | os.PathLike[str]) -> int:
    """Return a regular file's mode through an anchored directory walk."""

    parts = _relative_parts(relative)
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False) as (handle, name):
            found = _windows.inspect(handle, name)
            if found is None:
                raise FileNotFoundError(name)
            _windows_plain_file(found, name)
            # No mode bits on Windows; the one every restore accepts.
            return 0o644
    with _Walk(root, parts, create=False) as (dir_fd, name):
        info = _check_target(dir_fd, name)
        if info is None:
            raise FileNotFoundError(name)
        return stat.S_IMODE(info.st_mode)


def delete(root: str | os.PathLike[str], relative: str | os.PathLike[str]) -> None:
    """Remove a file, refusing anything that is not a plain file in this tree."""

    parts = _relative_parts(relative)
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False) as (handle, name):
            try:
                removed = _windows.delete(handle, name)
            except PermissionError:
                raise
            except OSError as exc:
                raise UnsafePath(f"{name!r} could not be removed: {exc}") from exc
            if removed is not None:
                # Deleted only if it was a plain file; anything else was left alone.
                _windows_plain_file(removed, name)
        return
    with _Walk(root, parts, create=False) as (dir_fd, name):
        _check_target(dir_fd, name)
        try:
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise UnsafePath(f"{name!r} could not be removed: {exc}") from exc


def mkdir(root: str | os.PathLike[str], relative: str | os.PathLike[str]) -> None:
    """Create the leaf directory without following links or creating parents."""

    parts = _relative_parts(relative)
    if _WINDOWS:
        _windows_make_directory(root, parts, parents=False)
        return
    with _Walk(root, parts, create=False) as (dir_fd, name):
        fd = _open_child_dir(dir_fd, name, create=True)
        os.close(fd)


def makedirs(root: str | os.PathLike[str], relative: str | os.PathLike[str]) -> None:
    """Create a directory and its parents, following no links on the way."""

    parts = _relative_parts(relative)
    if _WINDOWS:
        _windows_make_directory(root, parts, parents=True)
        return
    with _Walk(root, parts, create=True) as (dir_fd, name):
        fd = _open_child_dir(dir_fd, name, create=True)
        os.close(fd)


def _windows_make_directory(root, parts: tuple[str, ...], *, parents: bool) -> None:
    with _WindowsWalk(root, parts, create=parents) as (handle, name):
        try:
            _windows.close(_windows.open_dir(handle, name, create=True))
        except FileNotFoundError:
            raise
        except Exception as exc:
            raise _windows_refusal(exc) from exc


def exists(root: str | os.PathLike[str], relative: str | os.PathLike[str]) -> bool:
    try:
        parts = _relative_parts(relative)
    except UnsafePath:
        return False
    if _WINDOWS:
        try:
            with _WindowsWalk(root, parts, create=False) as (handle, name):
                return _windows.inspect(handle, name) is not None
        except PlatformUnsupported:
            raise
        except (OSError, ValueError):
            return False
    try:
        with _Walk(root, parts, create=False) as (dir_fd, name):
            try:
                os.lstat(name, dir_fd=dir_fd)
                return True
            except FileNotFoundError:
                return False
    except PlatformUnsupported:
        # "Cannot check here" is not "does not exist"; a caller must not act on it.
        raise
    except (UnsafePath, FileNotFoundError):
        return False


def within(root: str | os.PathLike[str], candidate: str | os.PathLike[str]) -> str | None:
    """``candidate`` as a path relative to ``root``, or ``None`` if it is outside.

    Lexical only, and deliberately so: it answers "did the caller mean something
    inside this tree", while the anchored walk is what enforces it at open time.
    """

    try:
        return str(Path(candidate).resolve().relative_to(Path(root).resolve()))
    except (ValueError, OSError):
        return None


__all__ = [
    "PLATFORM_UNSUPPORTED_MESSAGE",
    "PlatformUnsupported",
    "UnsafePath",
    "delete",
    "exists",
    "file_mode",
    "makedirs",
    "read_file",
    "root_identity",
    "supported",
    "within",
    "write_file",
    "write_text",
]


def _rename_at(parent: int, source: str, target: str, *, swap: bool) -> bool:
    """False means this filesystem needs the checked rename fallback."""
    import ctypes

    mac = sys.platform == "darwin"
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameatx_np" if mac else "renameat2", None)
    if rename is None:
        return False
    # RENAME_SWAP and RENAME_EXCHANGE are both 2.
    flags = 2 if swap else (4 if mac else 1)
    if rename(parent, os.fsencode(source), parent, os.fsencode(target), flags) == 0:
        return True
    code = ctypes.get_errno()
    if code in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}:
        return False
    raise OSError(code, os.strerror(code))


class KeptFile(UnsafePath):
    """A second save was kept beside the file."""


class Untouched(UnsafePath):
    """The operation failed before it could change the target."""


@contextmanager
def _before_change() -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        if isinstance(exc, FileExistsError):
            detail = "exists"
        elif _windows is not None and isinstance(exc, OSError) and _windows.is_busy(exc):
            detail = "busy"
        elif isinstance(exc, PermissionError):
            detail = "permission"
        elif isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            detail = "full"
        else:
            detail = "failed"
        raise Untouched(detail) from exc


def valid_temporary(name: object) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(r"\.neo-write-[a-zA-Z0-9-]+", name))


def writable(root: Path | int, relative: str) -> bool:
    parts = _relative_parts(relative)
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False) as (handle, name):
            info = _windows.inspect(handle, name)
            return info is not None and not info.attributes & 1
    with _Walk(root, parts, create=False) as (parent, name):
        return os.access(
            name, os.W_OK, dir_fd=parent, effective_ids=os.access in os.supports_effective_ids,
        )


def _digest_at(parent: int, name: str) -> str:
    digest = hashlib.sha256()
    read_file(parent, name, consume=digest.update)
    return digest.hexdigest()


def _verify_version(parent: int, name: str, digest: str, mode: int | None) -> None:
    if mode is not None and file_mode(parent, name) != mode:
        raise UnsafePath("The file permissions changed.")
    if not writable(parent, name) or _digest_at(parent, name) != digest:
        raise UnsafePath("The file changed or is read-only.")


def exact_replace(
    root: Path | int, relative: str, data: bytes | None, expected_hash: str | None,
    expected_mode: int | None, mode: int | None, identity: tuple[int, int],
    *, temporary: str | None = None,
) -> None:
    """Check the version displaced by the rename, including an editor's late save."""
    with _before_change():
        parts = _relative_parts(relative)
        if temporary is not None and (not valid_temporary(temporary) or temporary == parts[-1]):
            raise UnsafePath("Invalid temporary name.")
    if _WINDOWS:
        walk = _WindowsWalk(root, parts, create=data is not None, identity=identity)
        with _before_change(), walk as (handle, name):
            if expected_hash is None:
                if data is not None:
                    _windows.write(
                        handle, name, data, unchanged_since=None, temporary=temporary,
                    )
                elif _windows.inspect(handle, name) is not None:
                    raise FileExistsError(name)
            else:
                with ExitStack() as stack:
                    opened, before = stack.enter_context(
                        _windows.checked(handle, name, expected_hash, deleting=data is None)
                    )
                    if data is None:
                        _windows._set_disposition(opened)
                    else:
                        _windows.write(
                            handle, name, data, unchanged_since=before, temporary=temporary,
                            before_legacy=stack.close,
                        )
        return

    with ExitStack() as stack:
        with _before_change():
            fd = _open_root(root)
            stack.callback(os.close, fd)
            if root_identity(fd) != identity:
                raise UnsafePath("The folder has been replaced.")
            parent, name = stack.enter_context(_Walk(fd, parts, create=data is not None))
        _exact_at(parent, name, data, expected_hash, expected_mode, mode, temporary=temporary)
        os.fsync(parent)


def _link_at(parent: int, source: str, target: str) -> None:
    os.link(source, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)


def _unlink_link(parent: int, source: str, target: str) -> None:
    if not os.path.samestat(os.lstat(source, dir_fd=parent), os.lstat(target, dir_fd=parent)):
        raise UnsafePath("The file changed.")
    os.unlink(source, dir_fd=parent)


def recover_link(
    root: Path, relative: str, temporary: str, identity: tuple[int, int],
) -> None:
    """Undo the extra link left by an interrupted exclusive move."""
    if _WINDOWS:
        return  # Windows renames by handle and never uses the link fallback.
    parts = _relative_parts(relative)
    if not valid_temporary(temporary) or temporary == parts[-1]:
        raise UnsafePath("Invalid temporary name.")
    fd = _open_root(root)
    try:
        if root_identity(fd) != identity:
            raise UnsafePath("The folder has been replaced.")
        with _Walk(fd, parts, create=False) as (parent, name):
            aside = os.lstat(temporary, dir_fd=parent)
            if not stat.S_ISREG(aside.st_mode) or aside.st_nlink != 2:
                return
            # The other name is the file's own, or the one a second save was kept under.
            for other in (name, *os.listdir(parent)):
                try:
                    same = other != temporary and os.path.samestat(
                        aside, os.lstat(other, dir_fd=parent))
                except FileNotFoundError:
                    continue
                if same:
                    _unlink_link(parent, temporary, other)
                    os.fsync(parent)
                    return
    except FileNotFoundError:
        return
    finally:
        os.close(fd)


def _move_free(parent: int, source: str, target: str, *, installing: bool = False) -> None:
    try:
        if _rename_at(parent, source, target, swap=False):
            return
    except FileExistsError as exc:
        if installing:
            raise Untouched("exists") from exc
        raise
    with _before_change() if installing else nullcontext():
        _link_at(parent, source, target)
    _unlink_link(parent, source, target)


def _keep_beside(parent: int, temporary: str | int, name: str) -> str:
    path = PurePosixPath(name)
    number = 1
    while True:
        extra = "" if number == 1 else f" {number}"
        kept = f"{path.stem} (kept by Neo{extra}){path.suffix}"
        try:
            if _WINDOWS:
                _windows._rename_over(temporary, parent, kept, replace=False)
            else:
                _move_free(parent, temporary, kept)
            return kept
        except FileExistsError:
            number += 1


def _restore(parent: int, temporary: str, name: str, ours: str | None) -> None:
    if ours is None:
        _move_free(parent, temporary, name)
        return
    if not _rename_at(parent, temporary, name, swap=True):
        raise UnsafePath("Neo could not put the file back.")
    try:
        _verify_version(parent, temporary, ours, None)
    except OSError as exc:
        if not _rename_at(parent, temporary, name, swap=True):
            raise UnsafePath("Neo could not put the file back.") from exc
        kept = _keep_beside(parent, temporary, name)
        raise KeptFile(f"Neo kept both {name} and {kept}.") from exc
    os.unlink(temporary, dir_fd=parent)


def resolve_temporary(
    root: Path, relative: str, temporary: str, identity: tuple[int, int], digest: str,
    *, discard: bool = False, keep: bool = False, ours: str | None = None,
) -> str | None:
    """Finish a recorded move without overwriting a later save."""
    parts = _relative_parts(relative)
    if not valid_temporary(temporary) or temporary == parts[-1]:
        raise UnsafePath("Invalid temporary name.")
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False, identity=identity) as (parent, name):
            with _windows.checked(parent, temporary, digest, deleting=True) as (handle, _):
                if discard:
                    _windows._set_disposition(handle)
                elif keep:
                    return _keep_beside(parent, handle, name)
                else:
                    if ours is not None:
                        with _windows.checked(parent, name, ours, deleting=True) as (old, _):
                            _windows._set_disposition(old)
                    _windows._rename_over(handle, parent, name, replace=False)
        return None
    fd = _open_root(root)
    try:
        if root_identity(fd) != identity:
            raise UnsafePath("The folder has been replaced.")
        with _Walk(fd, parts, create=False) as (parent, name):
            if _digest_at(parent, temporary) != digest:
                raise UnsafePath("The file changed.")
            kept = None
            if discard:
                os.unlink(temporary, dir_fd=parent)
            elif keep:
                kept = _keep_beside(parent, temporary, name)
            else:
                _restore(parent, temporary, name, ours)
            os.fsync(parent)
            return kept
    finally:
        os.close(fd)


def _exact_at(
    parent: int, name: str, data: bytes | None, digest: str | None,
    expected_mode: int | None, mode: int | None, *, temporary: str | None = None,
) -> None:
    temporary = temporary or f".neo-write-{secrets.token_hex(12)}"
    with _before_change():
        if digest is None:
            if _check_target(parent, name) is not None:
                raise FileExistsError(name)
            if data is None:
                return
        else:
            _verify_version(parent, name, digest, expected_mode)
        if mode is not None and not 0 <= mode <= 0o777:
            raise UnsafePath("Unsupported file permissions.")
    if data is None:
        try:
            moved = _rename_at(parent, name, temporary, swap=False)
        except FileExistsError as exc:
            raise Untouched("exists") from exc
        if not moved:
            with _before_change():
                # Prove we can restore without overwriting before moving the only name.
                _link_at(parent, name, temporary)
                _unlink_link(parent, temporary, name)
                if _check_target(parent, temporary) is not None:
                    raise FileExistsError(temporary)
            os.rename(name, temporary, src_dir_fd=parent, dst_dir_fd=parent)
    else:
        with _before_change():
            ours = hashlib.sha256(data).hexdigest()
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchmod(fd, mode if mode is not None else expected_mode or 0o600)
                    os.fsync(fd)
            except BaseException:
                os.unlink(temporary, dir_fd=parent)
                raise
        try:
            if digest is None:
                _move_free(parent, temporary, name, installing=True)
                return
            if not _rename_at(parent, temporary, name, swap=True):
                with _before_change():
                    _verify_version(parent, name, digest, expected_mode)
                os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
                return
        except BaseException:
            try:
                _verify_version(parent, temporary, ours, None)
            except OSError:
                pass
            else:
                os.unlink(temporary, dir_fd=parent)
            raise
    try:
        _verify_version(parent, temporary, digest, expected_mode)
    except BaseException:
        _restore(parent, temporary, name, ours if data is not None else None)
        raise
    os.unlink(temporary, dir_fd=parent)


def remove_empty(root: Path, relative: str, identity: tuple[int, int]) -> None:
    parts = _relative_parts(relative)
    if _WINDOWS:
        with _WindowsWalk(root, parts, create=False, identity=identity) as (handle, name):
            _windows.remove_empty(handle, name)
        return
    fd = _open_root(root)
    try:
        if root_identity(fd) != identity:
            raise UnsafePath("The folder has been replaced.")
        with _Walk(fd, parts, create=False) as (parent, name):
            os.rmdir(name, dir_fd=parent)
    finally:
        os.close(fd)
