"""Setting up local AI: one choice from a person, everything else done for them.

Choosing a model starts three things at once: the engine, the model, and the small model
that memory search uses. They belong to the computer, so they go on while people use Neo,
change profile or close the page. A profile only remembers which model it asked for. A
request from that profile makes the switch once everything is here, and only after the
model has really answered: never a background thread, and never to a model that does not
work or over one chosen meanwhile.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from typing import Any

from sqlalchemy import select

from app.core.config import get_base_settings, get_settings
from app.services import chat_prefs
from app.services.llm import LLMMessage
from app.services.local_models import catalog, preferences, store
from app.services.local_models.downloads import DOWNLOADS, DownloadError, installed
from app.services.native_runtime import host, installer
from app.services.native_runtime.service import INSTALL_JOB, engine_state

_LOG = logging.getLogger(__name__)

KEY = "local_ai_setup"
#: What an installed engine takes on disk, compared with its download.
ENGINE_UNPACKED = 4
_FINISHING: dict[str, threading.Lock] = defaultdict(threading.Lock)


class SetupError(RuntimeError):
    """Setup cannot go on; the message says why, for a person."""


# --------------------------------------------------------------------- this computer


def engine_problem() -> str:
    """Why the engine cannot run on this computer, or nothing."""

    if get_base_settings().native_runtime_path:
        return ""
    try:
        return " ".join(host.preflight(installer.choose_package()))
    except installer.InstallError as exc:
        return str(exc)


def _engine_bytes() -> int:
    if engine_state() == "ready" or get_base_settings().native_runtime_path:
        return 0
    try:
        return installer.choose_package().size
    except installer.InstallError:
        return 0


def _missing_helpers() -> list[dict[str, Any]]:
    return [model for model in catalog.support_models() if installed(model["native"]) is None]


def sizes(models: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What setting up each model would download, and the disk space it needs, in bytes."""

    engine = _engine_bytes()
    helpers = sum(model["download_bytes"] for model in _missing_helpers())
    try:
        free = store.free_bytes(store.current_home())
    except OSError:
        free = 0
    found = {}
    for model in models:
        own = 0 if installed(model["native"]) else model["download_bytes"]
        disk = own + helpers + engine * ENGINE_UNPACKED
        found[model["id"]] = {
            "model": own, "engine": engine, "helper": helpers, "download": own + engine + helpers,
            "disk": disk, "keep_free": store.SPARE_BYTES, "free": free,
            "enough": not own or free >= disk + store.SPARE_BYTES,
        }
    return found


def ensure_engine() -> None:
    """Start installing the engine, unless it is here or on its way."""

    if engine_state() in ("ready", "off") or INSTALL_JOB.running():
        return
    problem = engine_problem()
    if problem:
        raise SetupError(problem)
    try:
        INSTALL_JOB.start()
    except RuntimeError:
        pass  # someone else has just started it
    except installer.InstallError as exc:
        raise SetupError(str(exc)) from exc


def get_model(model_id: str, accept_licence: str | None = None) -> dict[str, Any]:
    """Download a catalogue model, and whatever else it needs to work."""

    model = next((row for row in catalog.native_models() if row["id"] == model_id), None)
    if model is None:
        raise SetupError("That model is not in Neo's catalogue.")
    problem = engine_problem()
    if problem:
        raise SetupError(problem)
    needed = sizes([model])[model_id]
    if not needed["enough"]:
        raise SetupError(
            f"Not enough free disk space: this needs about "
            f"{(needed['disk'] + needed['keep_free']) / 1e9:.1f} GB, and "
            f"{needed['free'] / 1e9:.1f} GB is free. Free some space, or choose a smaller model."
        )
    item = DOWNLOADS.start(model_id, accept_licence=accept_licence)
    ensure_engine()
    for helper in _missing_helpers():
        try:
            DOWNLOADS.start(helper["id"])
        except (DownloadError, store.StoreError) as exc:
            # Chat works without it; memory is then searched by words.
            _LOG.warning("local_ai_helper_not_started reason=%s", exc)
    return item


def carry_on_at_start() -> None:
    """Neo has started: go on with what was interrupted, unless that is turned off."""

    wanted = preferences.load()
    if not wanted["auto_resume"]:
        return
    if wanted["engine_wanted"] and engine_state() != "ready" and not engine_problem():
        INSTALL_JOB.start()
    DOWNLOADS.resume_interrupted()


# ---------------------------------------------------------------------- this profile


def _read() -> dict[str, Any]:
    try:
        saved = json.loads(chat_prefs.get_preference(KEY) or "{}")
    except ValueError:
        saved = {}
    return saved if isinstance(saved, dict) else {}


def _save(**changes: Any) -> None:
    kept = {k: v for k, v in {**_read(), **changes}.items() if v is not None}
    chat_prefs.set_preference(KEY, json.dumps(kept))


def _chat() -> dict[str, Any]:
    from app.services.llm_registry.features import chat_status

    return chat_status()


def _has_chats() -> bool:
    from app.db.session import SessionLocal
    from app.models.chat import Chat

    with SessionLocal() as db:
        return db.execute(select(Chat.id).limit(1)).first() is not None


def status() -> dict[str, Any]:
    """Where this profile is. Reads only.

    ``stage``: ``choose`` (nothing was asked for), ``preparing``, ``finish`` (all here, ready
    to switch) or ``done``. ``first_run`` says the setup screen should open by itself.
    """

    if not get_base_settings().native_runtime_enabled:
        return {"enabled": False}
    saved, chat = _read(), _chat()
    model = catalog.native_model(str(saved.get("model_id") or ""))
    entry = installed(model["native"]) if model else None
    helper = next(iter(catalog.support_models()), None)
    engine = engine_state()
    stage = "done" if chat["ready"] else "choose"
    if model:
        stage = "finish" if entry and engine == "ready" else "preparing"
    return {
        "enabled": True,
        "problem": engine_problem(),
        "engine": engine,
        "install": INSTALL_JOB.snapshot(),
        "downloads": DOWNLOADS.snapshot(),
        "auto_resume": preferences.auto_resume(),
        "stage": stage,
        "model": {
            "id": model["id"], "name": model["display_name"], "bytes": model["download_bytes"],
            "installed": entry is not None, "licence": saved.get("licence"),
        } if model else None,
        "helper": {
            "id": helper["id"], "installed": installed(helper["native"]) is not None,
        } if helper else None,
        "chat": chat,
        "later": bool(saved.get("later")),
        "first_run": stage == "choose" and not saved.get("later") and not _has_chats(),
    }


def start(model_id: str, accept_licence: str | None = None) -> dict[str, Any]:
    """Get a model ready for this profile. The newest choice is the one that counts."""

    get_model(model_id, accept_licence)
    _save(model_id=model_id, before=_chat()["model_id"], later=None, licence=accept_licence)
    return status()


def later() -> dict[str, Any]:
    """Not now: the setup screen no longer opens by itself in this profile."""

    _save(later=True)
    return status()


def forget() -> dict[str, Any]:
    """This profile no longer waits for a model. Downloads are left as they are."""

    _save(model_id=None, before=None, licence=None)
    return status()


def finish(switch: bool = False) -> dict[str, Any]:
    """Try the model, then make it this profile's chat model.

    A model chosen by hand since setup began stays, unless ``switch`` says otherwise.
    """

    from app.services.llm_registry.selection import NotSelectable, select_stored_model

    with _FINISHING[str(get_settings().database_url)]:
        now = status()
        if now["stage"] != "finish":
            return {**now, "result": "ready" if now["stage"] == "done" else "waiting"}
        saved = _read()
        entry = installed((catalog.native_model(saved["model_id"]) or {})["native"])
        if not switch and now["chat"]["ready"] and now["chat"]["model_id"] != saved.get("before"):
            return {**now, "result": "kept", "kept": now["chat"]["model"]}
        started = time.monotonic()
        try:
            _try(entry["id"])
            moved = select_stored_model(entry["id"])
        except NotSelectable as exc:
            raise SetupError(str(exc)) from exc
        forget()
        return {**status(), "result": "ready", "moved_routes": moved,
                "seconds": round(time.monotonic() - started, 1)}


def _try(store_id: str) -> None:
    """Have the model answer once. It stays loaded, so the first real message is quick."""

    from app.services.native_runtime.client import NativeClient

    client = NativeClient(
        store_id, timeout=get_settings().chat_timeout_seconds, num_predict=32,
        disable_thinking=True,
    )
    try:
        result = client.chat_with_metadata([LLMMessage(role="user", content="Say hello.")])
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, it did not answer
        _LOG.warning("local_ai_model_did_not_answer model=%s", store_id, exc_info=True)
        raise SetupError(f"The model is here but did not answer. {exc}") from exc
    if not (result.content.strip() or result.completion_tokens):
        raise SetupError("The model is here but gave an empty answer. Try again, or choose "
                         "another model.")
