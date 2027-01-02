"""One list of everything that is going on, for whoever left it running and comes back."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.api.routes.accounts import session_for
from app.services import running

router = APIRouter(prefix="/running")


@router.get("")
def read_running(request: Request) -> dict[str, list[dict[str, Any]]]:
    if session_for(request) is None:
        raise HTTPException(status_code=401, detail="Choose a profile to continue.")
    return running.everything()
