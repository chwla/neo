"""Whether a newer Neo is out. Asked only after the person said yes, once a day at most.

The one request goes to GitHub, where Neo is published. It carries nothing about the person or
this installation; GitHub sees the internet address, as with any page. Neo never downloads or
installs anything by itself: it says there is a new version and how to get it.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime, timedelta

import requests

from app import __version__
from app.services import chat_prefs

LATEST_URL = "https://api.github.com/repos/chwla/neo/releases/latest"
PAGE_PREFIX = "https://github.com/chwla/neo/releases/"
EVERY = timedelta(days=1)
#: What went wrong is tried again sooner, and not at every page load.
AGAIN = timedelta(hours=1)
NOTES_LIMIT = 6_000

CHOICE = "look_for_new_versions"
FOUND = "new_version_found"

_LOCK = threading.Lock()


def parts(version: str) -> tuple[int, ...] | None:
    """``v1.2.3`` as numbers; None for a test version or anything else."""

    match = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})", version.strip())
    if match is None:
        return None
    numbers = [int(part) for part in match[1].split(".")]
    return tuple(numbers + [0] * (4 - len(numbers)))


def choice() -> bool | None:
    """Yes, no, or not asked yet."""

    return {"1": True, "0": False}.get(chat_prefs.get_preference(CHOICE) or "")


def choose(on: bool) -> None:
    chat_prefs.set_preference(CHOICE, "1" if on else "0")


def _remembered() -> dict:
    try:
        kept = json.loads(chat_prefs.get_preference(FOUND) or "{}")
    except json.JSONDecodeError:
        return {}
    return kept if isinstance(kept, dict) else {}


def _due(kept: dict, now: datetime) -> bool:
    try:
        looked = datetime.fromisoformat(str(kept.get("looked_at")))
    except ValueError:
        return True
    return now - looked >= (AGAIN if kept.get("failed") else EVERY) or looked > now


def _ask() -> dict:
    answer = requests.get(
        LATEST_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Neo"},
        timeout=(5, 10),
        allow_redirects=False,
    )
    if answer.status_code == 404:
        return {}  # nothing published yet
    answer.raise_for_status()
    release = answer.json()
    version = str(release.get("tag_name") or "")
    if parts(version) is None or release.get("draft") or release.get("prerelease"):
        return {}
    page = str(release.get("html_url") or "")
    return {
        "version": version.removeprefix("v"),
        "notes": str(release.get("body") or "")[:NOTES_LIMIT],
        "page": page if page.startswith(PAGE_PREFIX) else PAGE_PREFIX,
    }


def look() -> dict:
    """What the page shows: this version, the choice, and a newer version if there is one."""

    said = {"version": __version__, "looks": choice(), "newer": None}
    if said["looks"] is not True:
        return said
    with _LOCK:
        kept, now = _remembered(), datetime.now(UTC)
        if _due(kept, now):
            try:
                kept = {**_ask(), "looked_at": now.isoformat()}
            except (requests.RequestException, ValueError, AttributeError):
                kept = {**kept, "looked_at": now.isoformat(), "failed": True}
            chat_prefs.set_preference(FOUND, json.dumps(kept))
    found, mine = parts(str(kept.get("version") or "")), parts(__version__)
    if found and mine and found > mine:
        said["newer"] = {key: kept.get(key) or "" for key in ("version", "notes", "page")}
    return said
