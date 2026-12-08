from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Response, status

from app.services.llm_registry import store
from app.services.llm_registry.features import feature_status
from app.services.llm_registry.health import check_health
from app.services.llm_registry.privacy import overview
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.types import (
    HealthRequest,
    HostedFallbackRequest,
    ModelCreate,
    ModelUpdate,
    ProviderCreate,
    ProviderUpdate,
    RouteUpdate,
)

router = APIRouter(prefix="/llm", tags=["llm-registry"])


def _service() -> LLMRegistryService:
    return LLMRegistryService()


def _raise(exc: Exception) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/features")
def list_features() -> dict:
    """Which model each AI feature uses, where it runs and whether it can work now."""

    return {"features": feature_status()}


@router.get("/privacy")
def privacy() -> dict:
    """What each AI feature uses, and what can leave this computer. Contacts nobody."""

    return overview()


@router.get("/providers")
def list_providers() -> dict:
    items = _service().list_providers()
    return {"providers": items, "total": len(items)}


@router.post("/providers", status_code=status.HTTP_201_CREATED)
def create_provider(request: ProviderCreate) -> dict:
    try:
        return {"provider": _service().create_provider(request)}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.patch("/providers/{provider_id}")
def update_provider(provider_id: str, request: ProviderUpdate) -> dict:
    try:
        return {"provider": _service().update_provider(provider_id, request)}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_provider(provider_id: str) -> Response:
    try:
        _service().delete_provider(provider_id)
    except (ValueError, LookupError) as exc:
        _raise(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/providers/{provider_id}/discover")
def discover_provider_models(provider_id: str) -> dict:
    """Register any model the provider already serves that the registry is missing."""
    try:
        return _service().discover_provider_models(provider_id)
    except ConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.get("/models")
def list_models(provider_id: str | None = None) -> dict:
    items = _service().list_models(provider_id)
    return {"models": items, "total": len(items)}


@router.post("/models", status_code=status.HTTP_201_CREATED)
def create_model(request: ModelCreate) -> dict:
    try:
        return {"model": _service().create_model(request)}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.patch("/models/{model_id}")
def update_model(model_id: str, request: ModelUpdate) -> dict:
    try:
        return {"model": _service().update_model(model_id, request)}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.delete("/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model(model_id: str) -> Response:
    try:
        _service().delete_model(model_id)
    except (ValueError, LookupError) as exc:
        _raise(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _shown(service: LLMRegistryService, route: dict) -> dict:
    return {**route, "hosted_fallback": service.hosted_fallback(route)}


@router.get("/routes")
def list_routes() -> dict:
    service = _service()
    items = [_shown(service, route) for route in service.list_routes()]
    return {"routes": items, "total": len(items)}


@router.patch("/routes/{route_name}")
def update_route(route_name: str, request: RouteUpdate) -> dict:
    service = _service()
    try:
        return {"route": _shown(service, service.update_route(route_name, request))}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.put("/routes/{route_name}/hosted-fallback")
def allow_hosted_fallback(route_name: str, request: HostedFallbackRequest) -> dict:
    """Allow a feature's hosted fallback to be used, or stop allowing it.

    ``choose`` also makes the named model the fallback: the one the person was shown."""

    service = _service()
    try:
        route = service.allow_hosted_fallback(route_name, **request.model_dump())
        return {"route": _shown(service, route)}
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.post("/health")
def provider_health(request: HealthRequest) -> dict:
    try:
        return check_health(**request.model_dump())
    except (ValueError, LookupError) as exc:
        _raise(exc)


@router.get("/usage")
def usage(
    route_name: str | None = None,
    provider_id: str | None = None,
    call_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    items, total = store.list_calls(
        route_name=route_name,
        provider_id=provider_id,
        status=call_status,
        limit=limit,
        offset=offset,
    )
    return {"calls": items, "total": total}
