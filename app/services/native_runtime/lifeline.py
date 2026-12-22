"""Stop the engine when Neo goes away, however Neo goes away (POSIX).

Run as ``python -I lifeline.py --pid-file PATH [--confine RULES --status-file PATH] --
<engine argv...>`` with standard input a pipe whose only write end Neo holds. This
process starts the engine as its child and then waits. When the pipe reaches
end-of-file (Neo exited: normally, by a crash, or killed outright) it stops the child:
SIGTERM, then SIGKILL after five seconds. When the child exits on its own, this exits
with the child's status. A SIGTERM or SIGINT sent here is passed on to the child the
same way.

With ``--confine`` (Linux), the Landlock rules in that file are applied to the engine
alone, between fork and exec, so this process stays free to watch and stop it. What was
applied (or why nothing could be) is written to ``--status-file`` before the pid file,
so Neo reports the protection the engine really has, never the one it hoped for.

Standard library only, and nothing from Neo is imported (``landlock.py`` beside this
file is loaded by path, and is standard library only too): it must start in a few
milliseconds and keep working whatever state the rest of Neo is in. Windows does not
need it: the engine runs in a job object that the system closes with Neo.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading

_OPTIONS = ("--pid-file", "--confine", "--status-file")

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


def _parse(argv: list[str]) -> tuple[dict[str, str], list[str]] | None:
    if "--" not in argv:
        return None
    split = argv.index("--")
    head, command = argv[:split], argv[split + 1 :]
    if not command or len(head) % 2 or head[:1] != ["--pid-file"]:
        return None
    options = dict(zip(head[::2], head[1::2], strict=True))
    if len(options) != len(head) // 2 or set(options) - set(_OPTIONS):
        return None
    if ("--confine" in options) != ("--status-file" in options):
        return None
    return options, command


def _write_atomically(path: str, text: str) -> None:
    temporary = f"{path}.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(temporary, path)


def _landlock():
    spec = importlib.util.spec_from_file_location(
        "neo_engine_landlock", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "landlock.py"),
    )
    if spec is None or spec.loader is None:
        raise OSError("landlock.py is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _start(command: list[str], rules_file: str | None) -> tuple[subprocess.Popen, dict | None]:
    """Start the engine, confined when asked: (process, what was applied)."""

    def popen(preexec=None) -> subprocess.Popen:
        return subprocess.Popen(  # noqa: S603 - Neo's fixed argv
            command, stdin=subprocess.DEVNULL, close_fds=True, preexec_fn=preexec
        )

    if rules_file is None:
        return popen(), None
    try:
        landlock = _landlock()
        with open(rules_file, encoding="utf-8") as handle:
            rules = json.load(handle)
        ruleset, report = landlock.prepare(rules)
    except Exception as exc:  # noqa: BLE001 - reported, and the engine runs unconfined
        reason = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
        return popen(), {"sandbox": None, "reason": f"Landlock could not be set up: {reason}"}
    # Only the child is confined: the restriction is applied after fork, before exec.
    # This process has started no thread yet, so running Python there is safe. A refusal
    # shows up as an error from the child (SubprocessError), or as the engine failing to
    # start under rules this system enforces differently (OSError): either way, try with
    # less, and report what the engine really got.
    abi = report["abi"]
    attempts = (
        (lambda: landlock.restrict(ruleset), report),
        (lambda: landlock.restrict(ruleset, sockets=False),
         {"sandbox": "landlock", "abi": abi, "sockets": False,
          **landlock.describe(abi, sockets=False)}),
    )
    try:
        for preexec, applied in attempts:
            try:
                return popen(preexec), applied
            except (subprocess.SubprocessError, OSError):
                continue
    finally:
        os.close(ruleset)
    return popen(), {"sandbox": None,
                     "reason": "the engine could not start under Landlock on this system"}


def main(argv: list[str]) -> int:
    parsed = _parse(argv)
    if parsed is None:
        print("usage: lifeline.py --pid-file PATH [--confine RULES --status-file PATH] "
              "-- ARGV...", file=sys.stderr)
        return 2
    options, command = parsed
    # Listen before the engine exists. Left to the default, a stop that arrived while it was
    # starting would end this process alone and leave the engine running, known to nobody;
    # remembered here, it is carried out the moment the engine has started.
    asked = threading.Event()
    started: list[subprocess.Popen] = []

    def forward(signum, _frame) -> None:
        asked.set()
        if started:
            threading.Thread(target=_stop, args=(started[0],), daemon=True).start()

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    if asked.is_set():
        return 128 + signal.SIGTERM
    child, report = _start(command, options.get("--confine"))
    started.append(child)
    if "--status-file" in options:
        _write_atomically(options["--status-file"], json.dumps(report))
    with open(options["--pid-file"], "w", encoding="ascii") as handle:
        handle.write(str(child.pid))
    if asked.is_set():
        threading.Thread(target=_stop, args=(child,), daemon=True).start()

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
