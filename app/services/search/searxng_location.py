"""Where the built-in SearXNG lives: in this user's application-data folder.

Neo used to keep SearXNG (its source tree and, in ``.deps``, its packages) inside the code
folder, under ``data/searxng``. A copy of Neo whose code folder cannot be written -- an app
bundle, a read-only install -- cannot do that, and one code folder may serve several users.
So the tree now lives in the per-user application-data folder the built-in engine already
uses (``~/Library/Application Support/Neo/searxng`` on macOS, ``%LOCALAPPDATA%\\Neo\\searxng``
on Windows, ``$XDG_DATA_HOME/neo/searxng`` elsewhere). ``NEO_SEARXNG_SOURCE_DIR`` still wins.

**Trust.** ``.deps`` goes on Python's import path, so whoever can write it can run code in
Neo. The per-user folder is used only while it, and every folder above it up to the
application-data folder, belongs to this user, is no symbolic link, and nobody else may
write it. Otherwise Neo leaves it alone and says why (search falls back to other providers).

**Migration.** A tree an earlier Neo installed in the code folder is copied, not moved: into
a staging folder beside the new place, checked file by file (sizes and SHA-256) against the
original, then renamed into place in one step, with a note of where it came from. Until that
has happened the old tree keeps serving searches; if anything fails the staging folder goes
and the old tree is untouched. **Rollback:** remove the new folder (or set
``NEO_SEARXNG_SOURCE_DIR`` to the old one) and Neo uses the old tree again; going back to a
Neo before this change uses it too, since it was never changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import time
from pathlib import Path

from app.core.config import get_settings
from app.core.paths import IS_WINDOWS, install_root

logger = logging.getLogger(__name__)

#: Written into a complete SearXNG tree by ``searxng_install.fetch_source``.
TREE_MARKER = ".neo-searxng"
#: Written into a migrated tree: where it was copied from, and when.
MIGRATED = ".neo-migrated-from.json"


def explicit() -> Path | None:
    """The folder ``NEO_SEARXNG_SOURCE_DIR`` names, if it names one other than the default.

    (The setting cannot say whether it was set: Neo anchors its relative default by assigning
    it, which counts as setting it. So a value other than the anchored default is explicit.)
    """
    from app.core import paths as core_paths

    value = Path(get_settings().searxng_source_dir).expanduser()
    value = (value if value.is_absolute() else core_paths.install_root() / value).resolve()
    if value == (core_paths.install_root() / "data" / "searxng").resolve():
        return None
    return value


def app_data() -> Path:
    from app.services.native_runtime.paths import native_home

    return native_home()


def user_dir() -> Path:
    return app_data() / "searxng"


def legacy_dir() -> Path:
    return (install_root() / "data" / "searxng").resolve()


def complete(tree: Path) -> bool:
    return (tree / TREE_MARKER).is_file() and (tree / "searx" / "webapp.py").is_file()


def _uid() -> int:
    return os.getuid()


def untrusted(path: Path, stop: Path | None = None) -> str | None:
    """Why ``path`` (and its parents up to ``stop``) may not go on the import path, or None.

    A folder that does not exist yet is fine: Neo creates it, privately.
    """
    if IS_WINDOWS:
        return None  # ACLs are not checked here; not exercised on Windows yet
    uid = _uid()
    current = path
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            info = None
        except OSError as exc:
            return f"{current} cannot be checked ({exc.strerror})"
        if info is not None:
            if stat.S_ISLNK(info.st_mode):
                return f"{current} is a symbolic link"
            if info.st_uid != uid:
                return f"{current} belongs to another user"
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return f"others may write {current}"
        if stop is None or current == stop or current.parent == current:
            return None
        current = current.parent


def source_dir() -> Path:
    """The SearXNG tree to use (or to install into)."""
    chosen = explicit()
    if chosen is not None:
        return chosen
    new = user_dir()
    if complete(new) or not complete(legacy_dir()):
        return new
    return legacy_dir()  # not migrated yet: the old tree keeps working


def check(tree: Path | None = None) -> str | None:
    """Why the tree in use must not be used, or None. Only the per-user folder is checked:
    an explicit folder is the operator's choice, the code folder is where the code runs."""
    if tree is None:
        from app.services.search.searxng_embedded import _source_dir

        tree = _source_dir()
    if tree != user_dir():
        return None
    return untrusted(tree / ".deps", stop=app_data()) or untrusted(tree, stop=app_data())


def _files(root: Path) -> dict[str, tuple[int, str]]:
    found: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise OSError(f"symbolic link in the tree: {path.relative_to(root)}")
        if path.is_file() and "__pycache__" not in path.parts:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(block)
            found[path.relative_to(root).as_posix()] = (path.stat().st_size, digest.hexdigest())
    return found


def migrate() -> str:
    """Copy an old tree from the code folder into the per-user folder, once; what happened.

    Returns "explicit", "none" (nothing to move), "done" (already), "untrusted", "migrated"
    or "failed". The old tree is never changed.
    """
    if explicit() is not None:
        return "explicit"
    old, new = legacy_dir(), user_dir()
    if complete(new):
        return "done"
    if not complete(old):
        return "none"
    reason = untrusted(new.parent, stop=app_data())
    if reason:
        logger.warning("SearXNG was not moved to %s: %s", new, reason)
        return "untrusted"
    staging = new.with_name(new.name + ".migrating")
    try:
        if staging.exists():
            shutil.rmtree(staging)
        new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copytree(old, staging, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        if _files(staging) != _files(old):
            raise OSError("the copy does not match the original")
        (staging / MIGRATED).write_text(json.dumps({"from": str(old), "at": time.time()}),
                                        encoding="utf-8")
        os.chmod(staging, 0o700)
        if new.exists():
            if any(new.iterdir()):
                raise OSError(f"{new} already holds something that is not a SearXNG tree")
            new.rmdir()
        staging.rename(new)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        logger.warning("SearXNG could not be moved to %s (%s); the copy in %s keeps serving "
                       "searches.", new, exc.strerror or exc, old)
        return "failed"
    logger.info("SearXNG moved to %s; the old copy in %s is no longer used and may be "
                "deleted.", new, old)
    return "migrated"
