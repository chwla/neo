"""What the person is waiting for before the first word of an answer, said as it is.

Most of a slow computer's wait is one of two things that look the same from outside: the model
is being read from the disk into memory, or it is reading the conversation.
"""

from __future__ import annotations

from app.services.llm_registry import engines


def _route(route_name: str) -> tuple[dict, dict]:
    from app.services.provider_runtime.router import select

    route = select("chat", route_name)
    return route["provider_record"], route["model_record"]


def _name(model: dict) -> str:
    return str(model.get("display_name") or model.get("model_name") or "the model")


def loading(route_name: str) -> str | None:
    """"Loading X into memory", if the next call has to do that first."""

    try:
        provider, model = _route(route_name)
        if not engines.engine_traits(provider).local or engines.loaded_state(provider, model):
            return None
        # No state can also mean the engine would not say; only a list without it is a no.
        there = engines.loaded_model_names(provider)
        if there is None or str(model.get("model_name") or "") in there:
            return None
        return f"Loading {_name(model)} into memory"
    except Exception:  # noqa: BLE001 - words about the wait never stop the answer
        return None


def reading(route_name: str) -> str | None:
    """What happens between asking the model and its first word."""

    try:
        provider, model = _route(route_name)
        if engines.engine_traits(provider).local:
            return loading(route_name) or "Reading the conversation"
        return f"Waiting for {_name(model)}"
    except Exception:  # noqa: BLE001
        return None
