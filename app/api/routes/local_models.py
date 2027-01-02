"""HTTP surface for local model setup.

Thin by design: parse, validate, hand off. Every decision lives in the service.

Nothing here does authentication. ProfileSessionMiddleware in app/main.py gates every
/api path centrally, which is what stops a new router shipping unprotected by omission
-- and it matters here, because a scan describes the user's own computer and an
unauthenticated one would report it to anybody who asked.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.services.local_models import catalog, installer
from app.services.local_models.service import LocalModelsService
from app.services.local_models.types import GOALS

router = APIRouter(prefix="/local-models", tags=["local-models"])


def _service() -> LocalModelsService:
    return LocalModelsService()


class InstallRequest(BaseModel):
    model_id: str = Field(min_length=1, max_length=240)


class CancelRequest(InstallRequest):
    #: The one on the screen. A page from before an update knows only its model.
    attempt: str | None = Field(default=None, max_length=64)


class FollowRequest(BaseModel):
    attempt: str = Field(min_length=1, max_length=64)


@router.get("/goals")
def goals() -> dict:
    """The choices the wizard offers, in the wording it offers them."""

    return _service().goals()


@router.get("/scan")
def scan(
    fresh: bool = Query(False, description="Look again instead of using the cached scan."),
) -> dict:
    return _service().machine(fresh=fresh)


#: Repeat the parameter for several goals: ``?goal=chat&goal=coding``.
_GOAL_QUERY = Query(["chat"], description=f"One or more of: {', '.join(GOALS)}.")


@router.get("/recommendations")
def recommendations(
    goal: list[str] = _GOAL_QUERY,
    limit: int = Query(40, ge=1, le=200),
    include_unfit: bool = Query(True, description="Keep models that do not fit, with a reason."),
    fresh: bool = Query(False),
) -> dict:
    try:
        return _service().recommendations(
            goals=goal, limit=limit, include_unfit=include_unfit, fresh=fresh
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/installed")
def installed() -> dict:
    return _service().installed()


@router.get("/models/{model_id:path}")
def model(model_id: str, goal: list[str] = _GOAL_QUERY) -> dict:
    try:
        return _service().model(model_id, goals=goal)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/install")
def install(request: InstallRequest) -> StreamingResponse:
    """Download a model and switch to it, reporting progress as it goes.

    Newline-delimited JSON rather than a single response: the download is measured in
    gigabytes, and a request that returns nothing for ten minutes reads as a hung
    screen. Matches the streaming convention used by the chat and agent routes.

    The download belongs to Neo, not to this answer: it goes on when the page is closed,
    and asking for the same model again joins it.
    """

    row = catalog.get_model(request.model_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"No model called '{request.model_id}'.")

    try:
        under_way = installer.begin(row)
    except installer.AlreadyInstalling as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return _told(under_way.watch(), under_way.attempt)


def _told(events: Iterable[dict], attempt: str) -> StreamingResponse:
    lines = ((json.dumps({**event, "attempt": attempt}) + "\n").encode() for event in events)
    return StreamingResponse(lines, media_type="application/x-ndjson")


@router.post("/install/follow")
def follow_install(request: FollowRequest) -> StreamingResponse:
    """What becomes of one attempt. Starts nothing: it may have been cancelled meanwhile."""

    known = installer.attempt(request.attempt)
    over = {"type": "cancelled", "message": "This download is over."}
    return _told(known.watch() if known is not None else [over], request.attempt)


@router.get("/install")
def install_under_way() -> dict:
    """What a page that was away can join: the model on its way, or how it ended."""

    known = installer.current()
    if known is None:
        return {"model_id": None}
    if not known.running:
        known.told = True
    return {
        "model_id": known.model_id, "attempt": known.attempt, "running": known.running,
        "event": known.now(),
    }


@router.post("/install/cancel")
def cancel_install(request: CancelRequest) -> dict:
    """Stop an in-progress download: closing the page does not. ``false`` where there is none,
    or where the model is here and being set up already."""

    return {"cancelled": installer.cancel(request.model_id, request.attempt)}
