"""Using the person's computer: the switch, what the system allows, and Stop."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.routes.accounts import session_for
from app.services.computer import activity, choices, lend, policy, service, wish
from app.services.computer.client import ComputerError

router = APIRouter(prefix="/computer", tags=["computer"])


def _signed_in(request: Request) -> None:
    if session_for(request) is None:
        raise HTTPException(status_code=401, detail="Sign in to change this.")


def _at_this_computer(request: Request) -> None:
    """The switch is for whoever sits at the computer, with an account that is signed in."""

    _signed_in(request)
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
        "control": False, "pictures": False, **choices.everything(),
        "blocked": service.blocked("") if on else "",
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


class Choices(BaseModel):
    online: bool | None = None
    plans: dict[str, bool] | None = None
    each_step: bool | None = None
    #: Read the words in a picture of a window that does not name its buttons.
    words: bool | None = None
    #: Days, or "chat" for as long as the chat is there.
    keep: int | Literal["chat"] | None = None
    #: 0 ends a pause.
    pause_minutes: int | None = Field(default=None, ge=0, le=24 * 60)


@router.patch("/choices")
def change_choices(payload: Choices, request: Request) -> dict[str, Any]:
    _at_this_computer(request)
    if unknown := set(payload.plans or {}) - set(choices.PLANS):
        raise HTTPException(status_code=422, detail=f"Neo knows no {sorted(unknown)[0]}.")
    try:
        choices.decide(
            online=payload.online, plans=payload.plans, each_step=payload.each_step,
            words=payload.words,
            keep_days=payload.keep if isinstance(payload.keep, int) else None,
            keep_with_chat=payload.keep == "chat",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload.pause_minutes is not None:
        choices.pause(payload.pause_minutes)
        if payload.pause_minutes:
            service.COMPUTER.stop()
    activity.tidy()
    return _state()


class Place(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    #: Empty: Neo asks again.
    rule: Literal["never", "always"] | None = None
    kind: Literal["app", "site"] | None = None


@router.put("/places")
def change_place(payload: Place, request: Request) -> dict[str, Any]:
    """A rule for one app or website."""

    _at_this_computer(request)
    name, app_id = choices.tidied(payload.name), ""
    known = {choices.plain(one) for one in wish.installed()}
    site = choices.site(name)
    kind = payload.kind or ("site" if site and choices.plain(name) not in known else "app")
    if kind == "site":
        if not site:
            raise HTTPException(status_code=422, detail="That is not the address of a website.")
        name, why = site, policy.closed_page(f"https://{site}")
    else:
        if payload.rule == "always" and (why := policy.closed_app(name)) and not choices.closed(
            name=name
        ):
            raise HTTPException(status_code=409, detail=why)
        if payload.rule and service.enabled():
            try:
                found = service.COMPUTER.app(name)
                name, app_id = found["name"], found.get("id") or ""
            except ComputerError as exc:
                if exc.kind == "gone":
                    raise HTTPException(status_code=404, detail=str(exc)) from exc
        why = policy.closed_app(name, app_id)
    if payload.rule == "always" and why and not choices.closed(name=name, app_id=app_id,
                                                              host=site):
        raise HTTPException(status_code=409, detail=why)
    try:
        choices.keep_rule(name, payload.rule, app_id=app_id, kind=kind)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _state()


@router.get("/apps")
def apps(request: Request) -> dict[str, list[str]]:
    """The apps on this computer, to choose one from."""

    _at_this_computer(request)
    names = {choices.tidied(name) for name in wish.installed()}
    return {"apps": sorted((name for name in names if not policy.closed_app(name)),
                           key=str.casefold)}


@router.get("/activity")
def what_was_done(
    request: Request, before: str = Query(default="", max_length=60),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    _signed_in(request)
    return activity.listed(limit, before)


@router.delete("/activity")
def delete_what_was_done(
    request: Request, task: str = Query(default="", max_length=60)
) -> dict[str, int]:
    """The steps of one task, or of all of them."""

    _signed_in(request)
    return {"deleted": activity.forget([task] if task else None)}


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
