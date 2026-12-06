"""Stop the engine when Neo goes away, however Neo goes away (POSIX).

Run as ``python -I lifeline.py --pid-file PATH -- <engine argv...>`` with standard
input a pipe whose only write end Neo holds. This process starts the engine as its
child and then waits. When the pipe reaches end-of-file (Neo exited: normally, by a
crash, or killed outright) it stops the child: SIGTERM, then SIGKILL after five
seconds. When the child exits on its own, this exits with the child's status. A
SIGTERM or SIGINT sent here is passed on to the child the same way.

Standard library only, and nothing from Neo is imported: it must start in a few
milliseconds and keep working whatever state the rest of Neo is in. Windows does not
need it: the engine runs in a job object that the system closes with Neo.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading

GRACE_SECONDS = 5.0
_STOPPING = threading.Lock()


def _stop(child: subprocess.Popen) -> None:
    """Ask the child to stop once, then insist. Only the first caller signals: the
    engine treats a second interrupt as "exit now" and skips its own clean-up."""

    if not _STOPPING.acquire(blocking=False):
        return
    if child.poll() is not None:
        return
    try:
        child.terminate()
        child.wait(GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    except ProcessLookupError:
        pass


def main(argv: list[str]) -> int:
    if "--" not in argv or argv[:1] != ["--pid-file"] or len(argv) < 4:
        print("usage: lifeline.py --pid-file PATH -- ARGV...", file=sys.stderr)
        return 2
    pid_file = argv[1]
    command = argv[argv.index("--") + 1 :]
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, close_fds=True)  # noqa: S603
    with open(pid_file, "w", encoding="ascii") as handle:
        handle.write(str(child.pid))

    def forward(signum, _frame) -> None:
        threading.Thread(target=_stop, args=(child,), daemon=True).start()

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)

    def watch_parent() -> None:
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        _stop(child)

    threading.Thread(target=watch_parent, daemon=True).start()
    code = child.wait()
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
