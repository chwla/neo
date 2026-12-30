"""Messages written ahead: queue them, change them, or bring them in right away.

A chat answers one thing at a time. A message sent while it works waits here, on the server,
and goes out by itself when the turn before it has ended well: through the very same functions
as a message sent by hand, so everything a turn does is the same for it.

After a turn that was stopped or failed the list is held. The next message was written for a
world in which that turn had worked, so the person says whether it still stands.
"""

from __future__ import annotations

import logging
import sqlite3
from threading import RLock

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.routes import chat as chats
from app.api.routes.accounts import session_for
from app.core import shutdown
from app.db.session import SessionLocal
from app.models.chat import ChatGeneration
from app.repositories.app_store import AppStore
from app.services import chat_events, waiting
from app.services.agent_core import events as agent_events
from app.services.agent_core import store as agent_store
from app.services.agent_core import worker as agent_worker
from app.services.agent_core.service import MAX_OBJECTIVE, AgentCoreService
from app.services.agent_core.types import EXTERNAL_EXECUTORS
from app.services.profile_accounts import active_profile

router = APIRouter(prefix="/chats/{chat_id}/waiting")
_LOG = logging.getLogger("neo.chat.waiting")

#: One at a time looks which chat may go on, so that two turns ending together cannot both
#: send the same message. Always taken before ``chat._ADMISSION_LOCK``, never after it.
_SENDING = RLock()

_WHY_HELD = {"cancelled": "stopped", "failed": "failed", "interrupted": "interrupted"}


class WaitingMessage(BaseModel):
    id: str
    prompt: str
    mode: str | None = None
    executor: str | None = None
    image_ids: list[str] = Field(default_factory=list)
    file_ids: list[str] = Field(default_factory=list)
    #: Neo's own run reads it before its next step.
    next_step: bool = False
    problem: str | None = None


class WaitingList(BaseModel):
    messages: list[WaitingMessage]
    #: Why nothing goes out by itself just now: stopped, failed or interrupted.
    held: str | None = None


class WaitingWords(BaseModel):
    prompt: str = Field(min_length=1)


class WaitingOrder(BaseModel):
    ids: list[str] = Field(max_length=waiting.MOST)


# --- when a chat goes on ----------------------------------------------------------------


def _held(chat_id: int) -> str | None:
    last = waiting.last_turn(chat_id)
    if last is None or waiting.goes_on_after(chat_id) == last[0]:
        return None
    return _WHY_HELD.get(last[1])


def _still_letting_go(chat_id: int) -> bool:
    """Whether a turn of this chat is over but its worker has not put everything away.

    A stopped reply is saved by its worker a moment after the stop. A message sent before
    that would stand above the reply it follows.
    """

    db = SessionLocal()
    try:
        recent = {
            row.id for row in db.query(ChatGeneration.id)
            .filter(ChatGeneration.chat_id == chat_id)
            .order_by(ChatGeneration.created_at.desc()).limit(3)
        }
    finally:
        db.close()
    with chats._GENERATION_THREADS_LOCK:
        if recent & set(chats._GENERATION_THREADS):
            return True
    return any(
        agent_worker.is_active(str(run["id"]))
        for run in agent_store.sessions_for_chat(chat_id)[-3:]
    )


def _may_go_on(chat_id: int) -> bool:
    return not (
        chat_events.has_active_turn(chat_id)
        or _held(chat_id)
        or waiting.works_in(chat_id)
        or _still_letting_go(chat_id)
    )


def send_waiting(profile: dict, *, patient: bool = True) -> None:
    """Start the next message of every chat that has one and is free.

    ``patient`` is False for whoever only looks by: a page that polls does not stand in line
    behind a turn being started.
    """

    if not waiting.chats() or shutdown.requested():
        return
    if not _SENDING.acquire(blocking=patient):
        return
    try:
        for chat_id in waiting.chats():
            if _may_go_on(chat_id):
                _send_first(profile, chat_id)
    finally:
        _SENDING.release()


def _send_first(profile: dict, chat_id: int) -> None:
    queue = waiting.in_chat(chat_id)
    if not queue or queue[0].problem:
        return
    first = queue[0]
    db = SessionLocal()
    try:
        store = AppStore(db)
        chat = store.get_chat(chat_id)
        # Put away by the person: it does not come back by itself.
        if chat is None or chat.archived:
            return
        try:
            _start(profile, store, chat, first)
        except HTTPException as exc:
            if exc.status_code == 409:  # somebody was faster; its turn comes after theirs
                return
            _could_not(first, str(exc.detail))
            return
        except Exception:
            _LOG.exception("A waiting message could not be sent in chat %s", chat_id)
            _could_not(first, "This could not be sent. Try again, or change it.")
            return
    finally:
        db.close()
    waiting.remove(first.id)
    announce(chat_id, sent=True)


def _start(profile: dict, store: AppStore, chat, first: waiting.Waiting) -> None:
    # The same id if Neo was closed right here, so the turn is found and not started twice.
    payload = chats.ChatSendRequest(
        **{**first.message, "client_request_id": _request_id(first.id)}
    )
    if payload.mode == "agent":
        chats._start_agent_turn(store, chat, payload)
    else:
        chats._start_chat_generation(profile, store, chat.id, payload)


def _request_id(identifier: str) -> str:
    return f"waiting-{identifier}"[:80]


def _could_not(message: waiting.Waiting, why: str) -> None:
    waiting.note_problem(message.id, why)
    announce(message.chat_id)


def announce(chat_id: int, *, sent: bool = False) -> None:
    """Tell every open window that the list is another one. Never what it says."""

    chat_events.append(chat_id, agent_events.WAITING_CHANGED, {"sent": sent})


def _after_a_run() -> None:
    """A run of an agent let go of its chat: what waits there, or for its place, goes on."""

    profile = active_profile()
    if profile is not None:
        chats._pump_turn_queue(profile)


agent_worker.when_done(_after_a_run)


# --- what the person does with the list ---------------------------------------------------


def _shown(chat_id: int) -> WaitingList:
    queue = waiting.in_chat(chat_id)
    if not queue:
        return WaitingList(messages=[])
    going = {
        str(run["id"]) for run in agent_store.sessions_for_chat(chat_id)
        if run["status"] in agent_store.ACTIVE_STATUSES
    }
    return WaitingList(
        messages=[
            WaitingMessage(
                id=one.id, prompt=one.prompt, mode=one.message.get("mode"),
                executor=one.message.get("executor"),
                image_ids=one.message.get("image_ids") or [],
                file_ids=one.message.get("file_ids") or [],
                next_step=one.into_session in going, problem=one.problem,
            )
            for one in queue
        ],
        held=_held(chat_id),
    )


def _profile(request: Request) -> dict:
    profile = session_for(request)
    if profile is None:
        raise HTTPException(status_code=401, detail="Choose a profile to continue.")
    return profile


def _mine(chat_id: int, waiting_id: str) -> waiting.Waiting:
    found = waiting.find(waiting_id)
    if found is None or found.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="That message is not waiting any more.")
    return found


@router.get("", response_model=WaitingList)
def list_waiting(chat_id: int, store: chats.StoreDependency) -> WaitingList:
    chats._get_required_chat(store, chat_id)
    return _shown(chat_id)


@router.post("", response_model=WaitingList)
def add_waiting(
    chat_id: int, payload: chats.ChatSendRequest, request: Request, store: chats.StoreDependency
) -> WaitingList:
    """Write a message ahead. It goes out at once when the chat has just become free."""

    profile = _profile(request)
    chat = chats._get_required_chat(store, chat_id)
    chats._restore_if_archived(store, chat)
    store.db.commit()
    if payload.mode == "agent":
        # Said now, while the person is here, and not when its turn comes.
        chats._refuse_unusable_executor(chat, payload)
        if len(payload.prompt.strip()) > MAX_OBJECTIVE:
            raise HTTPException(status_code=400, detail=chats.TOO_LONG_FOR_A_TASK)
    key = payload.client_request_id
    if key and _went_out(store, key):
        return _shown(chat_id)
    message = payload.model_dump(exclude={"client_request_id"}, exclude_none=True)
    try:
        waiting.add(chat_id, {**message, "prompt": payload.prompt.strip()}, key=key)
    except waiting.TooMany as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=404, detail="Chat not found") from exc
    announce(chat_id)
    chats._pump_turn_queue(profile)
    return _shown(chat_id)


def _went_out(store: AppStore, key: str) -> bool:
    """Whether a message sent twice by a shaky connection is already on its way."""

    sent = _request_id(key)
    return (
        chats._generation_for_client_request(store, sent) is not None
        or agent_store.get_session_by_request(sent) is not None
    )


@router.patch("/{waiting_id}", response_model=WaitingList)
def change_waiting(
    chat_id: int, waiting_id: str, payload: WaitingWords, request: Request
) -> WaitingList:
    profile = _profile(request)
    if not payload.prompt.strip():
        raise HTTPException(status_code=422, detail="Message content is required")
    with _SENDING:  # not while it is being sent with the old words
        _mine(chat_id, waiting_id)
        waiting.change(waiting_id, payload.prompt.strip())
    announce(chat_id)
    chats._pump_turn_queue(profile)
    return _shown(chat_id)


@router.delete("/{waiting_id}", response_model=WaitingList)
def remove_waiting(chat_id: int, waiting_id: str, request: Request) -> WaitingList:
    profile = _profile(request)
    with _SENDING:
        _mine(chat_id, waiting_id)
        waiting.remove(waiting_id)
    announce(chat_id)
    chats._pump_turn_queue(profile)  # the one behind it may have been held up by this one
    return _shown(chat_id)


@router.post("/order", response_model=WaitingList)
def order_waiting(chat_id: int, payload: WaitingOrder, request: Request) -> WaitingList:
    _profile(request)
    with _SENDING:
        waiting.reorder(chat_id, payload.ids)
    announce(chat_id)
    return _shown(chat_id)


@router.post("/go", response_model=WaitingList)
def go_on(chat_id: int, request: Request) -> WaitingList:
    """Send what is waiting although the turn before it did not end well."""

    profile = _profile(request)
    _let_on(chat_id)
    chats._pump_turn_queue(profile)
    return _shown(chat_id)


def _let_on(chat_id: int) -> None:
    last = waiting.last_turn(chat_id)
    if last is not None:
        waiting.go_on(chat_id, last[0])


@router.post("/{waiting_id}/now", response_model=WaitingList)
def bring_in_now(
    chat_id: int, waiting_id: str, request: Request, store: chats.StoreDependency
) -> WaitingList:
    """Steer: this message is for what is being done right now.

    Neo's own agent reads it before its next step and goes on. A reply that is being written
    and the other engines take nothing in between, so they are stopped and go on with it: the
    reply keeps what it had written, an engine its own conversation and its work so far.
    """

    profile = _profile(request)
    message = _mine(chat_id, waiting_id)
    run = next(
        (run for run in agent_store.sessions_for_chat(chat_id)
         if run["status"] in agent_store.ACTIVE_STATUSES), None,
    )
    if run is not None and run["executor"] not in EXTERNAL_EXECUTORS:
        # It stays in the list until the run has read it: one that ends first leaves it here,
        # and it goes out as the next message.
        waiting.hand_to(message.id, str(run["id"]))
        announce(chat_id)
        chats._pump_turn_queue(profile)
        return _shown(chat_id)

    with _SENDING:
        waiting.note_problem(message.id, None)
        waiting.reorder(chat_id, [message.id])
        _let_on(chat_id)
    if run is not None:
        AgentCoreService().cancel(str(run["id"]))
    else:
        going = store.db.query(ChatGeneration).filter(
            ChatGeneration.chat_id == chat_id, ChatGeneration.status.in_(("queued", "running")),
        ).first()
        if going is not None:
            chats._stop_generation(profile, store, going)
    announce(chat_id)
    chats._pump_turn_queue(profile)
    return _shown(chat_id)


__all__ = ["announce", "router", "send_waiting"]
