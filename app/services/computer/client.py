"""Starts the helper program (``host.py``), talks to it, and ends it."""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.core.paths import IS_WINDOWS

HOST = Path(__file__).resolve().parent / "host.py"
START_SECONDS = 15


class ComputerError(RuntimeError):
    """Something could not be done, in words for the model and the person.

    ``kind``: permission, gone, changed, busy, off, refused, stopped or failed.
    """

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


STOPPED = "The person stopped Neo's use of the computer."

#: A Mac gives the right to use other apps to the app that started a program: started from
#: a Terminal, that would be Terminal and everything ever run in it. This one only starts the
#: helper, so the right is the helper's alone. It is made once and never changed, because the
#: Mac takes a changed app for a new one and asks again.
_LAUNCHER = """try
    do shell script "exec " & quoted form of (system attribute "NEO_COMPUTER_PYTHON") & " -I " ¬
        & quoted form of (system attribute "NEO_COMPUTER_HOST")
end try
"""


def _mac_folder() -> Path:
    return Path.home() / "Library" / "Application Support" / "Neo"


def mac_program() -> Path:
    """The helper's program, copied to a folder the Mac lets every app read.

    Neo itself may sit on the Desktop or in Documents. The helper is an app of its own there,
    and the Mac would first ask the person whether it may look into that folder.
    """

    sources = [HOST, *sorted((HOST.parent / "drivers").glob("mac*.py"))]
    contents = [source.read_bytes() for source in sources]
    # Named after what is in it: two versions of Neo used to overwrite each other's program.
    name = hashlib.sha256(b"\0".join(contents)).hexdigest()[:12]
    folder = _mac_folder() / "helper" / name
    for source, content in zip(sources, contents, strict=True):
        target = folder / source.relative_to(HOST.parent)
        if target.exists() and target.read_bytes() == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fresh = target.with_suffix(f".{os.getpid()}.tmp")
        fresh.write_bytes(content)
        fresh.replace(target)
    os.utime(folder)
    _clear_old_programs(folder)
    return folder / HOST.name


def _clear_old_programs(current: Path) -> None:
    """Programs of versions nobody has started for a month."""

    long_ago = time.time() - 30 * 24 * 3600
    for other in current.parent.iterdir():
        try:
            if other.is_dir() and re.fullmatch(r"[0-9a-f]{12}", other.name) and (
                other != current and other.stat().st_mtime < long_ago
            ):
                shutil.rmtree(other, ignore_errors=True)
        except OSError:
            continue


def mac_app() -> Path:
    """The helper app, made on first use from what every Mac has."""

    folder = _mac_folder()
    target = folder / "Neo Helper.app"
    if target.exists():
        return target
    folder.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".helper-", dir=folder))
    try:
        (work / "main.applescript").write_text(_LAUNCHER, encoding="utf-8")
        made = work / "Neo Helper.app"
        info = made / "Contents" / "Info.plist"
        for command in (
            ["/usr/bin/osacompile", "-o", str(made), str(work / "main.applescript")],
            ["/usr/bin/plutil", "-replace", "LSUIElement", "-bool", "true", str(info)],
            ["/usr/bin/plutil", "-replace", "CFBundleIdentifier", "-string", "app.neo.helper",
             str(info)],
            ["/usr/bin/codesign", "--force", "-s", "-", str(made)],
        ):
            done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
            if done.returncode:
                raise ComputerError(f"Neo could not prepare its helper: {done.stderr.strip()}")
        try:
            made.rename(target)
        except OSError:
            if not target.exists():  # another Neo was quicker
                raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return target


class Helper:
    """One running helper. Requests go one at a time; a stop does not wait for its turn."""

    def __init__(self, stopped: Callable[[], None]) -> None:
        self._stopped = stopped
        self._turn = threading.Lock()
        self._answers: queue.Queue[dict | None] = queue.Queue()
        self._number, self.pid, self.alive = 0, 0, False
        self._process: subprocess.Popen | None = None
        self._folder: Path | None = None
        self._start()

    def _start(self) -> None:
        self._open_line()
        ready: queue.Queue[dict] = queue.Queue()
        context = contextvars.copy_context()
        threading.Thread(
            target=context.run, args=(self._listen, ready), name="neo-computer", daemon=True
        ).start()
        try:
            self.pid = ready.get(timeout=START_SECONDS)["pid"]
        except queue.Empty:
            self.end()
            raise ComputerError("Neo's helper did not start.") from None
        self.alive = True

    def _open_line(self) -> None:
        if sys.platform != "darwin":
            self._process = subprocess.Popen(
                [sys.executable, "-I", str(HOST)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0,
            )
            self._reader = open(
                self._process.stdout.fileno(), encoding="utf-8", newline="\n", closefd=False
            )
            self._writer = open(
                self._process.stdin.fileno(), "w", encoding="utf-8", newline="\n", closefd=False
            )
            return
        app, program = mac_app(), mac_program()
        # In a folder only this person can enter. macOS limits such a path to 104 characters.
        folder = tempfile.mkdtemp(prefix="neo-")
        if len(folder) > 90:
            os.rmdir(folder)
            folder = tempfile.mkdtemp(prefix="neo-", dir="/tmp")
        self._folder = Path(folder)
        where = self._folder / "line"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(where))
            listener.listen(1)
            listener.settimeout(START_SECONDS)
            started = subprocess.run(
                ["/usr/bin/open", "-g", "-n",
                 "--env", f"NEO_COMPUTER_PYTHON={os.path.realpath(sys.executable)}",
                 "--env", f"NEO_COMPUTER_HOST={program}",
                 "--env", f"NEO_COMPUTER_SOCKET={where}", str(app)],
                capture_output=True, text=True, timeout=START_SECONDS, check=False,
            )
            try:
                if started.returncode:
                    raise ComputerError(f"Neo's helper did not start: {started.stderr.strip()}")
                link, _ = listener.accept()
            except TimeoutError:
                raise ComputerError("Neo's helper did not start.") from None
            finally:
                shutil.rmtree(self._folder, ignore_errors=True)
        link.settimeout(None)
        self._reader = link.makefile("r", encoding="utf-8", newline="\n")
        self._writer = link.makefile("w", encoding="utf-8", newline="\n")
        link.close()  # the two files keep it open

    def _listen(self, ready: queue.Queue) -> None:
        try:
            for raw in self._reader:
                message = json.loads(raw)
                if message.get("event") == "ready":
                    ready.put(message)
                elif message.get("event") == "stop":
                    self._stopped()
                else:
                    self._answers.put(message)
        except (OSError, ValueError):
            pass
        self.alive = False
        self._answers.put(None)

    def call(self, do: str, *, seconds: float = 15, **details: Any) -> Any:
        with self._turn:
            if not self.alive:
                raise ComputerError(STOPPED, "stopped")
            self._number += 1
            try:
                self._writer.write(json.dumps(
                    {"n": self._number, "do": do, "with": details}, ensure_ascii=False
                ) + "\n")
                self._writer.flush()
                answer = self._answers.get(timeout=seconds)
            except queue.Empty:
                self.end()
                raise ComputerError(
                    "The app did not answer, so Neo let go of it.", "busy"
                ) from None
            except (OSError, ValueError):
                answer = None
            if answer is None:
                self.alive = False
                raise ComputerError(STOPPED, "stopped")
        if "error" in answer:
            raise ComputerError(answer["error"], answer.get("kind", "failed"))
        return answer.get("ok")

    def end(self) -> None:
        """At once, in the middle of whatever it is doing."""

        self.alive = False
        if self._process is not None:
            self._process.kill()
            self._process.wait(5)
        elif self.pid:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
