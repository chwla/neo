"""A question on the side: answered from the conversation, and never part of it.

It can be asked while the chat is still working on something else, and neither the question
nor the answer is written into the chat or kept anywhere: closing the little window is the
end of it. The AI is the chat's own and gets what the chat's next message would have given
it, word for word, so an AI on this computer has read most of it already.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.api.routes import chat as chats
from app.core import shutdown
from app.db.session import SessionLocal
from app.models.chat import Chat
from app.services.disclosure.labels import join, public
from app.services.llm import LLMMessage
from app.services.provider_runtime import streaming

router = APIRouter(prefix="/chats/{chat_id}/aside")

#: Enough for a few paragraphs: whoever wants more asks in the chat.
MOST_WORDS_BACK = 900
_LOOK_SECONDS = 0.3

_ON_THE_SIDE = (
    "(Asked on the side: this and your answer do not become part of the conversation, and "
    "whatever it is busy with goes on by itself. Answer only this question, in a few "
    "sentences, from the conversation above and from what you know. You cannot look anything "
    "up or do anything here, so do not say that you will; if that is needed, say to ask it in "
    "the chat.)"
)

_STILL_BUSY = "(The answer to this is still being written.)"


class Asked(BaseModel):
    question: str = Field(max_length=8_000)
    answer: str = Field(max_length=20_000)


class Aside(BaseModel):
    question: str = Field(max_length=8_000)
    #: What was asked in the same little window before.
    earlier: list[Asked] = Field(default_factory=list, max_length=12)
    timezone: str | None = Field(default=None, max_length=80)

    @field_validator("question")
    @classmethod
    def says_something(cls, question: str) -> str:
        if not question.strip():
            raise ValueError("Write the question first.")
        return question.strip()


def _messages(chat_id: int, payload: Aside) -> tuple[list[LLMMessage], str]:
    items, route = chats.next_prompts(chat_id, effort="low", timezone=payload.timezone)
    conversation = [message for message in items[0].messages if message.content.strip()]
    asked = public("user_input:current_chat_turn")
    # An answer given here before came out of this conversation, and is as private as it is.
    came_from = join(asked, *(message.source_label for message in conversation[1:]))
    if conversation[-1].role == "user":
        # Two messages in a row reach an AI as one, and it would do what the first one asks.
        conversation.append(
            LLMMessage(role="assistant", content=_STILL_BUSY, source_label=asked)
        )
    for before in payload.earlier:
        conversation.append(LLMMessage(role="user", content=before.question, source_label=asked))
        conversation.append(
            LLMMessage(role="assistant", content=before.answer, source_label=came_from)
        )
    conversation.append(LLMMessage(
        role="user", content=f"{payload.question}\n\n{_ON_THE_SIDE}", source_label=asked,
    ))
    return conversation, route


@router.post("")
async def ask(chat_id: int, payload: Aside, http: Request) -> StreamingResponse:
    def ready() -> tuple[list[LLMMessage], str, list[str]]:
        db = SessionLocal()
        try:
            if db.get(Chat, chat_id) is None:
                raise HTTPException(status_code=404, detail="Chat not found")
            said = chats._said_before(db, chat_id)
        finally:
            db.close()
        return *_messages(chat_id, payload), said

    messages, route, said = await asyncio.to_thread(ready)
    stops = streaming.StopScope()

    def answer() -> Iterator[dict[str, Any]]:
        streaming.enter_scope(stops)
        client = chats._llm_client(route_name=route, effort="low")
        for event in client.chat_stream(messages, temperature=0.2, num_predict=MOST_WORDS_BACK):
            if event.get("type") == "chunk":
                yield {"type": "chunk", "content": event["content"]}
            elif event.get("type") == "done":
                yield {"type": "done", "cut": event.get("finish_reason") == "length",
                       "model": event.get("model")}

    texts = [payload.question, *said]
    for before in payload.earlier:
        texts += (before.question, before.answer)
    steps = chats._in_conversation(answer, *texts)

    def step() -> dict[str, Any] | None:
        try:
            return next(steps, None)
        except streaming.StreamStopped:
            return None
        except Exception as exc:  # noqa: BLE001 - said in the little window, like in the chat
            if stops.stopped:
                return None
            return {"type": "error", "detail": chats._chat_failure(exc)[2]}

    async def nobody_listens() -> None:
        # Of its own: once the page is gone nothing asks for the next line any more, and an
        # AI on this computer would go on answering somebody who has closed the window.
        while not (shutdown.requested() or await http.is_disconnected()):
            await asyncio.sleep(_LOOK_SECONDS)
        stops.stop()

    async def events() -> AsyncIterator[bytes]:
        sentry = asyncio.create_task(nobody_listens())
        try:
            while (event := await asyncio.to_thread(step)) is not None:
                yield (json.dumps(event) + "\n").encode()
                if event["type"] == "error":
                    return
        finally:
            sentry.cancel()
            stops.stop()

    return StreamingResponse(events(), media_type="application/x-ndjson")
