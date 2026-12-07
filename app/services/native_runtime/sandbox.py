"""Confine the engine with the platform's sandbox, and say plainly how protected it is.

The main risk is a crafted model file exploiting a parsing bug in the engine. The
sandbox limits what such an engine could then do. On macOS (Seatbelt) it:

* reads nothing under the home folder, on external drives, or in Neo's data and install
  folders (``.env``, chats, memories) except the model files it was given, its key file and
  its own runtime folder;
* writes nothing except its own temporary folder (and ``/dev``);
* sends no network traffic: outbound connections and local sockets are refused; it
  can only answer on its own loopback port.

Measured on an Apple M5 (neo-tests evidence ``native-p0``): no change to generation
speed. The engine cannot write a shader cache either, so its GPU programs are compiled
ahead of time by the engine binary alone (``shader_cache``).

Linux (Landlock) and Windows (low integrity) come later. Until then those platforms run
with the baseline protections every platform has, and the status says so.
"""

from __future__ import annotations

import functools
import json
import os
import re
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


@functools.lru_cache(maxsize=1)
def user_cache_dir() -> str | None:
    """This user's cache folder, where macOS keeps compiled GPU programs."""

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
        return Protection(
            "full",
            "seatbelt",
            confined=(
                "cannot read your files or Neo's data, only the model it runs",
                "cannot write outside its own temporary folder",
                "cannot make network connections",
            ),
        )
    if sys.platform == "darwin":
        return Protection("basic", None, reason="macOS sandbox-exec is not available")
    return Protection("basic", None, reason="the engine sandbox for this system is not built yet")


def _sbpl(path: str | Path) -> str:
    return json.dumps(os.path.realpath(os.fspath(path)))


def macos_profile(confinement: Confinement) -> str:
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
        '(deny file-read* (subpath "/Volumes"))',  # external drives, which can hold models
    ]
    rules += [f"(deny file-read* (subpath {_sbpl(tree)}))" for tree in confinement.denied_trees]
    rules += [f"(allow file-read* (literal {_sbpl(p)}))" for p in confinement.readable_files]
    rules.append(f"(allow file-read* (subpath {_sbpl(confinement.runtime_dir)}))")
    rules.append(f"(allow file-read* (subpath {_sbpl(confinement.writable_dir)}))")
    return "\n".join(rules)


def macos_fill_profile(server: Path, cache: Path | None) -> str:
    """For running the engine without a model: everything denied but listing the GPU.

    It may run the engine binary, read the system's libraries and the engine's own
    folder, and talk to the GPU and to macOS's shader compiler. ``cache`` is the one
    folder it may write, Neo's own; None lets it write nothing. No network at all.
    """

    folder = _sbpl(server.parent)
    rules = [
        "(version 1)",
        "(deny default)",
        f"(allow process-exec (literal {_sbpl(server)}))",
        "(allow file-read-metadata)",
        '(allow file-read* (literal "/") (subpath "/usr/lib") (subpath "/System")',
        '  (subpath "/Library/Apple") (subpath "/private/var/db/dyld")',
        '  (literal "/dev/null") (literal "/dev/random") (literal "/dev/urandom")',
        f"  (subpath {folder}))",
        "(allow sysctl-read)",
        "(allow iokit-open)",
        '(allow mach-lookup (global-name "com.apple.bsd.dirhelper")',
        '  (global-name "com.apple.MTLCompilerService")',
        '  (xpc-service-name "com.apple.MTLCompilerService"))',
    ]
    root = user_cache_dir()
    if root:
        rules.append(f'(allow file-read* (regex #"^{re.escape(root)}/app[.]neo[.]engine[.]"))')
    if cache is not None:
        rules.append(f"(allow file-write* (subpath {_sbpl(cache)}))")
    return "\n".join(rules)


def wrap(argv: list[str], confinement: Confinement) -> tuple[list[str], Protection]:
    """``argv`` confined as far as this platform allows, and the protection that results."""

    level = protection()
    if level.sandbox == "seatbelt":
        return [SANDBOX_EXEC, "-p", macos_profile(confinement), *argv], level
    return list(argv), level
