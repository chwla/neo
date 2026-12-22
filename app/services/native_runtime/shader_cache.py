"""macOS: compile the engine's GPU programs once, so confined launches need not.

llama.cpp compiles its Metal programs when it starts (about 5 s on an M5) and macOS caches
the result. A confined engine may not write that cache, so it compiled again at every
launch. Instead they are compiled once per engine build, by the verified engine binary
alone: no model, no input, no network. It runs under its own profile, which denies
everything except what listing the GPU needs, and may write one folder
(``sandbox.macos_fill_profile``).

That folder is Neo's own. ``DIRHELPER_USER_DIR_SUFFIX`` moves the engine's cache out of
the one this user's other apps share, so nothing here can read or change theirs. Launches
that load a model keep the strict profile, which cannot write the folder, and are told to
treat the cache as read-only (``MTL_SHADER_CACHE_READ_ONLY``).

Apple documents neither variable. So the result is tested after each fill, and again for
each macOS build: if a launch would still compile, both are dropped and launches go back
to compiling for themselves, as slow and as confined as before.

One folder serves one running engine at a time. While an engine has a folder open, a second
engine started on the same folder does not use it and compiles (about 8 s on an M5, against
0.5 s), and a copy of the folder is not accepted either. So there are ``SLOTS`` folders, each
filled in place the same way; the supervisor gives each running engine one that no other
running engine uses. Neo runs at most a chat engine and a memory engine at once.

macOS also ties the compiled programs to where the engine is: after Neo's data folder is moved
or renamed, the engine may no longer find them. So the marker records the engine's path, and an
engine at another path has the folder filled and tested again.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.core.config import get_base_settings
from app.services.native_runtime import sandbox
from app.services.native_runtime.paths import runtime_root

_LOG = logging.getLogger("neo.native_runtime.shader_cache")

MARKER = "shader-cache.json"
PREFIX = "app.neo.engine."
FILL_TIMEOUT = 60.0
#: Reading the cached programs takes well under a tenth of a second; compiling takes
#: seconds on every Mac. Anything slower than this was compiled.
READ_SECONDS = 1.5
#: How long another build's folder is kept. Filling it again costs seconds, once.
KEEP_SECONDS = 30 * 86400.0
#: Folders per engine build: one for each engine that may run at the same time.
SLOTS = 2
_LOCK = threading.Lock()


def _supported() -> bool:
    settings = get_base_settings()
    return (
        sys.platform == "darwin"
        and platform.machine().lower() == "arm64"
        and settings.native_metal_cache_fill
        and sandbox.protection().sandbox == "seatbelt"
    )


def _suffix(install_id: str) -> str:
    return PREFIX + re.sub(r"[^A-Za-z0-9_.-]", "_", install_id)


def _key(install_id: str, slot: int) -> str:
    """The name a slot's folder is kept under: slot 0 is the build's own, as before."""

    return install_id if slot == 0 else f"{install_id}.slot{slot}"


def _folder(install_id: str) -> Path | None:
    root = sandbox.user_cache_dir()
    return Path(root) / _suffix(install_id) if root else None


def _filled(install_id: str) -> bool:
    folder = _folder(install_id)
    if folder is None:
        return False
    return any(path.stat().st_size > 0 for path in folder.glob("com.apple.metal/*/libraries.data"))


def _basis(install_id: str) -> dict[str, str]:
    return {"install_id": install_id, "system": f"{platform.mac_ver()[0]} {os.uname().version}"}


def _read_marker() -> dict[str, Any]:
    try:
        marker = json.loads((runtime_root() / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return marker if isinstance(marker, dict) else {}


def _slots(marker: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The marker's slot records, keeping only well-formed ones (older or damaged markers
    may hold anything there)."""

    slots = marker.get("slots")
    if not isinstance(slots, dict):
        return {}
    return {name: entry for name, entry in slots.items()
            if isinstance(name, str) and isinstance(entry, dict)}


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _write_marker(marker: dict[str, Any]) -> None:
    root = runtime_root()
    temporary = root / f".{MARKER}.{uuid.uuid4().hex}"
    try:
        temporary.write_text(json.dumps(marker, indent=2), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, root / MARKER)
    except OSError:
        _LOG.warning("shader_cache_marker_not_written", exc_info=True)


@contextlib.contextmanager
def _shared_lock(timeout: float = 2 * FILL_TIMEOUT + 5) -> Iterator[bool]:
    """Hold the engine home's fill lock, shared by every Neo process using it: True when held.

    Two fills of one folder at once can each catch the other's half-written programs and
    record that the cache does not work, for as long as the build lasts; two writes of the
    marker can drop each other's slots. False when another process held it for longer than
    a fill can take: this launch then compiles for itself rather than fill alongside.
    """

    import fcntl

    try:
        descriptor = os.open(runtime_root() / f".{MARKER}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield True  # no lock to be had (no engine home yet): as before
        return
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    _LOG.warning("shader_cache_lock_busy")
                    yield False
                    return
                time.sleep(0.05)
        yield True
    finally:
        os.close(descriptor)  # releases the lock


def _variables(install_id: str, *, read_only: bool) -> dict[str, str]:
    variables = {"DIRHELPER_USER_DIR_SUFFIX": _suffix(install_id)}
    if read_only:
        variables["MTL_SHADER_CACHE_READ_ONLY"] = "1"
    return variables


def _list_devices(server: Path, install_id: str, *, read_only: bool) -> float | None:
    """Seconds the engine took to list its devices, confined; None when it failed."""

    from app.services.native_runtime.installer import clean_env

    folder = _folder(install_id)
    if folder is None:
        return None
    with tempfile.TemporaryDirectory(prefix="neo-engine-shaders-") as tmp:
        profile = sandbox.macos_fill_profile(server, None if read_only else folder)
        started = time.monotonic()
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, verified binary
                [sandbox.SANDBOX_EXEC, "-p", profile, str(server), "--list-devices"],
                cwd=server.parent, stdin=subprocess.DEVNULL, capture_output=True,
                env={**clean_env(Path(tmp)), **_variables(install_id, read_only=read_only)},
                timeout=FILL_TIMEOUT, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return time.monotonic() - started if done.returncode == 0 else None


def ensure(
    server: Path, install_id: str | None, *, verified: bool, slot: int = 0
) -> dict[str, str]:
    """The variables a confined launch needs to use the cache, filling it first if need be.

    Empty when there is no cache to use: another platform, an unverified engine, a fill
    that did not work here. The launch then compiles for itself. ``slot`` is the folder
    for this engine (see the module's notes); when that one cannot be filled, slot 0's is
    used, which is what every launch did before slots.
    """

    return ensure_with_slot(server, install_id, verified=verified, slot=slot)[0]


def ensure_with_slot(
    server: Path, install_id: str | None, *, verified: bool, slot: int = 0
) -> tuple[dict[str, str], int | None]:
    """``ensure``, and the slot whose folder the variables name (None: no cache).

    A problem with the cache, its marker or its folders never stops a launch: the launch
    compiles for itself, confined exactly as it would be with the cache.
    """

    try:
        if not install_id or not verified or not _supported():
            return {}, None
        slot = slot if isinstance(slot, int) and 0 < slot < SLOTS else 0
        with _LOCK, _shared_lock() as held:
            if not held:
                return {}, None
            if not _ensure_slot(server, install_id, 0):
                return {}, None
            if slot and not _ensure_slot(server, install_id, slot):
                slot = 0
        return _variables(_key(install_id, slot), read_only=True), slot
    except Exception:  # noqa: BLE001 - logged; the launch goes on without the cache
        _LOG.warning("shader_cache_unavailable", exc_info=True)
        return {}, None


def _ensure_slot(server: Path, install_id: str, slot: int) -> bool:
    """Whether the slot's folder is filled and works, filling it if need be. Under _LOCK
    and the shared lock."""

    basis = {**_basis(install_id), "engine": str(server)}
    key = _key(install_id, slot)
    marker = _read_marker()
    current = all(marker.get(name) == value for name, value in basis.items())
    slots = _slots(marker) if current else {}
    record = (marker if current else {}) if slot == 0 else slots.get(str(slot), {})
    # Only a true or false "works" is a result; anything else is filled (and tested) again.
    works = record.get("works")
    if works is False:
        return False
    if works is True and _filled(key):
        return True
    filled = _list_devices(server, key, read_only=False)
    read = _list_devices(server, key, read_only=True) if filled else None
    works = read is not None and read < READ_SECONDS and _filled(key)
    entry = {"works": works, "fill_seconds": filled, "read_seconds": read, "at": time.time()}
    if slot == 0:
        _write_marker({**basis, **entry, **({"slots": slots} if slots else {})})
    else:
        _write_marker({**marker, "slots": {**slots, str(slot): entry}})
    _LOG.info("shader_cache_filled slot=%s works=%s fill=%s read=%s", slot, works, filled, read)
    if works and slot == 0:
        _forget_old(install_id)
    return works


def _forget_old(install_id: str) -> None:
    """Remove folders left by engine builds long gone; only ever Neo's own.

    Not those of other builds in general: another copy of Neo may be using one.
    """

    root = sandbox.user_cache_dir()
    if not root:
        return
    keep = {_suffix(_key(install_id, slot)) for slot in range(SLOTS)}
    for folder in Path(root).glob(f"{PREFIX}*"):
        if folder.name in keep or folder.is_symlink() or not folder.is_dir():
            continue
        if time.time() - folder.stat().st_mtime > KEEP_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)


def status() -> dict[str, Any]:
    """Whether launches use the cache, for the status report."""

    marker = _read_marker()
    try:
        supported = _supported()
    except Exception:  # noqa: BLE001 - a status report must not fail
        supported = False
    return {"supported": supported, "works": marker.get("works") is True,
            "fill_seconds": _number(marker.get("fill_seconds")),
            "read_seconds": _number(marker.get("read_seconds")),
            "slots": {number: entry.get("works") is True
                      for number, entry in _slots(marker).items()}}
