"""A stand-in for llama.cpp's ``llama-server`` for the model-free native check.

Standard library only, run with ``python -I``. It has the real program's command line,
key rule and health behaviour, so Neo's installer, supervisor and client can be checked
without an engine download or a model. The "model" file (``-m``) is JSON:

    {"load_seconds": 0.2,                  # /health answers 503 for this long, then 200
     "reply": "Hello from the fake engine.",
     "probe_read": [], "probe_write": [],  # GET /probe tries to read and write these,
     "probe_connect": null,                # connect to this loopback port,
     "probe_unix": null}                   # and to this Unix socket, from inside the engine

``/apply-template``, ``/tokenize``, ``/completion`` and, with ``--slot-save-path``,
``/slots/0?action=save|restore`` work on words: what was read last can be saved to a file and
taken back, and ``cache_n`` counts the words of a prompt that were already read.

``--version`` and ``--list-devices`` answer like the pinned build. Every path except
``/health`` needs ``Authorization: Bearer <key>``, the key read from ``--api-key-file``.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import socketserver
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "version: 1.1.1-dev (build 12977, commit 1579b0254)\nbuilt with fake for test"
DEVICES = "Available devices:\n"


def _arg(argv: list[str], name: str, default: str | None = None) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else default


def _attempt(work) -> str:
    try:
        work()
        return "ok"
    except OSError as exc:
        return f"denied:{exc.errno}"


def _probe(spec: dict) -> dict:
    def read(path: str) -> None:
        with open(path, "rb") as handle:
            handle.read(16)

    def write(path: str) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")

    def connect() -> None:
        with socket.create_connection(("127.0.0.1", int(spec["probe_connect"])), timeout=2):
            pass

    def unix() -> None:
        client = socket.socket(socket.AF_UNIX)
        try:
            client.settimeout(2)
            client.connect(spec["probe_unix"])
        finally:
            client.close()

    result: dict = {
        "read": {path: _attempt(lambda p=path: read(p)) for path in spec.get("probe_read") or []},
        "write": {path: _attempt(lambda p=path: write(p)) for path in spec.get("probe_write") or []},
    }
    if spec.get("probe_connect"):
        result["connect"] = _attempt(connect)
    if spec.get("probe_unix"):
        result["unix"] = _attempt(unix)
    return result


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(VERSION, file=sys.stderr)
        return 0
    if "--list-devices" in argv:
        print(DEVICES)
        return 0
    with open(_arg(argv, "-m"), encoding="utf-8") as handle:
        spec = json.load(handle)
    key = ""
    key_file = _arg(argv, "--api-key-file")
    if key_file:
        with open(key_file, encoding="ascii") as handle:
            key = handle.read().strip()
    started = time.monotonic()
    load = float(spec.get("load_seconds") or 0)
    read: dict = {"tokens": []}

    def tokens(messages: list) -> list[int]:
        text = " ".join(f"<{m.get('role')}> {m.get('content')}" for m in messages)
        return [zlib.crc32(word.encode()) for word in text.split()]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self) -> bool:
            if key and self.headers.get("Authorization") == f"Bearer {key}":
                return True
            self._send(401, {"error": {"code": 401, "message": "Invalid API Key"}})
            return False

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                if time.monotonic() - started >= load:
                    self._send(200, {"status": "ok"})
                else:
                    self._send(503, {"error": {"code": 503, "message": "Loading model"}})
            elif not self._authorised():
                return
            elif self.path == "/probe":
                self._send(200, _probe(spec))
            else:
                self._send(404, {"error": {"code": 404, "message": "not found"}})

        def _slot(self, action: str, name: str) -> None:
            try:
                path = os.path.join(_arg(argv, "--slot-save-path") or "", name)
                if action == "save":
                    with open(path, "w", encoding="utf-8") as handle:
                        json.dump(read, handle)
                    self._send(200, {"n_saved": len(read["tokens"])})
                else:
                    with open(path, encoding="utf-8") as handle:
                        read.update(json.load(handle))
                    self._send(200, {"n_restored": len(read["tokens"])})
            except (OSError, ValueError) as exc:
                self._send(400, {"error": {"code": 400, "message": str(exc)}})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorised():
                return
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if self.path == "/apply-template":
                self._send(200, {"prompt": " ".join(
                    f"<{m.get('role')}> {m.get('content')}" for m in body["messages"])})
                return
            if self.path == "/tokenize":
                self._send(200, {"tokens": [
                    zlib.crc32(word.encode()) for word in body["content"].split()]})
                return
            if self.path == "/completion":
                read["tokens"] = body["prompt"]
                self._send(200, {"content": "", "timings": {
                    "cache_n": 0, "prompt_n": len(body["prompt"]), "prompt_ms": 4.0}})
                return
            if self.path.startswith("/slots/0?action="):
                self._slot(self.path.partition("=")[2], body["filename"])
                return
            if self.path != "/v1/chat/completions":
                self._send(404, {"error": {"code": 404, "message": "not found"}})
                return
            asked, cached = tokens(body["messages"]), 0
            while cached < min(len(asked), len(read["tokens"])) and (
                    asked[cached] == read["tokens"][cached]):
                cached += 1
            read["tokens"] = asked
            reply = spec.get("reply") or "Hello from the fake engine."
            pieces = [word + " " for word in reply.split(" ")[:-1]] + [reply.split(" ")[-1]]
            usage = {"prompt_tokens": 8, "completion_tokens": len(pieces),
                     "total_tokens": 8 + len(pieces)}
            timings = {"cache_n": cached, "prompt_n": 8, "prompt_ms": 4.0,
                       "predicted_n": len(pieces), "predicted_ms": len(pieces) * 10.0}
            if not body.get("stream"):
                self._send(200, {"choices": [{"index": 0, "finish_reason": "stop",
                                              "message": {"role": "assistant", "content": reply}}],
                                 "usage": usage, "timings": timings})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def event(payload) -> None:
                data = payload if isinstance(payload, str) else json.dumps(payload)
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()

            for piece in pieces:
                event({"choices": [{"index": 0, "delta": {"content": piece},
                                    "finish_reason": None}]})
            event({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                   "timings": timings})
            if (body.get("stream_options") or {}).get("include_usage"):
                event({"choices": [], "usage": usage, "timings": timings})
            event("[DONE]")

    class Server(ThreadingHTTPServer):
        def server_bind(self) -> None:
            # HTTPServer also asks DNS for the address's name, which nothing here uses and
            # which can take longer than an engine may take to start (GitHub's Macs).
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = Server((_arg(argv, "--host", "127.0.0.1"), int(_arg(argv, "--port", "8080"))),
                    Handler)
    print(f"srv  server_on_li: listening on port {server.server_port}", file=sys.stderr,
          flush=True)

    def stop(_signum, _frame) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    server.serve_forever(poll_interval=0.05)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
