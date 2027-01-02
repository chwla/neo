"""Where the running Neo is, for a second start of it: its port, and a key to ask for the small
window. In a file of the person's own data folder that only they can read."""

from __future__ import annotations

import json
import os
from pathlib import Path

NAME = "neo-desk.json"


def folder() -> Path:
    given = os.environ.get("NEO_DATA_DIR")
    return Path(given).expanduser() if given else Path(__file__).resolve().parents[2] / "data"


def note(port: int, key: str) -> None:
    place = folder() / NAME
    place.parent.mkdir(parents=True, exist_ok=True)
    place.unlink(missing_ok=True)
    with os.fdopen(os.open(place, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
        json.dump({"port": port, "key": key}, file)


def forget() -> None:
    (folder() / NAME).unlink(missing_ok=True)


def running() -> tuple[int, str] | None:
    """The Neo that has this data open, if one answers there."""

    from app.cli.launch import is_neo

    try:
        said = json.loads((folder() / NAME).read_text())
        port, key = int(said["port"]), str(said["key"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (port, key) if is_neo(port) else None
