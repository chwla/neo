"""Whether the Ollama program is on this computer, for what Neo says when it does not answer.

Somebody new may never have heard of Ollama. "It is not running" sends them looking for a
program they do not have, and "it is not installed" makes those who closed it install it again.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from app.core.paths import IS_WINDOWS, in_container
from app.services.provider_runtime.memory_budget import is_local_engine

NOT_FOUND = "No AI was found on this computer."


def _app() -> Path | None:
    """The app with a window of its own, where its installer puts it."""

    if sys.platform == "darwin":
        places = [Path("/Applications/Ollama.app"), Path.home() / "Applications/Ollama.app"]
    elif IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "")
        places = [Path(local) / "Programs/Ollama/ollama app.exe"] if local else []
    else:
        places = []
    return next((place for place in places if place.exists()), None)


def missing(address: str | None) -> bool | None:
    """Whether Neo would use an Ollama on this computer and there is none to start.

    None when Neo cannot know: in a container, or with an Ollama on another computer.
    """

    if in_container() or not is_local_engine(address):
        return None
    return _app() is None and shutil.which("ollama") is None


def how_to_open() -> str:
    """How this person starts the Ollama they have, as the beginning of a sentence."""

    if _app() is None:
        return "Start Ollama"
    return f"Open Ollama from {'the Start menu' if IS_WINDOWS else 'your Applications folder'}"
