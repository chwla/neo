"""Bring in old chats: the file ChatGPT or Claude gave the person, read on this computer."""

from __future__ import annotations

import asyncio
import contextvars
import json
import shutil
import tempfile
from collections.abc import Iterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.services import old_chats

router = APIRouter(prefix="/old-chats")
#: What the computer keeps free while the file is looked through.
_LEAVE_FREE = 1024 * 1024 * 1024


@router.post("")
async def bring_in(request: Request) -> StreamingResponse:
    # Unnamed and gone when it is closed: the only other copy is the one the person has.
    file = tempfile.TemporaryFile()  # noqa: SIM115 - closed when the last chat is in
    try:
        size = int(request.headers.get("content-length") or 0)
        if shutil.disk_usage(tempfile.gettempdir()).free < size + _LEAVE_FREE:
            raise HTTPException(status_code=507, detail=(
                "There is not enough free space on this computer to look through this file. "
                "Unpack it yourself and choose the conversations.json in it: that is much smaller."
            ))
        async for piece in request.stream():
            await asyncio.to_thread(file.write, piece)
        steps = old_chats.bring_in(file)
        # The first answer is waited for, so that a file that holds no chats is refused as one.
        first = await asyncio.to_thread(next, steps)
    except old_chats.NotOldChats as exc:
        file.close()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        file.close()
        raise

    # Each piece of a streamed answer is made in a context of its own; the profile whose
    # chats these become is the one that asked.
    context = contextvars.copy_context()

    def events() -> Iterator[bytes]:
        event = first
        try:
            while event is not None:
                yield (json.dumps(event) + "\n").encode()
                event = context.run(next, steps, None)
        except old_chats.NotOldChats as exc:
            yield (json.dumps({"type": "error", "detail": str(exc)}) + "\n").encode()
        finally:
            context.run(steps.close)
            file.close()

    return StreamingResponse(events(), media_type="application/x-ndjson")
