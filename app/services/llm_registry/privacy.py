"""What each AI feature uses, what may leave this computer, and who agreed to it.

Read by Settings, AI and privacy. Reading it changes nothing and contacts nothing outside
this computer.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.core.config import get_settings
from app.services.llm_registry.engines import (
    engine_traits,
    provider_type,
    runs_on_this_machine,
)
from app.services.llm_registry.features import _FEATURES, feature_status
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.types import ProviderUpdate

#: Features that may be given a cloud model to fall back on. Memories and search by
#: meaning never are: those only run on this computer.
_MAY_FALL_BACK = ("chat", "agent", "research", "code_suggestions", "pictures")


def destination(provider: dict[str, Any]) -> dict[str, Any]:
    """Where a provider's requests go. ``nearby``: another program on this computer, which
    may pass them on."""

    from app.services.provider_runtime.memory_budget import is_local_engine

    address = str(provider.get("base_url") or "")
    near = is_local_engine(address)
    passed_on = near and engine_traits(provider).load_per_request
    return {
        "provider": str(provider.get("name") or ""),
        # A model Ollama does not run itself: the server here sends it on.
        "address": "ollama.com" if passed_on
        else urlsplit(address).netloc.rpartition("@")[2] or address,
        "nearby": near and not passed_on,
    }


def model_elsewhere(route_name: str) -> str:
    """Who gets what this feature's model reads, or nothing when it runs on this computer."""

    from app.services.provider_runtime.router import select

    chosen = select(route_name, route_name)
    provider, model = chosen["provider_record"], chosen["model_record"]
    if runs_on_this_machine(provider, model) or provider_type(provider) in ("mock", "disabled"):
        # It takes over with all that was read so far.
        other = LLMRegistryService(initialize=False).hosted_fallback(chosen["route_record"]) if (
            chosen.get("route_record")
        ) else None
        if other and other["allowed"]:
            return f"{other['provider'] or other['address']} if the AI on this computer fails"
        return ""
    place = destination(provider)
    return place["provider"] or place["address"]


def to_ask_about(provider: dict[str, Any], model: dict[str, Any]) -> dict[str, Any] | None:
    """What to tell someone before this model answers them, or None.

    Once per provider and address: someone who was told where their messages go and
    agreed is not asked again.
    """

    if runs_on_this_machine(provider, model) or provider_type(provider) in ("mock", "disabled"):
        return None
    if (provider.get("metadata") or {}).get("told") == str(provider.get("base_url") or ""):
        return None
    return destination(provider)


def note_told(provider: dict[str, Any], model: dict[str, Any]) -> None:
    """Remember that someone agreed to send what they write to this provider's address.

    It only stops the question. It allows no fallback and no other feature.
    """

    if to_ask_about(provider, model):
        told = {**(provider.get("metadata") or {}), "told": str(provider.get("base_url") or "")}
        LLMRegistryService(initialize=False).update_provider(
            provider["id"], ProviderUpdate(metadata=told)
        )


def _cloud_models(service: LLMRegistryService) -> list[dict[str, Any]]:
    """The models a feature could be allowed to fall back on."""

    found = []
    for provider in service.list_providers():
        if not provider.get("enabled") or provider_type(provider) in ("mock", "disabled"):
            continue
        for model in service.list_models(provider["id"]):
            if not model.get("enabled") or model.get("supports_embeddings"):
                continue
            if runs_on_this_machine(provider, model):
                continue
            found.append({
                **destination(provider), "provider_id": provider["id"], "model_id": model["id"],
                "model": str(model.get("display_name") or model["model_name"]),
                "key_missing": bool(
                    provider.get("api_key_ref") and not provider.get("api_key_configured")
                ),
            })
    return found


def _fallbacks(service: LLMRegistryService, features: list[dict]) -> list[dict[str, Any]]:
    """One row for each feature that may fall back on a cloud model, plus any other place
    where that was allowed, so that nothing allowed is out of sight."""

    by_route = {route: (feature, name) for feature, name, route in _FEATURES}
    here = {row["feature"]: row["on_this_computer"] for row in features}
    rows = []
    for route in service.list_routes():
        feature, name = by_route.get(route["route_name"], ("", ""))
        hosted = service.hosted_fallback(route) or {}
        if feature not in _MAY_FALL_BACK and not hosted.get("allowed"):
            continue
        rows.append({
            "route": route["route_name"],
            "name": name or route["route_name"].replace("_", " ").capitalize(),
            "here": here.get(feature, False),
            "provider_id": route.get("fallback_provider_id") if hosted else None,
            "model_id": route.get("fallback_model_id") if hosted else None,
            "provider": hosted.get("provider", ""), "model": hosted.get("model", ""),
            "allowed": bool(hosted.get("allowed")),
        })
    order = [route for _feature, _name, route in _FEATURES]
    return sorted(rows, key=lambda row: order.index(row["route"])
                  if row["route"] in order else len(order))


def _web() -> str:
    from app.services import home_country
    from app.services.search.providers import PROVIDER_INFO

    settings = get_settings()
    provider = settings.web_search_provider.lower().strip()
    live = "Weather and currency questions go to Open-Meteo and Frankfurter."
    if not settings.web_search_enabled or provider == "disabled":
        return f"Web search is off. {live}"
    name = PROVIDER_INFO.get(provider, (provider,))[0]
    asks = ", which asks other search engines" if provider == "searxng" else ""
    country = (
        "" if home_country.chosen() == home_country.NOT_USED
        else " Where an answer depends on your country, its name goes along."
    )
    return (
        f"Search words go to {name}{asks}, or to another search service if that fails.{country} "
        f"Neo then visits the pages it finds. {live}"
    )


def _accounts() -> str:
    from app.services.integrations.service import connections

    names = sorted({str(row.get("provider") or "").capitalize() for row in connections()})
    if not names:
        return "None connected."
    return f"{', '.join(names)}. Neo contacts them for what you allowed when you connected them."


def _coding_engines() -> str:
    from app.services import chat_prefs
    from app.services.external_agents import detect

    if not chat_prefs.external_agents_enabled():
        return "None turned on."
    names = [str(row.get("name")) for row in detect.statuses() if row.get("available")]
    if not names:
        return "None signed in."
    return (
        f"{', '.join(names)}. When you choose one, your request and the files it works on go "
        "to the company behind it."
    )


def _commands() -> str:
    from app.services.isolation.launch import sandbox_available

    if sandbox_available():
        return "They have no internet access."
    return "They can use the internet. Neo asks you before it runs one."


def _memory() -> str:
    from app.services.memory import choices

    if not choices.on():
        return "Off. Neo remembers nothing new and uses nothing it knew."
    seen_by = " and ".join(filter(None, (
        choices.with_online_models() and "online models",
        choices.with_coding_apps() and "coding apps",
    )))
    kept = "What you write in a chat still goes to the model you chose for it."
    if not seen_by:
        return f"It stays on this computer. Online models and coding apps do not see it. {kept}"
    return (
        f"You let {seen_by} see what fits your question. Memories you keep on this computer "
        f"never go along. {kept}"
    )


def _apps() -> str:
    from app.services.computer import service

    if not service.enabled():
        return "Neo does not use them."
    from app.services.computer import choices

    allowed = [f"{one['name']} ({one['maker']})" for one in choices.everything()["plans"]
               if one["allowed"]]
    if choices.with_online_models():
        allowed.insert(0, "online AIs")
    if not allowed:
        return "Only AIs on this computer may use them, so what they show stays here."
    return (
        f"You let {', '.join(allowed)} use them. What an app shows goes to the one that does the "
        "task. With an AI on this computer it stays here."
    )


def _leaves(features: list[dict], cloud: list[dict]) -> list[dict[str, str]]:
    """What can leave this computer: (what, what happens, where to change it)."""

    elsewhere = [row for row in features if row["provider"] and not row["on_this_computer"]]
    used = ", ".join(sorted({f"{row['name']}: {row['provider']}" for row in elsewhere}))
    if used:
        models = f"In use. {used}."
    elif cloud:
        models = f"Set up but not in use: {', '.join(sorted({row['provider'] for row in cloud}))}."
    else:
        models = "None set up."
    rows = []
    for row_id, name, say, change in (
        ("web", "Web answers and Research", _web, "general"),
        ("cloud", "Cloud models", lambda: models, "models"),
        ("memory", "What Neo remembers", _memory, "memory"),
        ("accounts", "Connected accounts", _accounts, "accounts"),
        ("engines", "Coding apps", _coding_engines, "engines"),
        ("apps", "Your apps", _apps, "computer"),
        ("commands", "Commands in tasks", _commands, ""),
        ("downloads", "Downloads", lambda: (
            "Hugging Face, GitHub or Ollama see which model or engine you download, and GitHub "
            "which repository you import. Nothing you write is sent with it."
        ), ""),
    ):
        try:
            text = say()
        except Exception:  # noqa: BLE001 - one unreadable part must not hide the others
            text = "Neo could not check this just now."
        rows.append({"id": row_id, "name": name, "text": text, "change": change})
    return rows


def overview() -> dict[str, Any]:
    service = LLMRegistryService()
    features = feature_status()
    cloud = _cloud_models(service)
    return {
        "features": features,
        "fallbacks": _fallbacks(service, features),
        "cloud_models": cloud,
        "leaves": _leaves(features, cloud),
    }
