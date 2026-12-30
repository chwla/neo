"""The apps of a Linux desktop, from the files that put them in its menu.

Also imported by Neo itself, so nothing here touches the screen.
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

_OUTSIDE = (
    "/var/lib/flatpak/exports/share", "~/.local/share/flatpak/exports/share",
    "/var/lib/snapd/desktop",
)


def _folders() -> list[Path]:
    home = os.environ.get("XDG_DATA_HOME") or "~/.local/share"
    shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    known = dict.fromkeys([home, *shared.split(":"), *_OUTSIDE])
    return [Path(folder).expanduser() / "applications" for folder in known if folder]


def _entry(path: Path) -> dict[str, str]:
    """The keys of ``[Desktop Entry]``. The groups after it are for extra menu lines."""

    found: dict[str, str] = {}
    try:
        lines = path.read_text("utf-8", "replace").splitlines()
    except OSError:
        return found
    inside = False
    for line in lines:
        if line.startswith("["):
            if inside:
                break
            inside = line.strip() == "[Desktop Entry]"
        elif inside and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            found[key.strip()] = value.strip()
    return found


def command(entry: dict) -> list[str]:
    """What starts an app, without the places for files it could be given."""

    try:
        words = shlex.split(entry.get("exec", ""))
    except ValueError:
        return []
    return [word.replace("%%", "%") for word in words if not (len(word) == 2 and word[0] == "%"
                                                              and word != "%%")]


def installed() -> list[dict]:
    """Every app a person finds in the menu: its name, its other names, and how it starts."""

    language = (os.environ.get("LANG") or "").split(".")[0]
    apps: dict[str, dict] = {}
    for folder in _folders():
        for path in sorted(folder.rglob("*.desktop")):
            key = "-".join(path.relative_to(folder).parts).removesuffix(".desktop")
            if key in apps:
                continue  # the person's own copy comes first
            entry = _entry(path)
            hidden = any(entry.get(name) == "true" for name in ("NoDisplay", "Hidden"))
            app = {
                "name": entry.get("Name", ""), "exec": entry.get("Exec", ""),
                "hidden": hidden or entry.get("Type") != "Application",
                "in_terminal": entry.get("Terminal") == "true",
                "window_class": entry.get("StartupWMClass", ""),
                # Linux says itself which apps are command lines, whatever they are called.
                "id": f"terminal:{key}" if "TerminalEmulator" in entry.get(
                    "Categories", "").split(";") else key,
                "also": [said for said in (
                    entry.get(f"Name[{language}]"), entry.get(f"Name[{language.split('_')[0]}]"),
                ) if said],
            }
            apps[key] = app
    return [app for app in apps.values() if app["name"] and not app["hidden"]
            and not app["in_terminal"] and command(app)]


def names() -> set[str]:
    return {name for app in installed() for name in (app["name"], *app["also"])}
