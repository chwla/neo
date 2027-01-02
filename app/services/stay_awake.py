"""Keep the computer from falling asleep while Neo is working on something.

A long answer, a research run, a coding task or a model download stops halfway when the
computer goes to sleep by itself. While such work runs, the system is asked to stay awake, the
way a film player asks for it; the screen may still switch off, and closing a laptop still puts
it to sleep. The request ends by itself with the work, and with Neo.

macOS has ``caffeinate`` for this, Linux ``systemd-inhibit``, and Windows a system call. Where
none of them is there, as in a container, nothing happens.
"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from app.services import chat_prefs

_LOG = logging.getLogger("neo.stay_awake")

PREFERENCE = "stay_awake"
#: Work shorter than this is over long before any computer goes to sleep.
WAIT_SECONDS = 30.0
#: Kept a little longer, so the steps of a workflow or a queue do not let go in between.
LINGER_SECONDS = 60.0

_LOCK = threading.Lock()
_CHANGED = threading.Condition(_LOCK)
_working = 0
_keeper: threading.Thread | None = None

_WINDOWS_KEEP = 0x80000000 | 0x00000001  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
_WINDOWS_LET_GO = 0x80000000


def _command() -> list[str] | None:
    """The program that keeps this system awake for as long as it runs."""

    if sys.platform == "darwin":
        path = shutil.which("caffeinate")
        # -w ends it with Neo, however Neo ends.
        return [path, "-i", "-w", str(os.getpid())] if path else None
    if sys.platform.startswith("linux"):
        path = shutil.which("systemd-inhibit")
        waits = shutil.which("tail")
        if path and waits:
            return [path, "--what=idle:sleep", "--who=Neo", "--why=Neo is working",
                    "--mode=block", waits, "-f", f"--pid={os.getpid()}", "/dev/null"]
    return None


def available() -> bool:
    return sys.platform == "win32" or _command() is not None


def wanted() -> bool:
    return chat_prefs.get_preference(PREFERENCE) != "0"


def choose(on: bool) -> None:
    chat_prefs.set_preference(PREFERENCE, "1" if on else "0")


@contextmanager
def _held() -> Iterator[None]:
    if sys.platform == "win32":
        # Belongs to the thread that asked: the keeper asks and lets go itself.
        ctypes.windll.kernel32.SetThreadExecutionState(_WINDOWS_KEEP)
        try:
            yield
        finally:
            ctypes.windll.kernel32.SetThreadExecutionState(_WINDOWS_LET_GO)
        return
    command = _command()
    if command is None:
        yield
        return
    program = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        yield
    finally:
        program.terminate()
        try:
            program.wait(5)
        except subprocess.TimeoutExpired:
            program.kill()
            program.wait()


def _keep() -> None:
    global _keeper

    try:
        with _CHANGED:
            _CHANGED.wait_for(lambda: _working == 0, WAIT_SECONDS)
            if _working == 0:
                return
        with _held():
            while True:
                with _CHANGED:
                    _CHANGED.wait_for(lambda: _working == 0)
                    if not _CHANGED.wait_for(lambda: _working > 0, LINGER_SECONDS):
                        return
    except Exception:  # noqa: BLE001 - the work goes on, awake or not
        _LOG.warning("stay_awake_failed", exc_info=True)
    finally:
        with _CHANGED:
            _keeper = None
            if _working:
                _start()


def _start() -> None:
    global _keeper

    _keeper = threading.Thread(target=_keep, name="neo-awake", daemon=True)
    _keeper.start()


@contextmanager
def working(*, asked: bool = False) -> Iterator[None]:
    """Around work the person waits for. Costs nothing when it is short. ``asked`` when the
    caller has looked at the preference, which belongs to a profile."""

    global _working

    try:
        on = asked or wanted()
    except Exception:  # noqa: BLE001 - a preference that cannot be read is the default
        on = True
    if not on:
        yield
        return
    with _CHANGED:
        _working += 1
        if _keeper is None:
            _start()
    try:
        yield
    finally:
        with _CHANGED:
            _working -= 1
            _CHANGED.notify_all()
