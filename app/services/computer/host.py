"""The small program that does the looking and clicking, apart from Neo's own process.

It is separate so that Stop can end it in the middle of anything, so that a fault in a system
library cannot take Neo down, and so that on a Mac the permission to use other apps belongs
to it alone. It takes one JSON line per request and answers with one. It decides nothing:
what may be done is decided by Neo (``policy.py``) before a request is sent.

It must run with a bare Python, so it imports nothing of Neo's.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

#: What needs no screen. Everything else waits until the person has unlocked the computer:
#: nobody could see it, or press Stop.
WITHOUT_SCREEN = {"apps", "find", "idle", "status", "ask"}
LOCKED = (
    "This computer is locked, and Neo uses no app while nobody can see it. Stop here and tell "
    "the user to unlock it and ask again."
)

#: With nothing to do for this long it ends. Neo starts it again when it is needed.
IDLE_SECONDS = 180


def _driver():
    sys.path.insert(0, str(Path(__file__).resolve().parent / "drivers"))
    name = {"darwin": "mac", "win32": "windows"}.get(sys.platform, "linux")
    return __import__(name)


class Line:
    """To Neo and back: a private socket on a Mac, the ordinary pipes elsewhere."""

    def __init__(self) -> None:
        where = os.environ.get("NEO_COMPUTER_SOCKET")
        self._lock = threading.Lock()
        if where:
            link = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            link.connect(where)
            self.reader = link.makefile("r", encoding="utf-8", newline="\n")
            self._writer = link.makefile("w", encoding="utf-8", newline="\n")
        else:
            self.reader = open(sys.stdin.fileno(), encoding="utf-8", newline="\n", closefd=False)
            self._writer = open(
                sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False
            )

    def send(self, message: dict) -> None:
        with self._lock:
            self._writer.write(json.dumps(message, ensure_ascii=False) + "\n")
            self._writer.flush()


def _mark(driver, sign, number: int = 0, note: str = "", fresh: bool = False) -> dict:
    """Ring a control, and tell what became of it. Without a number the ring goes."""

    if not number:
        if sign is not None:
            sign.mark(None, "")
        return {}
    try:
        found = driver.frame(number)
    except driver.Failed as exc:
        if fresh:
            raise
        return {"there": False, "pressed": sign.mark(None, "") if sign else None, "why": str(exc)}
    pressed = sign.mark(found["frame"], note, fresh) if sign is not None else None
    return {"there": True, "pressed": pressed, "value": found["value"]}


def _serve(line: Line, driver, sign, busy: dict) -> None:
    try:
        for raw in line.reader:
            request = json.loads(raw)
            busy["since"] = time.monotonic()
            answer = {"n": request["n"]}
            try:
                busy["turn"].acquire()
                if request["do"] == "sign":
                    if sign is not None:
                        sign.say(request["with"].get("text", ""))
                    busy["sign"] = request["with"].get("text", "")
                    answer["ok"] = True
                elif request["do"] not in WITHOUT_SCREEN and driver.locked():
                    answer |= {"error": LOCKED, "kind": "locked"}
                elif request["do"] == "mark":
                    answer["ok"] = _mark(driver, sign, **request["with"])
                else:
                    answer["ok"] = driver.OPERATIONS[request["do"]](**request["with"])
            except driver.Failed as exc:
                answer |= {"error": str(exc), "kind": exc.kind}
            except Exception as exc:
                answer |= {"error": f"{type(exc).__name__}: {exc}", "kind": "failed"}
            finally:
                busy["turn"].release()
            line.send(answer)
    except (OSError, ValueError):
        pass
    finally:
        # Neo has gone, or closed the line. Nothing may go on without it.
        _leave(driver)
        os._exit(0)


def _watch_lock(line: Line, driver, busy: dict) -> None:
    """Locking the screen stops Neo, in the middle of a step too. Not while it waits for the
    person's answer: the sign is gone then."""

    while True:
        time.sleep(1)
        if not busy["sign"]:
            continue
        free = busy["turn"].acquire(blocking=False)
        try:
            if (free or driver.LOOKS_BESIDE) and driver.locked():
                busy["sign"] = ""
                line.send({"event": "stop"})
        except driver.Failed:
            pass  # it cannot tell, and says so at the next step
        except OSError:
            return
        finally:
            if free:
                busy["turn"].release()


def _rest(driver, busy: dict) -> None:
    while time.monotonic() - busy["since"] < IDLE_SECONDS:
        time.sleep(5)
    _leave(driver)
    os._exit(0)


def _leave(driver) -> None:
    """Put back what the driver switched on in other apps."""

    with suppress(Exception):  # on the way out, there is nobody to tell
        getattr(driver, "leave", lambda: None)()


def main() -> None:
    line, driver = Line(), _driver()
    busy = {"since": time.monotonic(), "sign": "", "turn": threading.Lock()}
    sign = driver.sign(lambda: line.send({"event": "stop"})) if hasattr(driver, "sign") else None
    line.send({"event": "ready", "pid": os.getpid(), "sign": sign is not None})
    threading.Thread(target=_rest, args=(driver, busy), daemon=True).start()
    threading.Thread(target=_watch_lock, args=(line, driver, busy), daemon=True).start()
    if sign is None:
        _serve(line, driver, None, busy)
        return
    threading.Thread(target=_serve, args=(line, driver, sign, busy), daemon=True).start()
    sign.run()


if __name__ == "__main__":
    main()
