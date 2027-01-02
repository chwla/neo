"""Start an installed Neo and open it in the browser: what the "Neo" entry runs.

One process serves the interface and the API, so closing its window stops Neo. A second start
finds the Neo that is already running and only opens the browser.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import sys
import threading
import time
import webbrowser

from app import __version__

HOST = "127.0.0.1"
USAGE = """neo                starts Neo in this window and opens it in the browser
neo app            starts Neo with its icon, without a window to keep open
neo ask            opens the small window of the Neo that is running
neo --no-browser   starts Neo without opening the browser
neo --version      says which Neo this is

Set NEO_PORT to use another port than 8000."""
#: How many ports to try when another program holds the usual one.
PORTS_TO_TRY = 20


def only_asked(arguments: list[str]) -> bool:
    """Say how Neo is started, or which one this is, if that is all somebody wanted to know."""
    if "--help" in arguments or "-h" in arguments:
        print(USAGE)
    elif "--version" in arguments:
        print(f"Neo {__version__}")
    else:
        return False
    return True


def is_neo(port: int) -> bool:
    """Whether a Neo with its interface answers on this port."""
    connection = http.client.HTTPConnection(HOST, port, timeout=2)
    try:
        connection.request("GET", "/api/health/live")
        reply = connection.getresponse()
        if reply.status != 200 or json.loads(reply.read(4096)) != {"status": "alive"}:
            return False
        # Another program may say the same, and a developer's Neo may serve no interface.
        connection.request("GET", "/")
        reply = connection.getresponse()
        return reply.status == 200 and b"<title>Neo" in reply.read(8192)
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name != "nt":
            # As the server itself binds: a port in TIME_WAIT is free.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def choose_port(first: int) -> tuple[int, bool]:
    """The port to use, and whether a Neo is already running on it."""
    if is_neo(first):
        return first, True
    for port in range(first, first + PORTS_TO_TRY):
        if is_free(port):
            return port, False
    raise RuntimeError(f"No free port between {first} and {first + PORTS_TO_TRY - 1}.")


def _open_when_ready(port: int, show: bool) -> None:
    for _ in range(600):
        if is_neo(port):
            print(f"\nNeo is running at http://{HOST}:{port}\n"
                  "Keep this window open. Close it, or press Ctrl+C, to stop Neo.\n", flush=True)
            if show:
                webbrowser.open(f"http://{HOST}:{port}")
            return
        time.sleep(0.25)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if only_asked(arguments):
        return 0
    if strange := [word for word in arguments if word != "--no-browser"]:
        print(f'Neo does not know "{strange[0]}".\n\n{USAGE}', file=sys.stderr)
        return 2
    show = "--no-browser" not in arguments
    try:
        port, running = choose_port(int(os.environ.get("NEO_PORT") or 8000))
    except (RuntimeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    if running:
        print(f"Neo is already running at http://{HOST}:{port}")
        if show:
            webbrowser.open(f"http://{HOST}:{port}")
        return 0
    print("Starting Neo...", flush=True)
    threading.Thread(target=_open_when_ready, args=(port, show), daemon=True).start()

    # The port may be another than the one asked for, and Neo needs to know its own.
    os.environ["NEO_PORT"] = str(port)

    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
