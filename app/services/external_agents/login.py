"""Helping a person sign in to a coding CLI they have installed.

The sign-in belongs to the CLI and its vendor. Neo opens the CLI's own sign-in in a
window of its own and then asks ``detect``, every few seconds, whether the CLI says it
is signed in. No address, code or token passes through Neo: the person sees the
vendor's program and the vendor's page, exactly as if they had started it themselves.

Where no window can be opened (a server, a container, an unknown desktop) the answer
is the command to type, which is always shown as well.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.services.external_agents import detect
from app.services.external_agents import env as env_module
from app.services.external_agents.types import ExternalAgentError
from app.services.isolation.roots import roots

_LOG = logging.getLogger(__name__)

#: The sign-in each CLI offers, as argv after the binary. Antigravity documents no
#: command for it: signing in happens when it is first started.
LOGIN_ARGV: dict[str, list[str]] = {
    "claude_code": ["auth", "login"],
    "codex": ["login"],
    "cursor": ["login"],
    "antigravity": [],
}

#: The same thing as a person would type it.
LOGIN_COMMAND: dict[str, str] = {
    "claude_code": "claude auth login",
    "codex": "codex login",
    "cursor": "cursor-agent login",
    "antigravity": "agy",
}

#: How long Neo keeps asking. The window stays the person's: it is never closed by Neo.
LOGIN_TIMEOUT_SECONDS = 600
CHECK_SECONDS = 3.0

#: Linux has no one way to open a terminal. Each with what comes before the command.
_TERMINALS = (
    ("x-terminal-emulator", ["-e"]),
    ("gnome-terminal", ["--"]),
    ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]),
    ("kitty", []),
    ("alacritty", ["-e"]),
    ("xterm", ["-e"]),
)


#: The variable that names the program to a Windows script.
_PROGRAM = "NEO_SIGN_IN_PROGRAM"


class NoWindow(RuntimeError):
    """There is nowhere to show the CLI's own sign-in."""


@dataclass
class _Attempt:
    executor: str
    stop: threading.Event = field(default_factory=threading.Event)
    finished: bool = False
    error: str | None = None
    outcome: dict[str, Any] | None = None
    thread: threading.Thread | None = None


_ATTEMPTS: dict[str, _Attempt] = {}
_REGISTRY_LOCK = threading.Lock()


def _own_home(executor: str) -> dict[str, str]:
    """Where this CLI keeps its sign-in, if the person told Neo of another place. It has to be
    the one that Neo looks in afterwards."""

    spec = detect.SPECS[executor]
    where = str(getattr(get_settings(), spec.home_setting, "") or "") if spec.home_setting else ""
    if not spec.home_env or not where.strip():
        return {}
    return {spec.home_env: env_module.build_env(home_env=spec.home_env, home_dir=where)[
        spec.home_env]}


def _script(executor: str, name: str, argv: list[str]) -> Path:
    """What the window runs: the CLI's sign-in, then a line saying what to do next."""

    folder = roots().data_root / "sign-in"
    folder.mkdir(parents=True, exist_ok=True)
    done = "When it says you are signed in, close this window and go back to Neo."
    if sys.platform == "win32":
        path = folder / f"{executor}.cmd"
        # Without the program's own path, which may hold letters and signs that this file
        # cannot: it comes with the environment.
        line = " ".join([f'"%{_PROGRAM}%"', *argv[1:]])
        steps = ["@echo off", f"echo {name}: sign in", f"call {line}", "echo.", f"echo {done}"]
        steps.append("pause")
        text = "".join(f"{step}\r\n" for step in steps)
    else:
        path = folder / f"{executor}.command"
        homes = "".join(f"export {key}={shlex.quote(value)}\n"
                        for key, value in _own_home(executor).items())
        text = (
            f"#!/bin/sh\nclear\necho {shlex.quote(name + ': sign in')}\n"
            f"{homes}{shlex.join(argv)}\necho\necho {shlex.quote(done)}\n"
        )
        if sys.platform != "darwin":
            text += "read _\n"
    path.write_text(text, "utf-8", newline="")
    path.chmod(0o700)
    return path


def _open_window(script: Path, more: dict[str, str]) -> None:
    env = env_module.build_env(interactive=True) | more
    try:
        if sys.platform == "darwin":
            opened = subprocess.run(
                ["/usr/bin/open", "-a", "Terminal", str(script)],
                capture_output=True, text=True, timeout=20, check=False,
            )
            if opened.returncode:
                raise NoWindow(opened.stderr.strip()[:200])
            return
        if sys.platform == "win32":
            subprocess.Popen(
                ["cmd", "/c", str(script)], env=env,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
            return
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            for terminal, before in _TERMINALS:
                found = shutil.which(terminal)
                if found:
                    subprocess.Popen(
                        [found, *before, str(script)], env=env, start_new_session=True,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
    except (OSError, subprocess.SubprocessError) as exc:
        raise NoWindow(str(exc)) from exc
    raise NoWindow("no terminal program was found")


def _watch(attempt: _Attempt) -> None:
    deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
    while not attempt.stop.wait(CHECK_SECONDS):
        try:
            row = detect.inspect(attempt.executor, refresh=True)
        except Exception:  # pragma: no cover - a failed look is not a failed sign-in
            _LOG.warning("external_login_check_failed", exc_info=True)
            row = {}
        if row.get("available"):
            attempt.outcome = dict(row)
            break
        if time.monotonic() >= deadline:
            attempt.error = "Neo stopped waiting for the sign-in. Try again when you are ready."
            break
    attempt.finished = True


def start(executor: str) -> dict[str, Any]:
    """Open the CLI's own sign-in, or return to the one being waited for."""

    from app.services import chat_prefs

    if executor not in detect.SPECS:
        raise ExternalAgentError(f"Unknown engine '{executor}'.")
    if not chat_prefs.external_agents_enabled():
        raise ExternalAgentError(
            "External engines are off for this profile. Turn them on before signing in."
        )
    name = detect.SPECS[executor].name
    binary = detect.resolve_binary(executor)
    if not binary:
        raise ExternalAgentError(f"{name} is not installed.")

    with _REGISTRY_LOCK:
        waiting = _ATTEMPTS.get(executor)
        if waiting is None or waiting.finished:
            waiting = None
            attempt = _ATTEMPTS[executor] = _Attempt(executor)
    if waiting is not None:
        return state(executor)
    try:
        script = _script(executor, name, [binary, *LOGIN_ARGV.get(executor, [])])
        _open_window(script, {_PROGRAM: binary, **_own_home(executor)})
    except (NoWindow, OSError) as exc:
        _LOG.info("external_login_no_window executor=%s err=%s", executor, exc)
        attempt.finished = True
        attempt.error = (
            f"Neo could not open a window for {name}. Open a terminal, run "
            f"`{LOGIN_COMMAND[executor]}`, sign in, then try again here."
        )
        raise ExternalAgentError(attempt.error) from exc
    attempt.thread = threading.Thread(
        target=_watch, args=(attempt,), name=f"neo-login-{executor}", daemon=True
    )
    attempt.thread.start()
    return state(executor)


def cancel(executor: str) -> dict[str, Any]:
    """Stop waiting. The window belongs to the person and stays open."""

    with _REGISTRY_LOCK:
        attempt = _ATTEMPTS.get(executor)
    if attempt is not None and not attempt.finished:
        attempt.stop.set()
        attempt.finished = True
        attempt.error = "Cancelled."
    return state(executor)


def state(executor: str) -> dict[str, Any]:
    """What the interface needs to draw the sign-in, at this moment."""

    with _REGISTRY_LOCK:
        attempt = _ATTEMPTS.get(executor)
    return {
        "executor": executor,
        "running": attempt is not None and not attempt.finished,
        "finished": attempt is not None and attempt.finished,
        "error": attempt.error if attempt else None,
        "command": LOGIN_COMMAND.get(executor, ""),
        "status": dict(attempt.outcome) if attempt and attempt.outcome else None,
    }


def states() -> dict[str, dict[str, Any]]:
    """Every executor's sign-in state, for one round trip instead of several."""

    return {name: state(name) for name in detect.SPECS}


def reset() -> None:
    """Stop waiting for every sign-in, and wait for the watchers to end."""

    with _REGISTRY_LOCK:
        attempts = list(_ATTEMPTS.values())
        _ATTEMPTS.clear()
    for attempt in attempts:
        attempt.stop.set()
    for attempt in attempts:
        if attempt.thread is not None:
            attempt.thread.join(timeout=15)


__all__ = [
    "LOGIN_ARGV",
    "LOGIN_COMMAND",
    "LOGIN_TIMEOUT_SECONDS",
    "cancel",
    "reset",
    "start",
    "state",
    "states",
]
