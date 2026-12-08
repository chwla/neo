"""Choices about local AI that belong to this computer rather than to one profile.

Downloads and the engine are shared by every profile, so these are too. They live in
``<models>/preferences.json``, beside the models.
"""

from __future__ import annotations

from typing import Any

from app.services.local_models import store
from app.services.native_runtime.paths import ensure_private_dir, models_root

FILE = "preferences.json"
_DEFAULTS: dict[str, Any] = {
    #: Interrupted downloads carry on by themselves.
    "auto_resume": True,
    #: The engine was asked for and has not finished installing, so it is tried again.
    "engine_wanted": False,
}


def load() -> dict[str, Any]:
    try:
        data = store._read_json(models_root() / FILE)
    except (ValueError, OSError, store.StoreError):
        data = None
    data = data if isinstance(data, dict) else {}
    return {key: data[key] if isinstance(data.get(key), type(value)) else value
            for key, value in _DEFAULTS.items()}


def save(**changes: bool) -> dict[str, Any]:
    root = ensure_private_dir(models_root())
    updated = {**load(), **{key: bool(value) for key, value in changes.items()}}
    store.write_json(root / FILE, updated)
    return updated


def auto_resume() -> bool:
    return bool(load()["auto_resume"])
