from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.services.llm import LLMConfig, LLMRegistry
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.types import check_key_env_name

router = APIRouter(prefix="/llms", tags=["llms"])


class LLMListResponse(BaseModel):
    active_id: str
    llms: list[dict[str, object]]
    #: Other features a selection moved to a new model along with chat.
    moved_routes: list[dict[str, str]] = Field(default_factory=list)


class ActiveLLMRequest(BaseModel):
    id: str = Field(min_length=1)


class LLMTestResponse(BaseModel):
    id: str
    available: bool
    model_available: bool


def _registry() -> LLMRegistry:
    return LLMRegistry()


@router.get("", response_model=LLMListResponse)
def list_llms() -> LLMListResponse:
    # The chat picker is the one LLM endpoint normal use always hits, so initialise the
    # registry here too. Otherwise a profile only discovers its Ollama models once someone
    # opens Settings, and a newly pulled model stays invisible in chat. Both the stored
    # marker and the in-process guard keep this to a single attempt per provider.
    LLMRegistryService()
    configs, active_id = _registry().list()
    return LLMListResponse(active_id=active_id, llms=[item.public_dict() for item in configs])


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
    return LLMListResponse(active_id=active_id, llms=[item.public_dict() for item in configs])


#: Why a picker entry cannot be selected: generation resolves its model through the
#: registry, and this entry has no enabled model there to answer with.
_NOT_BINDABLE = (
    "This model cannot answer chat: it is missing or turned off in the model settings. "
    "Turn it on there, or choose another model."
)


@router.put("/active/select", response_model=LLMListResponse)
def select_active_llm(request: ActiveLLMRequest) -> LLMListResponse:
    """Make a picker entry the active model, or refuse without changing anything.

    The picker and the registry routes are separate stores. Selecting an entry the
    routes cannot point at used to succeed anyway, so the picker named one model while
    another answered. It is now refused before anything is written, and undone if the
    registry changed between that check and the binding.
    """

    registry = _registry()
    service = LLMRegistryService()
    configs, previous_id = registry.list()
    wanted = next((item for item in configs if item.id == request.id and item.enabled), None)
    if wanted is not None and service.picker_route_target(wanted.model, wanted.base_url) is None:
        raise HTTPException(status_code=409, detail=_NOT_BINDABLE)
    try:
        configs, active_id = registry.select(request.id)
    except (ValueError, LookupError, RuntimeError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    selected = next((item for item in configs if item.id == active_id), None)
    if selected is not None and not service.bind_picker_routes(selected.model, selected.base_url):
        if previous_id and previous_id != active_id:
            try:
                registry.select(previous_id)
            except (ValueError, LookupError, RuntimeError):
                pass  # the previous entry is gone too; the refusal below still stands
        raise HTTPException(status_code=409, detail=_NOT_BINDABLE)
    return LLMListResponse(
        active_id=active_id,
        llms=[item.public_dict() for item in configs],
        moved_routes=service.moved_routes,
    )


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
