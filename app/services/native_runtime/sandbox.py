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

On Linux, Landlock (``landlock.py``, applied by the lifeline just before the engine
starts) gives the same file rules as an allowlist; network rules need Linux 6.7, and
older kernels get "partial" protection that says so. On Windows the engine runs at low
integrity (``integrity.py``): it cannot write your files or Neo's data, but can still
read them, so that is "partial" too.

What is reported for a running engine is what it actually got: the lifeline reports
whether Landlock was applied, and on Windows the engine's token is read back. A
sandbox that cannot be applied leaves the baseline protections, said plainly.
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
from app.services.native_runtime import integrity, landlock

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
    level: str  # "full" | "partial" | "basic"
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
    #: The loopback port the engine answers on (Landlock lets it bind only this one).
    port: int | None = None


@functools.lru_cache(maxsize=1)
def user_cache_dir() -> str | None:
    """This user's cache folder, where macOS keeps compiled GPU programs."""

    try:
        out = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True,
                             text=True, timeout=5, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.realpath(out) if out else None


@functools.lru_cache(maxsize=1)
def _landlock_abi() -> tuple[int, str]:
    return landlock.abi_version()


@functools.lru_cache(maxsize=1)
def _low_integrity() -> tuple[bool, str]:
    return integrity.available()


def _landlock_protection(abi: int, sockets: bool = True) -> Protection:
    words = landlock.describe(abi, sockets=sockets)
    return Protection(
        "full" if abi >= 4 else "partial",
        "landlock",
        confined=tuple(words["confined"]),
        exceptions=tuple(words["exceptions"]),
    )


LOW_INTEGRITY = Protection(
    "partial",
    "low-integrity",
    confined=(
        "cannot change your files or Neo's data, only its own temporary folder",
        "cannot interfere with Neo or your other programs",
    ),
    exceptions=(
        "it can still read your files: Windows cannot hide them from the engine without "
        "also cutting it off from the graphics driver and from Neo",
        "network: the engine runs offline and answers only on loopback, but Windows does "
        "not enforce that",
    ),
)


def protection() -> Protection:
    """The protection an engine launched now is expected to get."""

    settings = get_base_settings()
    if not settings.native_sandbox:
        return Protection("basic", None, reason="the engine sandbox is turned off in settings")
    if sys.platform.startswith("linux"):
        abi, why = _landlock_abi()
        return _landlock_protection(abi) if abi >= 1 else Protection("basic", None, reason=why)
    if os.name == "nt":
        usable, why = _low_integrity()
        return LOW_INTEGRITY if usable else Protection("basic", None, reason=why)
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
    """``argv`` confined as far as this platform allows, and the protection expected.

    Seatbelt wraps the command line. Landlock is applied by the lifeline with
    :func:`landlock_rules`, and low integrity by the launcher before the engine runs;
    their command lines are unchanged.
    """

    level = protection()
    if level.sandbox == "seatbelt":
        return [SANDBOX_EXEC, "-p", macos_profile(confinement), *argv], level
    return list(argv), level


def landlock_rules(confinement: Confinement) -> dict:
    """The Landlock rules for one launch, as the lifeline reads them."""

    return landlock.spec(
        read_files=[str(p) for p in confinement.readable_files],
        runtime_dir=str(confinement.runtime_dir),
        writable_dir=str(confinement.writable_dir),
        bind_port=confinement.port,
    )


def from_report(report: dict | None) -> Protection:
    """What the lifeline reports it applied, as the protection the engine really has."""

    if isinstance(report, dict) and report.get("sandbox") == "landlock":
        try:
            return _landlock_protection(int(report.get("abi") or 0),
                                        sockets=report.get("sockets") is not False)
        except (TypeError, ValueError):
            pass
    reason = report.get("reason") if isinstance(report, dict) else None
    return Protection(
        "basic", None,
        reason=str(reason or "the sandbox could not be applied when the engine started"),
    )


def windows_obtained(pid: int) -> Protection:
    """The protection a Windows engine really has, read from its token."""

    rid = integrity.level(pid)
    if rid == integrity.LOW_RID:
        return LOW_INTEGRITY
    shown = "unknown" if rid is None else f"{rid:#x}"
    return Protection("basic", None,
                      reason=f"Windows reports the engine's integrity level as {shown}, not low")
