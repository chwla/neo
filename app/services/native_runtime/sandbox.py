"""Confine the engine with the platform's sandbox, and say plainly how protected it is.

The main risk is a crafted model file exploiting a parsing bug in the engine. The
sandbox limits what such an engine could then do. On macOS (Seatbelt) it:

* reads nothing under the home folder, Neo's data folder or Neo's install folder
  (``.env``, chats, memories) except the model files it was given, its key file and
  its own runtime folder;
* writes nothing except its own temporary folder (and ``/dev``);
* sends no network traffic: outbound connections and local sockets are refused; it
  can only answer on its own loopback port.

Measured on an Apple M5 (neo-tests evidence ``native-p0``): no change to generation
speed; each load recompiles Metal shaders (about 8 s) because the shared shader cache
is not writable. ``native_sandbox_metal_cache`` lifts that one restriction, and the
protection status then names it.

Linux (Landlock) and Windows (low integrity) come later. Until then those platforms run
with the baseline protections every platform has, and the status says so.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import get_base_settings

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
#: What every platform has, sandbox or not.
BASELINE = (
    "loopback only, with a fresh key every launch",
    "offline: the engine never downloads anything",
    "a clean environment and a verified binary",
    "stopped with Neo",
)


@dataclass(frozen=True)
class Protection:
    level: str  # "full" | "basic"
    sandbox: str | None
    baseline: tuple[str, ...] = BASELINE
    confined: tuple[str, ...] = ()
    exceptions: tuple[str, ...] = ()
    reason: str = ""

    def as_dict(self) -> dict:
        return {"level": self.level, "sandbox": self.sandbox, "baseline": list(self.baseline),
                "confined": list(self.confined), "exceptions": list(self.exceptions),
                "reason": self.reason}


@dataclass(frozen=True)
class Confinement:
    readable_files: tuple[Path, ...]
    runtime_dir: Path
    writable_dir: Path
    denied_trees: tuple[Path, ...] = field(default_factory=tuple)


def _metal_cache_dir() -> str | None:
    try:
        out = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True,
                             text=True, timeout=5, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.realpath(out) if out else None


def protection() -> Protection:
    settings = get_base_settings()
    if not settings.native_sandbox:
        return Protection("basic", None, reason="the engine sandbox is turned off in settings")
    if sys.platform == "darwin" and Path(SANDBOX_EXEC).exists():
        exceptions = ()
        if settings.native_sandbox_metal_cache:
            exceptions = ("may write the shared Metal shader cache of this user account",)
        return Protection(
            "full",
            "seatbelt",
            confined=(
                "cannot read your files or Neo's data, only the model it runs",
                "cannot write outside its own temporary folder",
                "cannot make network connections",
            ),
            exceptions=exceptions,
        )
    if sys.platform == "darwin":
        return Protection("basic", None, reason="macOS sandbox-exec is not available")
    return Protection("basic", None, reason="the engine sandbox for this system is not built yet")


def _sbpl(path: str | Path) -> str:
    return json.dumps(os.path.realpath(os.fspath(path)))


def macos_profile(confinement: Confinement, *, metal_cache: bool) -> str:
    """The Seatbelt profile; later rules override earlier ones."""

    home = os.path.realpath(os.path.expanduser("~"))
    rules = [
        "(version 1)",
        "(allow default)",
        "(deny network-outbound)",
        "(deny network-outbound (remote unix-socket))",
        '(deny file-write* (subpath "/"))',
        f"(allow file-write* (subpath {_sbpl(confinement.writable_dir)}))",
        '(allow file-write* (subpath "/dev"))',
        f"(deny file-read* (subpath {json.dumps(home)}))",
    ]
    rules += [f"(deny file-read* (subpath {_sbpl(tree)}))" for tree in confinement.denied_trees]
    rules += [f"(allow file-read* (literal {_sbpl(p)}))" for p in confinement.readable_files]
    rules.append(f"(allow file-read* (subpath {_sbpl(confinement.runtime_dir)}))")
    rules.append(f"(allow file-read* (subpath {_sbpl(confinement.writable_dir)}))")
    if metal_cache:
        cache = _metal_cache_dir()
        if cache:
            for name in ("com.apple.metal", "com.apple.metalfe"):
                rules.append(f"(allow file-write* (subpath {_sbpl(os.path.join(cache, name))}))")
    return "\n".join(rules)


def wrap(argv: list[str], confinement: Confinement) -> tuple[list[str], Protection]:
    """``argv`` confined as far as this platform allows, and the protection that results."""

    level = protection()
    if level.sandbox == "seatbelt":
        settings = get_base_settings()
        profile = macos_profile(confinement, metal_cache=settings.native_sandbox_metal_cache)
        return [SANDBOX_EXEC, "-p", profile, *argv], level
    return list(argv), level
