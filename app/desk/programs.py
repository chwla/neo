"""Where this person's programs are, for a Neo that was started by its icon.

macOS gives such a program a bare PATH, and a Linux desktop the one of its session. What Homebrew,
nvm or an installer in ``~/.local/bin`` put on the computer is in neither, so Codex, Claude, Node
and npm looked as if they were not installed. A terminal finds them because the person's shell
reads their settings first. So that shell is asked, started as a terminal would start it.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from app.core.paths import IS_WINDOWS
from app.core.processes import run_bounded

_LOG = logging.getLogger(__name__)

#: A shell whose settings take longer than this is not waited for.
PATIENCE = 6.0
_MARK = "neo-asks-for-the-path"
#: Looked in as well, where they exist: the shell may not answer, or not know them.
_USUAL = (
    "/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin",
    "/snap/bin", "~/.local/bin", "~/.npm-global/bin", "~/.volta/bin", "~/.bun/bin", "~/.deno/bin",
    "~/.cargo/bin", "~/go/bin",
)


def _shell() -> str:
    import pwd

    try:
        return pwd.getpwuid(os.getuid()).pw_shell or os.environ.get("SHELL", "")
    except KeyError:
        return os.environ.get("SHELL", "")


def _asked(shell: str) -> str:
    """The PATH a terminal of this person has, or nothing."""

    try:
        said, _, _, _ = run_bounded(
            [shell, "-ilc", f"echo {_MARK}; /usr/bin/env printenv PATH; echo {_MARK}"],
            cwd=Path.home(), env={**os.environ, "TERM": "dumb"}, timeout=PATIENCE,
        )
    except (OSError, ValueError, RuntimeError):
        return ""
    # Settings may print something themselves, before or after.
    parts = said.split(_MARK)
    return parts[1].strip() if len(parts) > 2 else ""


def joined(*paths: str) -> str:
    """These in one, in order: whole paths of folders that exist, each once."""

    folders = dict.fromkeys(
        os.path.expanduser(one) for path in paths for one in path.split(os.pathsep)
    )
    return os.pathsep.join(one for one in folders if os.path.isabs(one) and os.path.isdir(one))


def find_programs() -> None:
    """Complete this process's PATH, and with it that of everything it starts."""

    if IS_WINDOWS:
        return  # what an icon starts has the whole PATH there
    asked = _asked(_shell())
    if not asked:
        _LOG.warning("the login shell did not say where its programs are")
    os.environ["PATH"] = joined(asked, os.environ.get("PATH", ""), os.pathsep.join(_USUAL))
