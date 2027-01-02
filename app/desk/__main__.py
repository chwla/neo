"""What the "Neo" entry in the applications starts, and what "neo ask" does.

    python -m app.desk          start Neo, or open the one that is running
    python -m app.desk ask      open the small window of the one that is running

``--data FOLDER`` says where Neo keeps its data, for a start that cannot set NEO_DATA_DIR, and
``--no-browser`` opens nothing.
"""

from __future__ import annotations

import http.client
import os
import signal
import sys
import webbrowser

from app.cli.launch import HOST, choose_port, only_asked
from app.desk.found import running
from app.desk.keeper import Keeper


def ask_for_the_window(port: int, key: str) -> bool:
    connection = http.client.HTTPConnection(HOST, port, timeout=10)
    try:
        connection.request("POST", "/api/desk/ask", headers={"X-Neo-Desk": key})
        return connection.getresponse().status == 202
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def _face():
    """The program with the icon, for this system."""

    if sys.platform == "darwin":
        from app.desk import mac

        return mac
    if sys.platform == "win32":
        from app.desk import windows

        return windows
    from app.desk import linux

    return linux


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if only_asked(arguments):
        return 0
    ask, show = "ask" in arguments, "--no-browser" not in arguments
    if "--data" in arguments:
        os.environ.setdefault("NEO_DATA_DIR", arguments[arguments.index("--data") + 1])
    if known := running():
        if show and not (ask and ask_for_the_window(*known)):
            webbrowser.open(f"http://{HOST}:{known[0]}")
        return 0
    try:
        port, taken = choose_port(int(os.environ.get("NEO_PORT") or 8000))
    except (RuntimeError, ValueError) as error:
        _face().say(str(error))
        return 1
    if taken:  # a Neo that was started in a terminal, or that keeps its data elsewhere
        if show:
            webbrowser.open(f"http://{HOST}:{port}")
        return 0
    keeper = Keeper(port)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    return _face().run(keeper, show=show)


if __name__ == "__main__":
    raise SystemExit(main())
