"""What Neo needs to know about each kind of model engine, kept in one place.

Features ask about behaviour instead of comparing provider type names. "Does this engine
run on this machine?" and "does each request carry its own context size?" are questions
here, so a new kind of engine is described once rather than at every call site that used
to test for ``"ollama"``.

The helpers below answer engine-specific questions (what is loaded, where a model runs)
by dispatching to the code that already knows how to ask each engine. Each returns
``None`` when the engine cannot say, and callers then behave as if nothing is known.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EngineTraits:
    #: Runs on this machine. Its requests share one engine, so research runs take turns
    #: and background work yields to foreground; nothing it is sent leaves the machine;
    #: it has no output limit of its own beyond the context window; and its measured
    #: speed decides the performance tier.
    local: bool = False
    #: Neo itself starts, supervises and stops the engine process.
    managed: bool = False
    #: Load settings (context size, prompt batch) travel with every request, and a change
    #: reloads the model. Otherwise they are fixed when the engine starts.
    load_per_request: bool = False
    #: Warm-up may load the model and prime its prompt cache ahead of a turn.
    primes: bool = False
    #: Closing a request's connection stops it, so background work can yield.
    preemptible: bool = False
    #: Reached at a base URL that the provider's settings name.
    needs_base_url: bool = False


#: The address Neo's own engine is known by: its scheduler queue, its performance
#: records and its picker entries. It is never dialled; each instance has its own port.
NATIVE_ENGINE_KEY = "native://local"

_NONE = EngineTraits()
_TRAITS: dict[str, EngineTraits] = {
    "ollama": EngineTraits(
        local=True, load_per_request=True, primes=True, preemptible=True, needs_base_url=True
    ),
    # Neo's built-in llama.cpp engine. Context and batch are fixed when an instance
    # starts; closing a request stops it mid-prompt (measured in neo-tests' P0 spike).
    "native": EngineTraits(local=True, managed=True, primes=True, preemptible=True),
    # A hosted or self-run OpenAI-style server. Neo cannot see where it runs, so it is
    # treated as remote even on localhost; research's own host check covers that case.
    "openai_compatible": EngineTraits(needs_base_url=True),
    "mock": _NONE,
    "disabled": _NONE,
}


def provider_type(provider: Mapping[str, Any] | str | None) -> str:
    """The provider type of a provider record, a resolved route, or a bare type name."""

    if isinstance(provider, Mapping):
        value = provider.get("provider_type") or provider.get("provider")
    else:
        value = provider
    return str(value or "").strip().lower()


def engine_traits(provider: Mapping[str, Any] | str | None) -> EngineTraits:
    """What an engine does, for a provider record, a route or a type name.

    An unknown type gets no traits at all: it is treated as a remote engine that
    supports nothing optional, which is the conservative reading.
    """

    return _TRAITS.get(provider_type(provider), _NONE)


def engine_key(provider: Mapping[str, Any]) -> str | None:
    """The engine a provider's requests share, for scheduling; ``None`` when remote.

    Ollama serves every model from one server, so its address is the engine; Neo's own
    engine shares one queue across its instances, as one machine runs them.
    """

    traits = engine_traits(provider)
    if not traits.local:
        return None
    if traits.managed:
        return NATIVE_ENGINE_KEY
    return provider.get("base_url") or None


#: Ollama serves these through its own cloud, whatever address the request goes to.
_CLOUD_TAG = re.compile(r"[:-]cloud$", re.IGNORECASE)


def runs_on_this_machine(provider: Mapping[str, Any], model: Mapping[str, Any]) -> bool:
    """Whether a model's requests are served by this computer, and cost nobody else anything.

    Decides which limits apply (``rate_limits``), so anything that could reach a hosted
    service is not counted: an Ollama on another host, one of Ollama's cloud models, and
    an OpenAI-style server even on localhost, which may be a proxy to a hosted one.
    """

    traits = engine_traits(provider)
    if not traits.local or _CLOUD_TAG.search(str(model.get("model_name") or "")):
        return False
    if traits.managed:
        return True
    from app.services.provider_runtime.memory_budget import is_local_engine

    return is_local_engine(provider.get("base_url"))


#: Kept on a route whose hosted fallback was allowed, when the model picker then moves it
#: to another model on this machine.
HOSTED_FALLBACK_ALLOWED = "allow_remote_fallback"


def hosted_fallback_allowed(route: Mapping[str, Any]) -> bool:
    """Whether someone chose this route's fallback with its first choice in view."""

    metadata = route.get("metadata") or {}
    return metadata.get("source") == "registry" or bool(metadata.get(HOSTED_FALLBACK_ALLOWED))


def fallback_allowed(
    route: Mapping[str, Any],
    primary: tuple[Mapping[str, Any], Mapping[str, Any]],
    fallback: tuple[Mapping[str, Any], Mapping[str, Any]],
) -> bool:
    """Whether a route's fallback may answer when its first choice could not.

    Going from a model on this machine to a hosted one sends the conversation out, so it
    takes a choice made for exactly that pair of places, not one left over from when the
    first choice was hosted too.
    """

    if not runs_on_this_machine(*primary) or runs_on_this_machine(*fallback):
        return True
    return hosted_fallback_allowed(route)


def is_native_key(base_url: str | None) -> bool:
    """Whether an engine address names Neo's own engine rather than a server."""

    return str(base_url or "").rstrip("/") == NATIVE_ENGINE_KEY


def _ollama_target(provider: Mapping[str, Any], model: Mapping[str, Any]) -> tuple[str, str] | None:
    if provider_type(provider) != "ollama":
        return None
    base_url = str(provider.get("base_url") or "")
    name = str(model.get("model_name") or "")
    return (base_url, name) if base_url and name else None


def loaded_state(provider: Mapping[str, Any], model: Mapping[str, Any]) -> dict[str, Any] | None:
    """The loaded instance of a model: ``{"context_length", "size", "size_vram"}``, or None."""

    if engine_traits(provider).managed:
        from app.services.native_runtime import residency

        return residency.loaded(str(model.get("model_name") or ""))
    target = _ollama_target(provider, model)
    if target is None:
        return None
    from app.services.llm import ollama_loaded_model

    return ollama_loaded_model(*target)


def loaded_model_names(provider: Mapping[str, Any]) -> list[str] | None:
    """Names of every model the engine has loaded, or None if it cannot be asked."""

    if engine_traits(provider).managed:
        from app.services.native_runtime import residency

        return residency.loaded_names()
    if provider_type(provider) != "ollama" or not provider.get("base_url"):
        return None
    from app.services.llm import ollama_loaded_model_names

    return ollama_loaded_model_names(str(provider["base_url"]).rstrip("/"))


def placement(provider: Mapping[str, Any], model: Mapping[str, Any]) -> str | None:
    """Where the engine runs a model (``cpu``, ``gpu``, ``hybrid``, ``unknown``); None if remote."""

    if engine_traits(provider).managed:
        from app.services.native_runtime import residency

        return residency.placement(str(model.get("model_name") or "") or None)
    target = _ollama_target(provider, model)
    if target is None:
        return None
    from app.services import performance

    return performance.placement(*target)
