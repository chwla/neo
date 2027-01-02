"""A smaller AI already on this computer, for when the chosen one writes slower than people read."""

from __future__ import annotations

from typing import Any

import requests

from app.services.llm import LLMConfig
from app.services.llm_registry.engines import engine_traits
from app.services.local_models import store

#: Clearly smaller, so that it is clearly faster too.
_AT_MOST = 0.6
#: Smaller than this answers fast and mostly wrong.
_AT_LEAST_BYTES = 900_000_000


def _sizes(configs: list[LLMConfig]) -> dict[str, int]:
    """How much each entry has to read for every word it writes: the size of its files."""

    listed: dict[str, dict[str, int]] = {}
    sizes: dict[str, int] = {}
    for config in configs:
        traits = engine_traits({"provider_type": config.provider, "base_url": config.base_url})
        if traits.managed:
            entry = store.get(config.model)
            # Its drive may be unplugged, or its files were deleted outside Neo.
            there = entry is not None and store.complete(entry)
            sizes[config.id] = store.weights_bytes(entry) if there else 0
        elif traits.local:
            root = config.base_url.rstrip("/")
            if root not in listed:
                listed[root] = _ollama(root)
            sizes[config.id] = listed[root].get(config.model) or listed[root].get(
                f"{config.model}:latest", 0
            )
    return sizes


def _ollama(root: str) -> dict[str, int]:
    try:
        answer = requests.get(f"{root}/api/tags", timeout=2)
        answer.raise_for_status()
        return {
            str(model.get("name") or ""): int(model.get("size") or 0)
            for model in answer.json().get("models") or []
        }
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return {}


def than(current: str, rows: list[dict[str, Any]], configs: list[LLMConfig]) -> str | None:
    """The best of the clearly smaller ones here, or None. ``rows`` say what can be chosen."""

    may = {
        row["id"] for row in rows
        if row["on_this_computer"] and row["available"] and row.get("enabled", True)
    }
    if current not in may:
        return None
    sizes = _sizes([config for config in configs if config.id in may])
    most = sizes.get(current, 0) * _AT_MOST
    fitting = {key: size for key, size in sizes.items() if _AT_LEAST_BYTES <= size <= most}
    return max(fitting, key=fitting.__getitem__) if fitting else None
