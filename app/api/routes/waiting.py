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
import time
from threading import RLock
from typing import Literal
from weakref import WeakValueDictionary

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.copy_errors import copy_errors
from app.api.routes import chat as chats
from app.api.routes.accounts import session_for
from app.core import shutdown
from app.db.session import SessionLocal
from app.models.chat import ChatGeneration
from app.repositories.app_store import AppStore
from app.services import chat_events, waiting
from app.services.agent_core import copies
from app.services.agent_core import events as agent_events
from app.services.agent_core import store as agent_store
from app.services.agent_core import worker as agent_worker
from app.services.agent_core.service import MAX_OBJECTIVE, AgentCoreService
from app.services.agent_core.types import EXTERNAL_EXECUTORS
from app.services.external_agents import auto, detect, usage
from app.services.profile_accounts import active_profile
from app.services.repos import store as repos_store

router = APIRouter(prefix="/chats/{chat_id}/waiting")
_LOG = logging.getLogger("neo.chat.waiting")

# Preflight can run a command. Only this chat's edits must wait for its send.
_SENDING: WeakValueDictionary = WeakValueDictionary()
_LOCK = RLock()


def _sending(chat_id: int) -> RLock:
    with _LOCK:
        return _SENDING.setdefault((chats._slot_profile(), chat_id), RLock())


#: The vendor's clock and this one are not the same to the second.
_AFTER_THE_RESET = 60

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
    #: The time it goes out, in epoch seconds, for one that waits for a plan.
    after: float | None = None


class UsedUp(BaseModel):
    """The plan that ran out under the last task."""

    name: str
    #: When it has room again, in epoch seconds.
    at: float
    #: Whether another plan of the person's could go on now.
    another: bool


class WaitingList(BaseModel):
    messages: list[WaitingMessage]
    #: Why nothing goes out by itself just now: stopped, failed or interrupted.
    held: str | None = None
    used_up: UsedUp | None = None


class CarryOn(BaseModel):
    chat_copy: str | None = None
    folder_choice: Literal["copy", "same"] | None = None
    #: With another plan right away, instead of the same one once it has room.
    now: bool = False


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


def _ran_out(chat_id: int) -> tuple[dict, UsedUp] | None:
    """The last task of a chat, if the plan that did it was used up in the middle."""

    last = waiting.last_turn(chat_id)
    if last is None or last[1] != "failed" or any(m.after for m in waiting.in_chat(chat_id)):
        return None
    run = agent_store.get_session(last[0])
    if run is None or run["executor"] not in EXTERNAL_EXECUTORS or not run.get("repo_id"):
        return None
    if not auto.used_up(f"{run.get('error') or ''}\n{run.get('summary') or ''}"):
        return None
    who = auto.worked_last(run)
    if ((run.get("external_meta") or {}).get(who) or {}).get("scoped_workspace"):
        return None  # its work stands in a folder of its own, where the next task would not see it
    at = usage.free_again(who)
    if at is None:
        return None
    others = [one for one in auto.choices(mode=run["mode"]) if one.executor != who]
    return run, UsedUp(name=detect.SPECS[who].name, at=at, another=bool(others))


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
    for chat_id in waiting.chats():
        sending = _sending(chat_id)
        if not sending.acquire(blocking=patient):
            continue
        try:
            if _may_go_on(chat_id):
                _send_first(profile, chat_id)
        finally:
            sending.release()


def _send_first(profile: dict, chat_id: int) -> None:
    now = time.time()
    # One that waits for its time holds up nobody behind it.
    queue = [one for one in waiting.in_chat(chat_id) if one.after <= now]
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
            if isinstance(exc.detail, dict):
                temporary = exc.detail.get("code") in {"busy", "working", "folder_busy"}
                if temporary and not exc.detail.get("choices"):
                    return
                _could_not(first, exc.detail["message"])
            elif exc.status_code != 409:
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
    message = {key: value for key, value in first.message.items() if key != waiting.AFTER}
    payload = chats.ChatSendRequest(**{**message, "client_request_id": _request_id(first.id)})
    with copy_errors():
        copies.check_copy(chat.id, payload.chat_copy)
    if payload.mode == "agent":
        chats._start_agent_turn(store, chat, payload, waiting=True)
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
    ran_out = _ran_out(chat_id)
    used_up = ran_out[1] if ran_out else None
    if not queue:
        return WaitingList(messages=[], used_up=used_up)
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
                after=one.after or None,
            )
            for one in queue
        ],
        held=_held(chat_id),
        used_up=used_up,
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
    with copy_errors():
        copies.check_copy(chat_id, payload.chat_copy)
    key = payload.client_request_id
    if key and _went_out(store, key):
        return _shown(chat_id)
    if payload.mode == "agent":
        # Said now, while the person is here, and not when its turn comes.
        choice = chats._folder_choice(chat, payload)
        if choice:
            payload.folder_choice = choice
        if choice == "copy" and payload.chat_copy is None:
            payload.chat_copy = (copies.of_chat(chat_id) or {}).get("id")
        chats._refuse_unusable_executor(chat, payload, check_git=choice != "copy")
        if len(payload.prompt.strip()) > MAX_OBJECTIVE:
            raise HTTPException(status_code=400, detail=chats.TOO_LONG_FOR_A_TASK)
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
    with _sending(chat_id):  # not while it is being sent with the old words
        _mine(chat_id, waiting_id)
        waiting.change(waiting_id, payload.prompt.strip())
    announce(chat_id)
    chats._pump_turn_queue(profile)
    return _shown(chat_id)


@router.delete("/{waiting_id}", response_model=WaitingList)
def remove_waiting(chat_id: int, waiting_id: str, request: Request) -> WaitingList:
    profile = _profile(request)
    with _sending(chat_id):
        _mine(chat_id, waiting_id)
        waiting.remove(waiting_id)
    announce(chat_id)
    chats._pump_turn_queue(profile)  # the one behind it may have been held up by this one
    return _shown(chat_id)


@router.post("/order", response_model=WaitingList)
def order_waiting(chat_id: int, payload: WaitingOrder, request: Request) -> WaitingList:
    _profile(request)
    with _sending(chat_id):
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


@router.post("/carry-on", response_model=WaitingList)
def carry_on(
    chat_id: int, payload: CarryOn, request: Request, store: chats.StoreDependency
) -> WaitingList:
    """Go on with a task whose plan ran out: once it has room again, or now with another."""

    profile = _profile(request)
    chat = chats._get_required_chat(store, chat_id)
    store.db.commit()
    with _sending(chat_id):
        found = _ran_out(chat_id)
        if found is None:
            raise HTTPException(status_code=409, detail="There is nothing to carry on here.")
        run, plan = found
        repo_id = run["repo_id"]
        repo = repos_store.get_repo(repo_id, include_deleted=True, include_copy=True)
        owned = copies.of_chat(chat_id)
        from_copy = repo and repo["access"] == repos_store.COPY
        if from_copy and (not owned or owned["id"] != repo_id):
            raise HTTPException(
                409, "The copy this task worked in is gone. Send a new message to go on."
            )
        with copy_errors():
            copies.check_copy(chat_id, payload.chat_copy)
        if not from_copy and owned:
            raise HTTPException(409, "Leave the copy to carry on in the original folder.")
        message = {
            "prompt": "Carry on where you stopped.", "mode": "agent",
            "agent_mode": run["mode"], "repo_id": owned["folder_repo_id"] if from_copy else repo_id,
        }
        if from_copy:
            message["chat_copy"] = repo_id
        choice = chats._folder_choice(
            chat, chats.ChatSendRequest(**message, folder_choice=payload.folder_choice)
        )
        if choice:
            message["folder_choice"] = choice
        if payload.now:
            message |= {"prompt": f"Carry on where {plan.name} stopped.", "executor": auto.AUTO}
        else:
            who = auto.worked_last(run)
            message |= {"executor": who, waiting.AFTER: plan.at + _AFTER_THE_RESET}
        waiting.reorder(chat_id, [waiting.add(chat_id, message)])
        _let_on(chat_id)
    announce(chat_id)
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
    with copy_errors():
        try:
            copies.check_copy(chat_id, message.message.get("chat_copy"))
        except copies.CopyError as exc:
            _could_not(message, str(exc))
            raise
    run = next(
        (run for run in agent_store.sessions_for_chat(chat_id)
         if run["status"] in agent_store.ACTIVE_STATUSES), None,
    )
    owned = copies.of_chat(chat_id)
    needs_copy = message.message.get("folder_choice") == "copy" and not owned
    meant = message.message.get("repo_id") if message.message.get("mode") == "agent" else None
    in_the_copy = bool(owned and run and run["repo_id"] == owned["id"])
    at_work = owned["folder_repo_id"] if in_the_copy else run and run["repo_id"]
    if meant and at_work and meant != at_work:
        raise HTTPException(
            409, "This message is for another folder than the task that is running, so it waits."
        )
    if in_the_copy and message.message.get("folder_choice") == "same":
        raise HTTPException(
            409, "This message is for the folder itself. The task that is running works in a copy, "
            "so it waits."
        )
    if run is not None and run["executor"] not in EXTERNAL_EXECUTORS and not needs_copy:
        # It stays in the list until the run has read it: one that ends first leaves it here,
        # and it goes out as the next message.
        waiting.hand_to(message.id, str(run["id"]))
        announce(chat_id)
        chats._pump_turn_queue(profile)
        return _shown(chat_id)

    with _sending(chat_id):
        waiting.at_once(message.id)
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
