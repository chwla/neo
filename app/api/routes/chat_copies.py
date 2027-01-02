"""A folder copy belongs to a chat, never to a client-supplied repository id."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.copy_errors import copy_errors
from app.api.routes import chat as chats
from app.api.routes.accounts import signed_in
from app.models import Chat
from app.services import waiting
from app.services.agent_core import copies, delivery
from app.services.profile_accounts import active_profile

router = APIRouter(prefix="/chats/{chat_id}/copy")


class Prepare(BaseModel):
    chat_copy: str | None = None
    folder_choice: Literal["copy", "same"] | None = None


class Bring(BaseModel):
    seen: str
    leave_out: list[str] = Field(default_factory=list)


class Undo(BaseModel):
    bring_id: str


class Combine(BaseModel):
    seen: str
    paths: list[str] = Field(min_length=1)


class Leave(BaseModel):
    discard: str | None = None


def _chat(chat_id: int, request: Request, store: chats.StoreDependency) -> Chat:
    signed_in(request)
    chat = chats._get_required_chat(store, chat_id)
    store.db.commit()
    return chat


CurrentChat = Annotated[Chat, Depends(_chat)]


@router.get("/status")
@router.get("")
def status(chat: CurrentChat, store: chats.StoreDependency) -> dict | None:
    with copy_errors():
        if not copies.of_chat(chat.id):
            return None
        working = chats._active_turn_in_chat(store, chat.id)
        shown = copies.status(chat.id, working=working)
        if shown is not None:
            shown["working"] = working
        return shown


@router.post("/prepare")
def prepare(chat: CurrentChat, store: chats.StoreDependency, payload: Prepare) -> dict:
    """A private preview includes the copy's exact notice and list of omissions."""

    with chats._only_one_starting(store, chat.id), copy_errors():
        task = chats.ChatSendRequest(prompt="Preview", mode="agent", **payload.model_dump())
        choice = chats._folder_choice(chat, task)
        if choice == "copy":
            if waiting.works_in(chat.id):
                raise HTTPException(409, "Wait for the workflow to finish before making a copy.")
            copies.start(chat.id, chat.repo_id)
        return {"folder_choice": choice}


@router.post("/start")
def start(chat: CurrentChat, store: chats.StoreDependency) -> dict | None:
    with chats._only_one_starting(store, chat.id), copy_errors():
        if waiting.works_in(chat.id):
            raise HTTPException(409, "Wait for the workflow to finish before making a copy.")
        copies.start(chat.id, chat.repo_id)
        return status(chat, store)


@router.get("/changes")
def changes(chat: CurrentChat) -> dict:
    with copy_errors():
        files = copies.as_file_changes(chat.id)
        plan = delivery.DeliveryPlan("", "", mode="copy", changes=files)
        return {"patch": delivery.build_patch(plan)}


@router.get("/review")
def review(chat: CurrentChat) -> dict:
    with copy_errors():
        return copies.review(chat.id)


@contextmanager
def _retry_waiting() -> Iterator[None]:
    from app.api.routes.waiting import send_waiting

    try:
        yield
    finally:
        try:
            if profile := active_profile():
                send_waiting(profile, patient=False)
        except Exception:
            logging.getLogger(__name__).exception("copy_waiting_failed")


@router.post("/bring")
def bring(chat: CurrentChat, payload: Bring) -> dict:
    with _retry_waiting(), copy_errors(review_chat=chat.id):
        return copies.bring(chat.id, seen=payload.seen, leave_out=payload.leave_out)


@router.get("/undo")
def undo_choices(chat: CurrentChat) -> list[dict]:
    with copy_errors():
        return copies.undo_choices(chat.id)


@router.post("/undo")
def undo(chat: CurrentChat, payload: Undo) -> dict:
    with _retry_waiting(), copy_errors():
        return copies.undo(chat.id, payload.bring_id)


@router.post("/combine")
def combine(
    chat: CurrentChat, payload: Combine, store: chats.StoreDependency
) -> chats.ChatGenerationStartResponse:
    from app.api.routes import waiting as waiting_routes
    from app.services.agent_core import store as agent_store
    from app.services.agent_core.service import MAX_OBJECTIVE

    # Each file can appear twice in the task, including the saved earlier version.
    if 200 + sum(2 * len(path) + 80 for path in set(payload.paths)) > MAX_OBJECTIVE:
        raise HTTPException(400, "There are too many files to combine in one task.")
    with (
        _retry_waiting(),
        waiting_routes._sending(chat.id),
        chats._only_one_starting(store, chat.id),
    ):
        owned = copies.of_chat(chat.id)
        if not owned:
            raise HTTPException(409, "This chat has no copy.")
        key = agent_store.new_id()
        request_id = waiting_routes._request_id(key)
        task = chats.ChatSendRequest(
            prompt="Combine the changes.", mode="agent", client_request_id=request_id,
        )
        chats._refuse_unusable_executor(chat, task.model_copy(update={"repo_id": owned["id"]}))
        try:
            with copy_errors(review_chat=chat.id):
                result = copies.combine(chat.id, payload.paths, seen=payload.seen, key=key)
                chat_copy = copies.for_task(chat.id)
                copies.check_copy(chat.id, owned["id"])
            started = chats._write_agent_turn(
                store, chat, task, result["text"], apps=False, chat_copy=chat_copy,
            )
        except Exception:
            if message := waiting.find(key):
                if agent_store.get_session_by_request(request_id):
                    waiting.remove(key)
                    waiting_routes.announce(chat.id, sent=True)
                else:
                    waiting_routes._could_not(message, "Neo could not start this task. Try again.")
            raise
        with copy_errors():
            waiting.remove(key)
        return started


@router.post("/leave")
def leave(chat: CurrentChat, store: chats.StoreDependency, payload: Leave | None = None) -> dict:
    with _retry_waiting(), chats._only_one_starting(store, chat.id), copy_errors():
        copies.leave([chat.id], discard=payload.discard if payload else None)
    return {"left": True}
