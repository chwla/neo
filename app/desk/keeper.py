"""Starts the server, listens to it, starts it again if it falls over, and ends it.

What it hears is put in a queue, and ``wake`` tells the program with the icon to look there:
windows and menus may only be touched from its main thread.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.desk.found import folder

#: A server that ran this long and then fell over is started again. One that falls over at once
#: would only do so again.
WORTH_ANOTHER_TRY = 60.0
QUIT_SECONDS = 12.0
_LOG_BYTES = 2_000_000
#: What went wrong, for a person. Looked for in what the server wrote last.
_KNOWN = (
    ("Another Neo server is already using", "Neo is already running from another window. Close "
     "that one first."),
    ("No space left on device", "There is no space left on this computer's disk."),
    ("not enough space on the disk", "There is no space left on this computer's disk."),
)


class Keeper:
    def __init__(self, port: int) -> None:
        self.port = port
        #: starting, running, stopped or quitting.
        self.state = "starting"
        self.heard: queue.Queue[dict] = queue.Queue()
        self.wake: Callable[[], None] = lambda: None
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._began, self._from = 0.0, 0
        self.log = folder() / "logs" / "neo.log"

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.state, self._began = "starting", time.monotonic()
        self.log.parent.mkdir(parents=True, exist_ok=True)
        if self.log.exists() and self.log.stat().st_size > _LOG_BYTES:
            self.log.replace(self.log.with_suffix(".old.log"))
        # The folder a shortcut leads through moves on with an update, and this one runs on.
        here = Path(sys.executable)
        # Python without a window has no name for itself that could run a program on Windows.
        python = str(here.parent.resolve() / here.name.replace("pythonw.exe", "python.exe"))
        with open(self.log, "ab") as log:
            self._from = log.tell()
            self._process = subprocess.Popen(
                [python, "-m", "app.desk.server", str(self.port)],
                cwd=Path(__file__).resolve().parents[2], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=log, env={**os.environ, "PYTHONUTF8": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        threading.Thread(
            target=self._listen, args=(self._process,), name="neo-desk-keeper", daemon=True
        ).start()

    def _listen(self, process: subprocess.Popen) -> None:
        for raw in process.stdout:
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if message.get("ready"):
                self.state = "running"
            self._hear(message)
        process.wait()
        if self.state == "quitting":
            self._hear({"ended": True})
        elif self.state == "running" and time.monotonic() - self._began > WORTH_ANOTHER_TRY:
            self._hear({"restarted": True})
            self.start()
        else:
            self.state = "stopped"
            self._hear({"stopped": self.why()})

    def _hear(self, message: dict) -> None:
        self.heard.put(message)
        self.wake()

    def tell(self, **message) -> None:
        with self._lock:
            try:
                self._process.stdin.write(json.dumps(message).encode() + b"\n")
                self._process.stdin.flush()
            except (AttributeError, OSError, ValueError):
                pass  # it is gone, and the listener says so

    def why(self) -> str:
        """Why the server does not run, in words for the person."""

        try:
            with open(self.log, "rb") as log:
                log.seek(max(self._from, self.log.stat().st_size - 20_000))
                said = log.read().decode("utf-8", "replace")
        except OSError:
            said = ""
        return next((words for sign, words in _KNOWN if sign in said), (
            f"Neo stopped unexpectedly. What it wrote last is in {self.log}."
        ))

    def quit(self) -> None:
        """Let the server put its work away and end it. Back when it is gone."""

        self.state = "quitting"
        process = self._process
        if process is None:
            return
        with self._lock:
            try:
                process.stdin.close()
            except OSError:
                pass
        try:
            process.wait(QUIT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)
