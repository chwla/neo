"""This profile's performance preference: Auto, Light or Full.

Thin like ``appearance.py``: ``ProfileSessionMiddleware`` gates every ``/api``
path and binds the request to the signed-in profile. The answer carries the
choice and what a model's tier resolved to, so Settings can say what Auto
decided and why without a second request.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import performance

router = APIRouter(prefix="/performance", tags=["performance"])


class PerformanceUpdate(BaseModel):
    mode: Literal["auto", "light", "full"]


Route = Literal["chat", "research"]


def _engine(name: Route) -> tuple[str | None, str | None, str]:
    try:
        from app.services.provider_runtime.router import select

        route = select(name)
    except Exception:  # noqa: BLE001 - no configured model still has a preference
        return None, None, "none"
    provider = route.get("provider_record") or {}
    record = route.get("model_record") or {}
    return (
        str(provider.get("base_url") or "") or None,
        str(record.get("model_name") or "") or None,
        str(provider.get("provider_type") or "none"),
    )


def _state(route: Route = "chat") -> dict:
    base_url, model, provider_type = _engine(route)
    mode = performance.performance_mode()
    if provider_type == "none":
        inference = {"tier": "light" if mode == "light" else "full", "reason": "no_model",
                     "mode": mode, "model": None}
    else:
        inference = performance.status(base_url, model, provider_type)
    return {"mode": mode, "modes": list(performance.MODES), "inference": inference}


@router.get("")
def read_performance(route: Route = "chat") -> dict:
    """``route`` names whose model the tier is resolved for: Research may run a
    different model from chat, and its depth default follows its own."""

    return _state(route)


@router.put("")
def update_performance(update: PerformanceUpdate) -> dict:
    try:
        performance.set_performance_mode(update.mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _state()
