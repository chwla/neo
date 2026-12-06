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
"""

from __future__ import annotations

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


def _write_marker(marker: dict[str, Any]) -> None:
    root = runtime_root()
    temporary = root / f".{MARKER}.{uuid.uuid4().hex}"
    try:
        temporary.write_text(json.dumps(marker, indent=2), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, root / MARKER)
    except OSError:
        _LOG.warning("shader_cache_marker_not_written", exc_info=True)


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


def ensure(server: Path, install_id: str | None, *, verified: bool) -> dict[str, str]:
    """The variables a confined launch needs to use the cache, filling it first if need be.

    Empty when there is no cache to use: another platform, an unverified engine, a fill
    that did not work here. The launch then compiles for itself.
    """

    if not install_id or not verified or not _supported():
        return {}
    basis = _basis(install_id)
    with _LOCK:
        marker = _read_marker()
        current = all(marker.get(key) == value for key, value in basis.items())
        if current and not marker.get("works"):
            return {}
        if not current or not _filled(install_id):
            filled = _list_devices(server, install_id, read_only=False)
            read = _list_devices(server, install_id, read_only=True) if filled else None
            works = read is not None and read < READ_SECONDS and _filled(install_id)
            _write_marker({**basis, "works": works, "fill_seconds": filled,
                           "read_seconds": read, "at": time.time()})
            _LOG.info("shader_cache_filled works=%s fill=%s read=%s", works, filled, read)
            if not works:
                return {}
            _forget_old(install_id)
    return _variables(install_id, read_only=True)


def _forget_old(install_id: str) -> None:
    """Remove folders left by engine builds long gone; only ever Neo's own.

    Not those of other builds in general: another copy of Neo may be using one.
    """

    root = sandbox.user_cache_dir()
    if not root:
        return
    for folder in Path(root).glob(f"{PREFIX}*"):
        if folder.name == _suffix(install_id) or folder.is_symlink() or not folder.is_dir():
            continue
        if time.time() - folder.stat().st_mtime > KEEP_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)


def status() -> dict[str, Any]:
    """Whether launches use the cache, for the status report."""

    marker = _read_marker()
    return {"supported": _supported(), "works": bool(marker.get("works")),
            "fill_seconds": marker.get("fill_seconds"), "read_seconds": marker.get("read_seconds")}
