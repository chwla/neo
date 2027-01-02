"""The server, as the child of the program with the icon.

They talk in lines of JSON over the pipes the child was born with, which nothing else on the
computer can reach. When the other end closes, whether Neo was quit or its icon crashed, the
server ends too: a Neo that nobody can see would hold its data and its port.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import threading
import time

HOST = "127.0.0.1"
#: Work that is still going gets this long to put itself away.
CLOSING_SECONDS = 8


def _own_line():
    """The pipes, taken away from their usual numbers: a program that Neo starts would inherit
    those and could read along or answer."""

    said = os.fdopen(os.dup(0), "r", encoding="utf-8", newline="\n")
    says = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)  # what the server prints goes where its errors go, into the log
    return said, says


def main(argv: list[str]) -> int:
    port = int(argv[0])
    said, says = _own_line()
    os.environ["NEO_PORT"] = str(port)

    from app.desk.programs import find_programs

    finding = threading.Thread(target=find_programs, name="neo-desk-programs", daemon=True)
    finding.start()

    import uvicorn

    from app.desk.found import forget, note
    from app.services.desk import DESK

    lock = threading.Lock()

    def tell(message: dict) -> None:
        with lock:
            says.write(json.dumps(message) + "\n")
            says.flush()

    DESK.attach(tell)
    server = uvicorn.Server(uvicorn.Config(
        "app.main:app", host=HOST, port=port, log_level="warning",
        timeout_graceful_shutdown=CLOSING_SECONDS // 2,
    ))

    def listen() -> None:
        for line in said:
            try:
                DESK.heard(json.loads(line))
            except Exception as exc:  # noqa: BLE001 - one bad line must not end the listening
                print(f"desk: {type(exc).__name__}: {exc}", file=sys.stderr)
        # What is still open is cut off on purpose, so its errors would only mislead.
        logging.getLogger("uvicorn.error").setLevel(logging.CRITICAL)
        server.should_exit = True
        time.sleep(CLOSING_SECONDS)
        os._exit(0)

    def ready() -> None:
        while not server.started:
            time.sleep(0.05)
        DESK.key = secrets.token_urlsafe(32)
        note(port, DESK.key)
        tell({"ready": True})

    threading.Thread(target=listen, name="neo-desk-listen", daemon=True).start()
    import app.main  # noqa: F401 - takes the longest, and the search for programs goes on beside it

    finding.join()
    threading.Thread(target=ready, name="neo-desk-ready", daemon=True).start()
    try:
        server.run()
    finally:
        forget()
    return 0 if server.started else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
