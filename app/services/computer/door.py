"""A small door for a coding app that runs behind a barrier and may start no program of its own.

Claude Code and Codex start ``bridge.py`` to reach the tools. Antigravity may start nothing and
reach nothing on this computer, so for one run Neo listens on a port that serves these tools
and nothing else of Neo, and opens the barrier for that port alone. The secret is good for the
run only. ``lend.py`` checks every call the same way.
"""

from __future__ import annotations

import hmac
import json
import select
import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from app.services.computer import bridge

#: Far more than any step says.
MOST_BYTES = 4_000_000


@contextmanager
def opened(
    secret: str, ask: Callable[[dict[str, Any], Callable[[], bool]], dict[str, Any]]
) -> Iterator[int]:
    """Serves the tools of one run, at the port this gives. ``ask`` carries a call to Neo, and
    can find out whether the program still waits for the answer."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version, sys_version = "Neo", ""

        def do_POST(self) -> None:  # noqa: N802 - the name http.server looks for
            given = self.headers.get("Authorization", "")
            length = self.headers.get("Content-Length", "")
            if (
                not hmac.compare_digest(given.encode(), f"Bearer {secret}".encode())
                or self.headers.get("Origin")  # no page of a browser
                or not length.isdigit()
                or int(length) > MOST_BYTES
            ):
                self._say(403)
                return
            try:
                message = json.loads(self.rfile.read(int(length)))
            except ValueError:
                self._say(400)
                return
            answer = None
            if isinstance(message, dict):
                answer = bridge.reply(message, lambda what: ask(what, self._gone))
            self._say(202 if answer is None else 200, answer)

        def _gone(self) -> bool:
            """Whether the program hung up. It says nothing more while it waits."""

            try:
                return bool(select.select([self.connection], [], [], 0)[0]) and not (
                    self.connection.recv(1, socket.MSG_PEEK)
                )
            except OSError:
                return True

        def do_GET(self) -> None:  # noqa: N802
            self._say(405)  # Neo sends nothing of its own accord

        do_DELETE = do_GET  # noqa: N815

        def _say(self, code: int, answer: dict[str, Any] | None = None) -> None:
            body = json.dumps(answer, ensure_ascii=False).encode() if answer else b""
            self.send_response(code)
            if answer:
                self.send_header("Content-Type", "application/json")
            if code >= 400:
                self.send_header("Connection", "close")  # what it sent was not read
                self.close_connection = True
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            """What is asked stands in the task's own record."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.block_on_close = False  # a call may still wait for the person
    threading.Thread(target=server.serve_forever, name="neo-door", daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
