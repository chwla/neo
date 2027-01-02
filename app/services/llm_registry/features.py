"""What each AI feature runs on, and whether it can work now.

Features use different routes, which may point at Neo's own engine, at an Ollama server or
at a hosted provider. This says in one place which model each feature has, whether that
model runs on this computer, and what is missing or limited, so that nothing stops working
or leaves the computer unnoticed. It reads settings and asks a local Ollama what it has;
it never loads a model or calls a hosted provider.
"""

from __future__ import annotations

from typing import Any

import requests

from app.core.config import get_settings
from app.services.llm_registry.engines import engine_traits, runs_on_this_machine
from app.services.llm_registry.service import PICKER_ROUTES, LLMRegistryService

#: Feature, its name, and the route it uses.
_FEATURES = (
    ("chat", "Chat and web answers", "chat"),
    ("agent", "Agent Mode", "agent"),
    ("research", "Research", "research"),
    ("code_suggestions", "Code suggestions", "patch_proposal"),
    ("pictures", "Picture descriptions", "vision"),
    ("meaning_search", "Search by meaning (memory, gallery, research)", "embedding"),
)
#: What Neo's tests of a catalogue model call these features. Research is left out: its
#: result depends on what the web returned as much as on the model.
_TESTED_AS = {"chat": "chat", "agent": "agent", "code_suggestions": "coding"}
_OLLAMA_TIMEOUT_SECONDS = 2
_ENGINE_PROBLEMS = {
    "off": ("The built-in engine is turned off.", "Turn it on, or choose another model."),
    "not_installed": (
        "The built-in engine is not installed.", "Install it in the engine settings.",
    ),
    "changed": (
        "The built-in engine's files have changed since they were installed.",
        "Install it again in the engine settings.",
    ),
}


def _ollama_models(base_url: str, seen: dict[str, set[str] | None]) -> set[str] | None:
    """The models an Ollama server has, or None when it cannot be reached."""

    if base_url not in seen:
        try:
            response = requests.get(f"{base_url}/api/tags", timeout=_OLLAMA_TIMEOUT_SECONDS)
            response.raise_for_status()
            names = {str(item.get("name") or "") for item in response.json().get("models") or []}
            seen[base_url] = names | {name.removesuffix(":latest") for name in names}
        except (requests.RequestException, ValueError, AttributeError):
            seen[base_url] = None
    return seen[base_url]


def ollama_answers(base_url: str) -> bool:
    return _ollama_models(str(base_url).rstrip("/"), {}) is not None


def _problem(
    provider: dict, model: dict, seen: dict, coming: bool = False
) -> tuple[str, str] | None:
    """Why a model cannot be used now and what to do about it, or None.

    ``coming`` counts an engine that is being installed as there: for what a choice would
    change, not for what works this second."""

    if not provider or not model:
        return "No model is set.", "Choose a model."
    if not provider.get("enabled") or not model.get("enabled"):
        return "Its model is turned off or was removed.", "Choose another model."
    traits = engine_traits(provider)
    if traits.managed:
        from app.services.local_models import store
        from app.services.native_runtime.service import INSTALL_JOB, engine_state

        state = engine_state()
        soon = coming and INSTALL_JOB.snapshot().get("state") == "running"
        if state != "ready" and not (soon and state == "not_installed"):
            return _ENGINE_PROBLEMS[state]
        entry = store.get(str(model["model_name"]))
        if entry is None or not store.check_files(entry)[0]:
            return "Its model's file is missing or has changed.", "Download the model again."
    elif traits.local:
        names = _ollama_models(str(provider.get("base_url") or "").rstrip("/"), seen)
        if names is None:
            from app.services.provider_runtime import ollama_here

            if ollama_here.missing(provider.get("base_url")):
                return ollama_here.NOT_FOUND, "Set one up, or add an online AI."
            return "Ollama is not running.", (
                f"{ollama_here.how_to_open()}, or choose another model."
            )
        if not names:  # somebody's first minutes: no name they have never heard
            return "No AI model has been downloaded.", "Download one, or add an online AI."
        if model["model_name"] not in names:
            return "Ollama does not have this model.", "Download it, or choose another model."
    return None


def _limits(feature: str, provider: dict, model: dict) -> tuple[str, str] | None:
    """What works less well with this model, or None."""

    managed = engine_traits(provider).managed
    if feature == "pictures" and managed and not model.get("supports_vision"):
        return "This model cannot see pictures.", "Choose a model that can."
    if feature == "agent" and managed and not model.get("supports_tools"):
        return (
            "This model's tool calls are not verified, so Agent Mode uses written "
            "instructions instead. It may need more steps.",
            "Choose a model with verified tool calls.",
        )
    count = _weak_at(model, _TESTED_AS.get(feature)) if managed else None
    if count:
        return (f"It got {count[0]} of {count[1]} right in Neo's own test of this.",
                "Choose another model.")
    return None


def _weak_at(model: dict, use: str | None) -> tuple[int, int] | None:
    """How a model from Neo's catalogue did at something it was found to be weak at."""

    from app.services.local_models import catalog, suitability

    sha256 = (model.get("metadata") or {}).get("sha256")
    for known in catalog.native_models() if use and sha256 else ():
        if any(file["sha256"] == sha256 for file in known["native"]["files"]):
            return next(((row["right"], row["of"]) for row in suitability.uses(known)
                         if row["use"] == use and row["level"] == "weak"), None)
    return None


def _remark(model: dict) -> str:
    """What to know about a model that does everything asked of it."""

    if (model.get("capabilities") or {}).get("thinking") == "always":
        return "This model always reasons first, so short answers take longer."
    return ""


def _standing(row: dict[str, Any]) -> int:
    """How well a feature works, for comparing two models."""

    if row["state"] == "ready":
        return 2 if row["why"] else 3
    return 1 if row["state"] == "limited" else 0


def feature_status(
    instead: dict[str, tuple[dict, dict]] | None = None, seen: dict | None = None
) -> list[dict[str, Any]]:
    """``instead`` gives routes the provider and model of a choice that is not made yet."""

    service = LLMRegistryService()
    seen = {} if seen is None else seen
    found = []
    for feature, name, route_name in _FEATURES:
        route = service.get_route(route_name) or {}
        provider, model = (instead or {}).get(route_name) or (
            service.get_provider(route.get("provider_id") or "") or {},
            service.get_model(route.get("model_id") or "") or {},
        )
        row = _row(feature, name, provider, model, seen, coming=bool(instead))
        if feature == "chat":
            chat = provider, model
        elif feature == "pictures" and row["state"] == "unavailable":
            _explain_pictures(row, provider, *chat)
        found.append(row)
    asked = next(row for row in found if row["feature"] == "chat")
    found.append(_memory_row(service, seen, instead, asked))
    return found


def _explain_pictures(row: dict[str, Any], provider: dict, chat: dict, model: dict) -> None:
    """Pictures go to Ollama when the built-in model someone chats with cannot see them.
    Without Ollama, that is the reason to give: they may never have used it."""

    traits = engine_traits(provider)
    if traits.local and not traits.managed and engine_traits(chat).managed:
        if model and not model.get("supports_vision"):
            name = model.get("display_name") or model["model_name"]
            row.update(why=f"{name} cannot see pictures.", fix="Choose a model that can.")


def used_for() -> dict[str, list[str]]:
    """What this profile uses each model in Neo's own store for."""

    service = LLMRegistryService()
    found: dict[str, list[str]] = {}
    for _feature, name, route_name in _FEATURES:
        route = service.get_route(route_name) or {}
        if engine_traits(service.get_provider(route.get("provider_id") or "")).managed:
            model = service.get_model(route.get("model_id") or "") or {}
            found.setdefault(str(model.get("model_name")), []).append(name)
    return found


def chat_status() -> dict[str, Any]:
    """Whether this profile's chat has a model that can answer, and which."""

    service = LLMRegistryService()
    route = service.get_route("chat") or {}
    provider = service.get_provider(route.get("provider_id") or "") or {}
    model = service.get_model(route.get("model_id") or "") or {}
    row = _row("chat", "Chat", provider, model, {})
    return {"ready": row["state"] != "unavailable", "model_id": model.get("id"),
            "model": row["model"], "provider": row["provider"],
            "on_this_computer": row["on_this_computer"], "why": row["why"]}


def _listed(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def effects_of_choosing(model_name: str, base_url: str | None) -> list[dict[str, Any]] | None:
    """What choosing this model for chat would change elsewhere; None if it cannot be chosen.

    Features that change in the same way share one line.

    ``kind`` is ``leaves`` (what is written goes to a hosted service), ``worse``, ``better``
    or ``moves`` (the feature uses another model and works as before).
    """

    service = LLMRegistryService()
    target = service.picker_route_target(model_name, base_url)
    if target is None:
        return None
    provider, model = target
    instead = {name: target for name in PICKER_ROUTES}
    seen: dict[str, set[str] | None] = {}
    for name, follower in service.followers(provider, model, seen):
        instead[name] = (service.get_provider(follower["provider_id"]) or {}, follower)
    before = {row["feature"]: row for row in feature_status(seen=seen)}
    alike: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in feature_status(instead, seen):
        was = before[row["feature"]]
        if was["on_this_computer"] and not row["on_this_computer"] and row["provider"]:
            change = "leaves", f": what you write will be sent to {row['provider']}."
        elif _standing(row) < _standing(was):
            change = "worse", f": {row['why']}"
        elif _standing(row) > _standing(was):
            change = "better", " will work better." if _standing(was) else " will work."
        elif row["model"] != was["model"] and row["feature"] not in ("chat", "agent"):
            change = "moves", f" will use {row['model']} too."
        else:
            continue
        alike.setdefault(change, []).append(row)
    effects = [
        {"features": [row["feature"] for row in rows], "kind": kind,
         "text": _listed([row["name"] for row in rows]) + text}
        for (kind, text), rows in alike.items()
    ]
    order = ("leaves", "worse", "better", "moves")
    return sorted(effects, key=lambda item: order.index(item["kind"]))


def _row(
    feature: str, name: str, provider: dict, model: dict, seen: dict, coming: bool = False
) -> dict[str, Any]:
    problem = _problem(provider, model, seen, coming)
    limits = None if problem or not model else _limits(feature, provider, model)
    here = bool(provider and model and runs_on_this_machine(provider, model))
    if feature == "meaning_search" and provider and not engine_traits(provider).local:
        problem = (
            "Only a model on this computer may be used for this.",
            "Choose an embedding model on this computer.",
        )
    if feature == "meaning_search" and problem:
        # Word search still answers.
        limits, problem = (f"{problem[0]} Neo searches by words meanwhile.", problem[1]), None
    if feature == "pictures" and limits:
        problem, limits = limits, None
    why, fix = problem or limits or (_remark(model), "")
    return {
        "feature": feature,
        "name": name,
        "model": str(model.get("display_name") or model.get("model_name") or ""),
        "provider": str(provider.get("name") or ""),
        "on_this_computer": here,
        "state": "unavailable" if problem else "limited" if limits else "ready",
        "why": why,
        "fix": fix,
    }


def _memory_row(
    service: LLMRegistryService, seen: dict, instead: dict[str, tuple[dict, dict]] | None,
    asked: dict[str, Any],
) -> dict[str, Any]:
    """Saving memories from a conversation: a model on this computer, or the extraction server
    that is named in the settings."""

    from app.services.llm_registry.service import NATIVE_PROVIDER_ID
    from app.services.memory.native_extraction import native_extraction_model, with_chat_model
    from app.services.memory.settings import MemorySettings

    settings = get_settings()
    native = native_extraction_model(settings, instead)
    name = "Remembering from conversations"
    if native is not None:
        provider = service.get_provider(NATIVE_PROVIDER_ID) or {}
        model = next(
            (m for m in service.list_models(NATIVE_PROVIDER_ID) if m["model_name"] == native), {}
        )
        return _row("memory", name, provider, model, seen, coming=bool(instead))
    memory = with_chat_model(MemorySettings.from_settings(settings), instead)
    provider = {
        "name": "Ollama", "enabled": True, "base_url": settings.ollama_url,
        "provider_type": "ollama",
    }
    model = {"model_name": memory.extraction_model, "enabled": True}
    if memory.extraction_provider != "ollama" or settings.memory_extraction_endpoint.strip():
        return {
            "feature": "memory", "name": name, "model": memory.extraction_model,
            "provider": "Server named in the settings", "on_this_computer": False,
            "state": "ready", "why": "", "fix": "",
        }
    row = _row("memory", name, provider, model, seen)
    if row["state"] == "unavailable" and asked["model"] and not asked["on_this_computer"]:
        # The online model that was asked anyway (``memory.chat_model_extraction``).
        row.update(
            {key: asked[key] for key in ("model", "provider", "on_this_computer", "state")},
            why="No model on this computer can do it, so the one you chat with does.", fix="",
        )
    elif row["state"] == "unavailable":
        row.update(
            state="limited",
            why=f"{row['why']} Neo still saves what you ask it to remember, and plain "
            "statements about yourself.",
            fix="Choose a built-in model for chat, or start Ollama.",
        )
    return row
