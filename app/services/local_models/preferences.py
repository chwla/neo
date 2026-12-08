"""Choices about local AI that belong to this computer rather than to one profile.

Downloads and the engine are shared by every profile, so these are too. They live in
``<models>/preferences.json``, beside the models.
"""

from __future__ import annotations

from typing import Any

from app.core.config import get_base_settings
from app.services.local_models import store
from app.services.native_runtime.paths import ensure_private_dir, models_root

FILE = "preferences.json"
_DEFAULTS: dict[str, Any] = {
    #: Interrupted downloads carry on by themselves.
    "auto_resume": True,
    #: The engine was asked for and has not finished installing, so it is tried again.
    "engine_wanted": False,
    #: Where models run and how long an idle one stays loaded. "auto" leaves it to Neo.
    "device": "auto",
    "keep_alive": "auto",
}
_CHOICES = {
    "device": ("auto", "gpu", "cpu"),
    #: "-1" keeps a model loaded until Neo closes or memory runs short.
    "keep_alive": ("auto", "5m", "30m", "2h", "-1"),
}


def load() -> dict[str, Any]:
    try:
        data = store._read_json(models_root() / FILE)
    except (ValueError, OSError, store.StoreError):
        data = None
    data = data if isinstance(data, dict) else {}
    return {key: data[key] if _fits(key, data.get(key)) else value
            for key, value in _DEFAULTS.items()}


def _fits(key: str, value: Any) -> bool:
    return value in _CHOICES[key] if key in _CHOICES else isinstance(value, bool)


def save(**changes: Any) -> dict[str, Any]:
    for key, value in changes.items():
        if not _fits(key, value):
            raise ValueError(f"{value!r} is not a choice for {key}.")
    root = ensure_private_dir(models_root())
    updated = {**load(), **changes}
    store.write_json(root / FILE, updated)
    return updated


def auto_resume() -> bool:
    return bool(load()["auto_resume"])


def engine_option(name: str) -> dict[str, Any]:
    """``device`` or ``keep_alive``: what counts now, and what decided it.

    An environment variable (or ``.env``) wins over what was chosen in Settings. ``set_by``
    names it, so the page can say why a choice there would change nothing.
    """

    field = f"native_{name}"
    settings = get_base_settings()
    given = str(getattr(settings, field)).strip().lower()
    if field in settings.model_fields_set:
        return {"value": given, "set_by": f"NEO_{field.upper()}"}
    chosen = load()[name]
    return {"value": given if chosen == "auto" else chosen, "set_by": "", "chosen": chosen}
