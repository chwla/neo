"""Make a model the one that answers chat, or refuse without changing anything.

The picker and the registry routes are separate stores. Selecting an entry the routes
cannot point at used to succeed anyway, so the picker named one model while another
answered. It is now refused before anything is written, and undone if the registry changed
between that check and the binding.
"""

from __future__ import annotations

from app.services.llm import LLMConfig, LLMRegistry
from app.services.llm_registry.engines import NATIVE_ENGINE_KEY
from app.services.llm_registry.service import LLMRegistryService

#: Why a picker entry cannot be selected: generation resolves its model through the
#: registry, and this entry has no enabled model there to answer with.
NOT_BINDABLE = (
    "This model cannot answer chat: it is missing or turned off in the model settings. "
    "Turn it on there, or choose another model."
)


class NotSelectable(ValueError):
    """The entry is there, but no model in the registry could answer for it."""


def select_model(
    config_id: str, registry: LLMRegistry | None = None
) -> tuple[list[LLMConfig], str, list[dict[str, str]]]:
    """The picker entries, the active one, and the features that moved along with it."""

    registry = registry or LLMRegistry()
    service = LLMRegistryService()
    configs, previous_id = registry.list()
    wanted = next((item for item in configs if item.id == config_id and item.enabled), None)
    if wanted is not None and service.picker_route_target(wanted.model, wanted.base_url) is None:
        raise NotSelectable(NOT_BINDABLE)
    configs, active_id = registry.select(config_id)
    selected = next((item for item in configs if item.id == active_id), None)
    if selected is not None and not service.bind_picker_routes(selected.model, selected.base_url):
        if previous_id and previous_id != active_id:
            try:
                registry.select(previous_id)
            except (ValueError, LookupError, RuntimeError):
                pass  # the previous entry is gone too; the refusal below still stands
        raise NotSelectable(NOT_BINDABLE)
    return configs, active_id, service.moved_routes


def select_stored_model(store_id: str) -> list[dict[str, str]]:
    """Select a model from Neo's own store; returns the features that moved along."""

    LLMRegistryService()  # lists a model that has only just arrived
    configs, _active = LLMRegistry().list()
    wanted = next(
        (item for item in configs
         if item.model == store_id and item.enabled and item.base_url == NATIVE_ENGINE_KEY),
        None,
    )
    if wanted is None:
        raise NotSelectable(NOT_BINDABLE)
    return select_model(wanted.id)[2]
