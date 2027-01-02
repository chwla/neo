"""Installing the speech engine from the settings page, beside Neo's own packages.

The engine is an extra because it is large (60 to 130 MB to download). It used to need a typed
command and a restart, which is no way for most people to get voice input.

It goes the way Neo's built-in search goes (``search/searxng_install``): into a folder of its
own in the person's application data, put on the import path after Neo's own packages, so Neo's
versions win and nothing a running Neo has loaded is replaced. Only the exact files named in
``requirements.txt`` beside this module are accepted (version and SHA-256), and only ready-made
packages: nothing is built, so no package gets to run a script of its own. The new folder takes
its place only after the engine was loaded from it once, in a process of its own.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import platform
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from app.core.paths import in_container
from app.services.native_runtime.paths import native_home
from app.services.search import searxng_install as shared
from app.services.search.searxng_location import untrusted

logger = logging.getLogger(__name__)

REQUIREMENTS = Path(__file__).with_name("requirements.txt")
#: Roughly what is downloaded, to set an expectation before the button is pressed.
DOWNLOAD_MB = {"darwin": 60, "win32": 85}.get(sys.platform, 130)
#: Loads the engine the way Neo will: its own packages first, the new folder after them.
_LOADS = "import sys; sys.path.append(sys.argv[1]); import faster_whisper"
LOAD_TIMEOUT = 120.0

_MESSAGES = {
    "network": "The voice engine could not be downloaded. Check the internet connection.",
    "timeout": "Installing the voice engine took too long and was stopped.",
    "no_installer": "Neo found nothing to install the voice engine with. Install pip or uv.",
    "disk": "There is not enough disk space for the voice engine.",
    "permission": "Neo is not allowed to write its folder for the voice engine.",
    "busy": "The voice engine is already being installed.",
    "in_use": "The voice engine is in use and could not be replaced. Restart Neo and try again.",
    "does_not_load": "The voice engine was downloaded but does not run on this computer.",
}
if sys.platform == "win32":
    _MESSAGES["does_not_load"] += (
        " It needs the Microsoft Visual C++ Redistributable, which is free from Microsoft."
    )
_FAILED = "The voice engine could not be installed."

_lock = threading.Lock()
_stop: threading.Event | None = None
_reported: set[str] = set()


def _folder() -> Path:
    # Compiled packages fit one version of Python only.
    return native_home() / "voice" / f"py{sys.version_info[0]}{sys.version_info[1]}"


def add_to_path() -> None:
    """Make an engine installed here importable, never from a folder others could write."""
    deps = _folder() / ".deps"
    if str(deps) in sys.path or not deps.is_dir():
        return
    if reason := untrusted(deps, stop=native_home()):
        if reason not in _reported:
            _reported.add(reason)
            logger.warning("The voice engine is not used: %s", reason)
        return
    sys.path.append(str(deps))
    importlib.invalidate_caches()


def installed() -> bool:
    add_to_path()
    return importlib.util.find_spec("faster_whisper") is not None


def why_not() -> str:
    """Why this computer cannot get the engine with a button, or nothing."""
    if in_container():
        return "Neo runs in a container. Build it with NEO_WITH_VOICE=1 to have voice input."
    machine = platform.machine().lower()
    if (sys.platform == "darwin" and machine == "x86_64") or (
        sys.platform == "win32" and machine == "arm64"
    ):
        return "The voice engine is not made for this kind of computer."
    return ""


def status() -> dict:
    return {"installing": _stop is not None, "download_mb": DOWNLOAD_MB, "why_not": why_not()}


def cancel() -> bool:
    if stop := _stop:
        stop.set()
    return stop is not None


def _install(stop: threading.Event) -> None:
    folder = _folder()
    if reason := untrusted(folder, stop=native_home()):
        logger.warning("The voice engine was not installed: %s", reason)
        raise shared.InstallError("permission")
    for one in reversed([folder, *folder.parents]):
        one.mkdir(exist_ok=True, mode=0o700)  # with ``parents`` only the last one would be private
    with shared._install_lock(folder / ".install.lock") as keep_fd:
        name, command = shared.installer()
        deps, partial = folder / ".deps", folder / ".deps.partial"
        shared._remove(partial)
        tail: list[str] = []
        options = ["--python", sys.executable] if name == "uv" else [
            "--disable-pip-version-check", "--no-warn-script-location", "--no-input"]
        try:
            code, tail = shared._run(
                [*command, "install", *options, "--require-hashes", "--only-binary", ":all:",
                 "--target", str(partial), "-r", str(REQUIREMENTS)],
                timeout=shared.INSTALL_TIMEOUT, keep_fd=keep_fd, stop=stop)
            if not code:
                code, tail = shared._run([sys.executable, "-P", "-c", _LOADS, str(partial)],
                                        timeout=LOAD_TIMEOUT, keep_fd=keep_fd, stop=stop)
                if code:
                    raise shared.InstallError("does_not_load")
            if code:
                raise shared.InstallError(shared._classify("\n".join(tail)))
            if sys.platform != "win32":
                partial.chmod(0o700)  # where new folders are open to a group, it would not be used
            shared._place(partial, deps)
        except (shared.InstallError, OSError) as exc:
            for line in tail:
                logger.warning("  %s", shared.redact(line))
            shared._remove(partial)
            if isinstance(exc, shared.InstallError):
                raise
            raise shared.InstallError(shared._classify(str(exc))) from None
    add_to_path()
    if not installed():
        raise shared.InstallError("permission" if untrusted(deps, stop=native_home()) else "")


def install() -> Iterator[dict]:
    """Install the engine; what happens, as it happens. It goes on when nobody listens."""
    global _stop
    if installed():
        yield {"type": "done", "message": "The voice engine is installed."}
        return
    if reason := why_not():
        yield {"type": "error", "message": reason}
        return
    stop = threading.Event()
    with _lock:
        if _stop is not None:
            yield {"type": "error", "message": _MESSAGES["busy"]}
            return
        _stop = stop
    failed: list[str] = []

    def work() -> None:
        global _stop
        try:
            _install(stop)
        except shared.InstallError as exc:
            failed.append(exc.category)
            logger.warning("Installing the voice engine failed: %s", exc.category)
        except Exception:
            failed.append("")
            logger.exception("Installing the voice engine failed")
        finally:
            _stop = None

    thread = threading.Thread(target=work, name="voice-engine-install", daemon=True)
    thread.start()
    began = time.monotonic()
    while thread.is_alive():
        yield {"type": "progress", "message": "Installing the voice engine",
               "seconds": int(time.monotonic() - began)}
        thread.join(timeout=1.0)
    if failed == ["stopped"]:
        yield {"type": "cancelled", "message": "Stopped. Nothing was installed."}
    elif failed:
        yield {"type": "error", "message": _MESSAGES.get(failed[0], _FAILED)}
    else:
        yield {"type": "done", "message": "The voice engine is installed."}
