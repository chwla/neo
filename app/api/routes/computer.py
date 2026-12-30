"""Using the person's computer: the switch, what the system allows, and Stop."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.routes.accounts import session_for
from app.services.computer import lend, service
from app.services.computer.client import ComputerError

router = APIRouter(prefix="/computer", tags=["computer"])


def _at_this_computer(request: Request) -> None:
    """The switch is for whoever sits at the computer, with an account that is signed in."""

    if session_for(request) is None:
        raise HTTPException(status_code=401, detail="Sign in to change this.")
    _from_this_computer(request)


def _from_this_computer(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1", "testclient"}:
        raise HTTPException(
            status_code=403, detail="This can only be changed on the computer Neo runs on."
        )


def _state() -> dict[str, Any]:
    reason, on = service.unsupported(), service.enabled()
    state: dict[str, Any] = {
        "supported": not reason, "reason": reason, "enabled": on, "system": service.driver_name(),
        "control": False, "pictures": False,
    }
    if on:
        # Only with the switch on: asking starts the helper.
        try:
            state |= service.COMPUTER.permissions()
        except ComputerError as exc:
            state["reason"] = str(exc)
    return state


@router.get("")
def read_state() -> dict[str, Any]:
    return _state()


class Switch(BaseModel):
    enabled: bool


@router.post("/enable")
def enable(payload: Switch, request: Request) -> dict[str, Any]:
    _at_this_computer(request)
    if payload.enabled and (reason := service.unsupported()):
        raise HTTPException(status_code=409, detail=reason)
    service.set_enabled(payload.enabled)
    return _state()


class Lent(BaseModel):
    #: Empty asks which tools there are.
    tool: str = Field(default="", max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.post("/lent")
def lent(payload: Lent, request: Request) -> dict[str, Any]:
    """A step of Claude Code or Codex, sent by the bridge Neo started for its run."""

    _from_this_computer(request)
    if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        raise HTTPException(status_code=403, detail="Not for web pages.")
    answer = lend.answer(request.headers.get("x-neo-ticket", ""), payload.tool, payload.arguments)
    if answer is None:
        raise HTTPException(status_code=403, detail="This run has ended.")
    return answer


class Ask(BaseModel):
    what: Literal["control", "pictures"] = "control"


@router.post("/ask")
def ask(payload: Ask, request: Request) -> dict[str, Any]:
    """Let the system show its own question. Only the person can answer it."""

    _at_this_computer(request)
    if not service.enabled():
        raise HTTPException(status_code=409, detail=service.NOT_ON)
    try:
        service.COMPUTER.ask_permission(payload.what)
    except ComputerError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return _state()
