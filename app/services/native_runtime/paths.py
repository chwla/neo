"""Where the engine lives, and the lock that keeps two Neo processes from installing at once.

The engine and its models are machine-level: one copy serves every profile and every
data directory on this computer. What belongs to one running Neo (the per-launch key
files, the records of the processes it started) lives under that Neo's own data root,
which sandboxed agent runs can never read.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from app.core.config import get_base_settings
from app.core.paths import IS_WINDOWS, private_dir_mode


def native_home() -> Path:
    settings = get_base_settings()
    if settings.native_home:
        return Path(settings.native_home).expanduser().resolve()
    if IS_WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base).resolve() / "Neo"
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "Neo").resolve()
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser().resolve() / "neo"


def runtime_root() -> Path:
    """Installed engine builds, one folder each, plus ``current.json``."""

    return native_home() / "runtime" / "llama.cpp"


def models_root() -> Path:
    return native_home() / "models"


def instances_dir() -> Path:
    """Per-launch key files and process records of this Neo's engine instances."""

    from app.services.isolation.roots import data_root

    return data_root() / "runtime" / "instances"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=private_dir_mode())
    if not IS_WINDOWS:
        os.chmod(path, private_dir_mode())
    else:
        from app.core.paths import restrict_to_owner

        restrict_to_owner(path)
    return path


class LockTimeout(TimeoutError):
    """Another Neo process held the lock for longer than this one would wait."""


@contextlib.contextmanager
def machine_lock(name: str, timeout: float = 600.0) -> Iterator[None]:
    """An exclusive, cross-process lock on ``<native_home>/<name>.lock``.

    The operating system releases it when the holder exits, however it exits, so a
    crash mid-install leaves nothing stale behind.
    """

    home = ensure_private_dir(native_home())
    with file_lock(home / f"{name}.lock", timeout=timeout):
        yield


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 600.0) -> Iterator[None]:
    """An exclusive, cross-process lock on ``path``; ``timeout=0`` tries once."""

    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                if IS_WINDOWS:
                    import msvcrt

                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"{path} is held by another Neo process") from None
                time.sleep(0.2)
        try:
            yield
        finally:
            if IS_WINDOWS:
                import msvcrt

                with contextlib.suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
