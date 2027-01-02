from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.services.llm import LLMConfig, LLMRegistry
from app.services.llm_registry.engines import engine_traits, runs_on_this_machine
from app.services.llm_registry.features import effects_of_choosing, ollama_answers
from app.services.llm_registry.privacy import note_told, to_ask_about
from app.services.llm_registry.selection import NOT_BINDABLE, NotSelectable, select_model
from app.services.llm_registry.service import NATIVE_PROVIDER_ID, LLMRegistryService
from app.services.llm_registry.types import check_key_env_name
from app.services.local_models import faster

router = APIRouter(prefix="/llms", tags=["llms"])


class LLMListResponse(BaseModel):
    active_id: str
    llms: list[dict[str, object]]
    #: Other features a selection moved to a new model along with chat.
    moved_routes: list[dict[str, str]] = Field(default_factory=list)


class ActiveLLMRequest(BaseModel):
    id: str = Field(min_length=1)
    #: The person was told where this model's provider is, and agreed.
    told: bool = False


class LLMTestResponse(BaseModel):
    id: str
    available: bool
    model_available: bool


def _registry() -> LLMRegistry:
    return LLMRegistry()


def _listed(configs: list[LLMConfig]) -> list[dict[str, object]]:
    """The picker's entries, with where each one runs.

    With the built-in engine on, Ollama is optional, so its models are only ``available``
    while it answers. Without it nothing is asked and every entry stays as it was.
    """

    native, answers, rows = get_settings().native_runtime_enabled, {}, []
    names = {
        model["model_name"]: model.get("display_name")
        for model in LLMRegistryService(initialize=False).list_models(NATIVE_PROVIDER_ID)
    } if any(engine_traits(item.provider).managed for item in configs) else {}
    for item in configs:
        provider = {"provider_type": item.provider, "base_url": item.base_url}
        here = runs_on_this_machine(provider, {"model_name": item.model})
        available = True
        if native and here and not engine_traits(provider).managed:
            if item.base_url not in answers:
                answers[item.base_url] = ollama_answers(item.base_url)
            available = answers[item.base_url]
        rows.append({
            **item.public_dict(), "on_this_computer": here, "available": available,
            "title": names.get(item.model) if engine_traits(provider).managed else None,
        })
    return rows


@router.get("", response_model=LLMListResponse)
def list_llms() -> LLMListResponse:
    # The chat picker is the one LLM endpoint normal use always hits, so initialise the
    # registry here too. Otherwise a profile only discovers its Ollama models once someone
    # opens Settings, and a newly pulled model stays invisible in chat. Both the stored
    # marker and the in-process guard keep this to a single attempt per provider.
    LLMRegistryService()
    configs, active_id = _registry().list()
    return LLMListResponse(active_id=active_id, llms=_listed(configs))


@router.get("/faster")
def faster_llm() -> dict[str, str | None]:
    """A clearly smaller AI that is on this computer already; nothing is downloaded for it."""

    configs, active_id = _registry().list()
    return {"id": faster.than(active_id, _listed(configs), configs) if active_id else None}


@router.put("/{config_id}", response_model=LLMListResponse)
def upsert_llm(config_id: str, request: LLMConfig) -> LLMListResponse:
    if request.id != config_id:
        raise HTTPException(status_code=400, detail="Configuration id must match the URL")
    # Checked here rather than on LLMConfig, which also loads existing config files.
    try:
        check_key_env_name(request.api_key_env)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    registry = _registry()
    try:
        registry.upsert(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    LLMRegistryService().ensure_defaults()
    # ensure_defaults imports the entry into the model registry, which can store it under
    # another id, so answer with the list as it is now rather than as upsert left it.
    configs, active_id = registry.list()
    return LLMListResponse(active_id=active_id, llms=_listed(configs))


@router.put("/active/select", response_model=LLMListResponse)
def select_active_llm(request: ActiveLLMRequest) -> LLMListResponse:
    """Make a picker entry the active model, or refuse without changing anything."""

    try:
        configs, active_id, moved = select_model(request.id, _registry())
    except NotSelectable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, LookupError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    chosen = next(item for item in configs if item.id == active_id)
    target = LLMRegistryService().picker_route_target(chosen.model, chosen.base_url)
    if request.told and target:
        note_told(*target)
    return LLMListResponse(
        active_id=active_id,
        llms=_listed(configs),
        moved_routes=moved,
    )


@router.get("/{config_id}/effects")
def choosing_effects(config_id: str) -> dict:
    """What making this the chat model would change for other features. Changes nothing.

    ``ask`` is where its provider is, when the person has not agreed to send things there."""

    configs, _active = _registry().list()
    wanted = next((item for item in configs if item.id == config_id and item.enabled), None)
    effects = effects_of_choosing(wanted.model, wanted.base_url) if wanted else None
    if effects is None:
        raise HTTPException(status_code=404, detail=NOT_BINDABLE)
    target = LLMRegistryService().picker_route_target(wanted.model, wanted.base_url)
    return {"effects": effects, "ask": to_ask_about(*target) if target else None}


@router.post("/{config_id}/test", response_model=LLMTestResponse)
def test_llm(config_id: str) -> LLMTestResponse:
    # The configuration named, at its own endpoint. get_llm_client routes by purpose
    # and ignores the id, so it reported the chat route's health for any configuration,
    # even one pointing at a server that is not there or one that does not exist.
    try:
        client = _registry().client(config_id)
    except (ValueError, LookupError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    available = client.is_available()
    return LLMTestResponse(
        id=config_id,
        available=available,
        model_available=available and client.model_is_installed(),
    )


@router.delete("/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_llm(config_id: str) -> Response:
    registry = _registry()
    try:
        registry.delete(config_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
