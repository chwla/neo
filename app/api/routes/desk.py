"""Neo's icon, the shortcut for its small window, and quitting Neo from its page."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.routes.accounts import (
    SESSION_COOKIE,
    at_this_computer,
    from_this_computer,
    is_at_this_computer,
    session_for,
    session_of,
    share_session,
)
from app.services import desk, whose
from app.services.profile_accounts import profile_database

router = APIRouter(prefix="/desk", tags=["desk"])


@router.get("")
def read_state() -> dict[str, Any]:
    return desk.state(look=True)


def _here(request: Request) -> None:
    """Which session the small window shares: the one last seen in a browser on this computer."""

    token, session = request.cookies.get(SESSION_COOKIE, ""), session_for(request)
    if not desk.DESK.there or not session or not _is_the_same_person(request):
        return
    profile, guest = session["id"], bool(session.get("is_guest"))
    desk.DESK.here(
        token, still=lambda: session_of(token) is not None,
        within=lambda: profile_database(profile, guest=guest),
    )


@router.post("/here")
def here(request: Request) -> dict[str, Any]:
    _here(request)
    return desk.state()


class Choices(BaseModel):
    #: Empty switches it off.
    shortcut: str | None = Field(default=None, max_length=40)
    takes_selection: bool | None = None


@router.patch("")
def change(payload: Choices, request: Request) -> dict[str, Any]:
    _the_same_person(request)
    try:
        desk.decide(keys=payload.shortcut, takes=payload.takes_selection)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _here(request)
    return desk.state(look=True)


@router.post("/taken")
def taken(request: Request) -> dict[str, str]:
    """The text that was selected when the person opened the small window."""

    _the_same_person(request)
    return desk.DESK.taken(request.cookies.get(SESSION_COOKIE, ""))


class Talk(BaseModel):
    chat_id: int | None = Field(default=None, ge=1)


@router.post("/talk")
def talk(payload: Talk, request: Request) -> dict[str, str]:
    """From the small window: the address that opens its chat in Neo, listening."""

    _the_same_person(request)
    ticket = desk.DESK.wants_to_talk(request.cookies.get(SESSION_COOKIE, ""))
    chat = f"chats/{payload.chat_id}" if payload.chat_id else ""
    return {"open": f"/{chat}?talk={ticket}"}


@router.post("/talk/{ticket}")
def may_talk(ticket: str, request: Request) -> dict[str, bool]:
    """From the page that was opened so: whether the person asked for it."""

    at_this_computer(request)
    return {"may": desk.DESK.may_talk(ticket, request.cookies.get(SESSION_COOKIE, ""))}


@router.post("/ask", status_code=202)
def ask(request: Request) -> dict[str, bool]:
    """``neo ask``: the small window for whoever can read the key in the data folder."""

    from_this_computer(request)
    if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        raise HTTPException(status_code=403, detail="Not for web pages.")
    given = request.headers.get("x-neo-desk", "")
    if not desk.DESK.key or not hmac.compare_digest(given.encode(), desk.DESK.key.encode()):
        raise HTTPException(status_code=403, detail="That is not the key.")
    desk.DESK.ask()
    return {"opening": True}


@router.post("/quit", status_code=202)
def quit_neo(request: Request) -> dict[str, bool]:
    _the_same_person(request)
    if not desk.DESK.there:
        raise HTTPException(status_code=409, detail="Neo was started in a terminal. Close that.")
    desk.DESK.tell(quit=True)
    return {"stopping": True}


def _is_the_same_person(request: Request) -> bool:
    """Another user of this computer can open Neo in a browser of theirs, and on Linux read the
    address of the small window. The icon, the window and what is selected are not theirs."""

    if not desk.DESK.there:
        return is_at_this_computer(request)  # there is nothing to have
    neo = request.scope.get("server")
    return is_at_this_computer(request) and bool(neo) and whose.is_mine(
        (request.client.host, request.client.port), (neo[0], neo[1])
    )


def _the_same_person(request: Request) -> None:
    at_this_computer(request)
    if not _is_the_same_person(request):
        raise HTTPException(status_code=403, detail="This is for the person who started Neo.")


@router.get("/enter/{ticket}")
def enter(ticket: str, request: Request) -> RedirectResponse:
    """The small window's way in. The address works once, for a minute."""

    answer = RedirectResponse("/?bar=1", status_code=303)
    may = _is_the_same_person(request)
    token = desk.DESK.session_for(ticket) if may else ""
    # A browser that shows Neo already keeps what it has: it is the same session.
    if token and request.cookies.get(SESSION_COOKIE) != token:
        share_session(answer, token)
    return answer
