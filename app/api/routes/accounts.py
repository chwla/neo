"""Local profile picker, password check, and guest-session endpoints."""

from __future__ import annotations

import secrets
from threading import Lock

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.copy_errors import copy_errors
from app.core.config import get_base_settings
from app.services import pages
from app.services.notes import keys as note_keys
from app.services.profile_accounts import (
    MIN_PASSWORD_LENGTH,
    authenticate,
    create_guest,
    create_profile,
    create_profile_session,
    delete_guest,
    delete_profile,
    list_profiles,
    profile_database,
    profile_for_session,
    revoke_profile_session,
    revoke_profile_sessions,
    update_profile_account,
)

router = APIRouter(prefix="/account-profiles", tags=["account profiles"])
SESSION_COOKIE = "neo_profile_session"
CSRF_COOKIE = "neo_csrf"
PERSISTENT_SESSION_MAX_AGE = 60 * 60 * 24 * 365 * 5
MAX_PASSWORD_CHARS = 256
_sessions: dict[str, dict] = {}
_session_lock = Lock()


class ProfileCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=48)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)
    avatar_data: str | None = Field(default=None, max_length=3_000_000)


class UnlockRequest(BaseModel):
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_CHARS)


class DeleteProfileRequest(UnlockRequest):
    """Password confirmation for irreversible local account deletion."""

    discard: str | None = None


class ProfileUpdateRequest(BaseModel):
    """Partial update of the signed-in account. Omitted fields are left unchanged."""

    username: str | None = Field(default=None, max_length=48)
    avatar_data: str | None = Field(default=None, max_length=3_000_000)
    clear_avatar: bool = False
    # The same ceiling as unlock: a password accepted at sign-in that cannot be
    # given here could never be changed.
    current_password: str | None = Field(default=None, max_length=MAX_PASSWORD_CHARS)
    new_password: str | None = Field(default=None, max_length=MAX_PASSWORD_CHARS)


def cookie_secure() -> bool:
    """Whether cookies carry ``Secure``: on behind an HTTPS reverse proxy, off on loopback.

    Off by default because a local install is plain HTTP on 127.0.0.1, where a
    ``Secure`` cookie would never be sent back and nobody could sign in.
    """

    return bool(get_base_settings().cookie_secure)


def session_for(request: Request) -> dict | None:
    if hasattr(request.state, "neo_profile_session"):
        return request.state.neo_profile_session
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    session = session_of(token)
    # Reused only within this request. Every new request still checks durable
    # revocation and sees profile updates immediately.
    request.state.neo_profile_session = session
    return session


def session_of(token: str) -> dict | None:
    with _session_lock:
        guest = _sessions.get(token)
    return guest if guest is not None else profile_for_session(token)


def signed_in(request: Request) -> None:
    if session_for(request) is None:
        raise HTTPException(status_code=401, detail="Sign in to change this.")


def is_at_this_computer(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1", "testclient"}


def at_this_computer(request: Request) -> None:
    """For whoever sits at the computer, with an account that is signed in."""

    signed_in(request)
    from_this_computer(request)


def from_this_computer(request: Request) -> None:
    if not is_at_this_computer(request):
        raise HTTPException(
            status_code=403, detail="This can only be changed on the computer Neo runs on."
        )


def _give_csrf(response: Response, profile: dict) -> None:
    csrf = secrets.token_urlsafe(32)
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=None if profile.get("is_guest") else PERSISTENT_SESSION_MAX_AGE,
        httponly=False,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def _give_session(response: Response, profile: dict, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=None if profile.get("is_guest") else PERSISTENT_SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=cookie_secure(),
        path="/",
    )


def share_session(response: Response, token: str) -> bool:
    """Neo's own small window opens with the session the browser has (``services/desk.py``)."""

    profile = session_of(token)
    if profile is None:
        return False
    _give_csrf(response, profile)
    _give_session(response, profile, token)
    return True


def _start_session(request: Request, response: Response, profile: dict) -> None:
    if profile.get("is_guest"):
        token = secrets.token_urlsafe(32)
        with _session_lock:
            _sessions[token] = profile
    else:
        token = create_profile_session(profile)
    _give_csrf(response, profile)
    _give_session(response, profile, token)
    _guest_leaves(request)  # last: until here it may fail, and then the guest stays


def _guest_leaves(request: Request) -> None:
    """Another window still showed the choice of profiles. What is opened there takes the place
    of the guest, whom nobody can get back to: what was being fetched for them ends too."""

    with _session_lock:
        guest = _sessions.pop(request.cookies.get(SESSION_COOKIE) or "", None)
    if guest is not None and guest.get("is_guest"):
        pages.revoke(guest["id"])
        delete_guest(guest["id"])


def _end_sessions_for_profile(profile_id: str) -> None:
    with _session_lock:
        for token, profile in list(_sessions.items()):
            if profile.get("id") == profile_id:
                _sessions.pop(token, None)
    revoke_profile_sessions(profile_id)
    pages.revoke(profile_id)


@router.get("")
def profiles() -> dict:
    return {"profiles": list_profiles(), "guest_available": True}


@router.post("", status_code=201)
def register_profile(
    payload: ProfileCreateRequest, request: Request, response: Response
) -> dict:
    profile = create_profile(payload.username, payload.password, payload.avatar_data)
    _start_session(request, response, profile)
    return {"profile": profile}


@router.post("/guest")
def start_guest(request: Request, response: Response) -> dict:
    profile = create_guest()
    _start_session(request, response, profile)
    return {"profile": profile}


@router.post("/{profile_id}/unlock")
def unlock_profile(
    profile_id: str, payload: UnlockRequest, request: Request, response: Response
) -> dict:
    profile = authenticate(profile_id, payload.password)
    _start_session(request, response, profile)
    return {"profile": profile}


@router.delete("/{profile_id}", status_code=204)
def remove_profile(
    profile_id: str,
    payload: DeleteProfileRequest,
    request: Request,
    response: Response,
) -> Response:
    with copy_errors():
        delete_profile(profile_id, payload.password, discard=payload.discard)
    _end_sessions_for_profile(profile_id)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    response.status_code = 204
    return response


@router.patch("/me")
def update_current_profile(
    payload: ProfileUpdateRequest, request: Request, response: Response
) -> dict:
    """Edit the signed-in account. Scoped to the session so one profile cannot edit another."""
    profile = session_for(request)
    if profile is None:
        raise HTTPException(status_code=401, detail="authenticated_profile_required")
    if profile.get("is_guest"):
        raise HTTPException(
            status_code=400, detail="Guest sessions cannot be edited. Create a profile first."
        )

    # Locked notes' keys follow the password in three crash-safe steps
    # (services/notes/keys.py): a pending wrap under the new password, then the
    # password itself, then the pending wrap made current.
    staged: list[str] = []
    if payload.new_password is not None:
        authenticate(profile["id"], payload.current_password or "")
        if len(payload.new_password) < MIN_PASSWORD_LENGTH:
            raise HTTPException(
                status_code=422,
                detail="Password cannot be empty.",
            )
        with profile_database(profile["id"]):
            staged = note_keys.stage_password_change(payload.current_password, payload.new_password)
    try:
        updated = update_profile_account(
            profile["id"],
            username=payload.username,
            avatar_data=payload.avatar_data,
            clear_avatar=payload.clear_avatar,
            current_password=payload.current_password,
            new_password=payload.new_password,
        )
    except BaseException:
        with profile_database(profile["id"]):
            note_keys.discard_pending(staged)
        raise
    with profile_database(profile["id"]):
        note_keys.promote_pending(staged)

    if payload.new_password is not None:
        # A password change signs every other device out; this one keeps working.
        revoke_profile_sessions(profile["id"])
        pages.revoke(profile["id"])
        token = create_profile_session(updated)
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=PERSISTENT_SESSION_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=cookie_secure(),
            path="/",
        )
        response.set_cookie(
            CSRF_COOKIE,
            secrets.token_urlsafe(32),
            max_age=PERSISTENT_SESSION_MAX_AGE,
            httponly=False,
            samesite="lax",
            secure=cookie_secure(),
            path="/",
        )
    return {"profile": updated}


@router.get("/session/current")
def current_session(request: Request) -> dict:
    profile = session_for(request)
    if profile is None:
        raise HTTPException(status_code=401, detail="Choose a profile to continue.")
    return {"profile": profile}


@router.post("/session/end", status_code=204)
def end_session(request: Request, response: Response) -> Response:
    token = request.cookies.get(SESSION_COOKIE)
    profile = session_for(request)
    if token:
        with _session_lock:
            guest = _sessions.pop(token, None)
        if guest is None:
            revoke_profile_session(token)
    if profile:
        pages.revoke(profile["id"])
    if profile and profile.get("is_guest"):
        delete_guest(profile["id"])
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    response.status_code = 204
    return response
