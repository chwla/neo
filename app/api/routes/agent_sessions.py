"""HTTP surface for agent sessions."""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.copy_errors import refusal
from app.api.routes.accounts import signed_in
from app.core import shutdown
from app.services.agent_core import events as event_types
from app.services.agent_core.copy_files import CopyError
from app.services.agent_core.service import (
    AgentCoreConflict,
    AgentCoreService,
    AgentCoreValidationError,
    ApprovalDecision,
    DeliverRequest,
    MessageCreate,
    SessionCreate,
    SessionUpdate,
)
from app.services.agent_core.types import TERMINAL_STATUSES
from app.services.agent_core.workspace import WorkspaceError

router = APIRouter(prefix="/agent-sessions", tags=["agent-sessions"])
_LOG = logging.getLogger(__name__)

#: How long a stream waits for new events before closing. The client reconnects
#: with its last sequence number, so a close is cheap and keeps a stalled
#: connection from holding a worker thread forever.
STREAM_IDLE_TIMEOUT = 90.0
POLL_INTERVAL = 0.25


def _service() -> AgentCoreService:
    return AgentCoreService()


def _raise(exc: Exception):
    if isinstance(exc, CopyError):
        raise refusal(exc) from exc
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, AgentCoreConflict):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, AgentCoreValidationError | WorkspaceError | ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # "This external executor cannot run, and here is what to fix" is the
    # caller's problem to act on, not a server fault.
    from app.services.external_agents.types import ExternalAgentError

    if isinstance(exc, ExternalAgentError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    raise exc


@router.post("", status_code=201)
def create_session(payload: SessionCreate, request: Request) -> dict:
    signed_in(request)
    from app.services.agent_core import copies
    from app.services.repos.store import get_repo

    if copies.of_chat(payload.chat_id):
        raise HTTPException(400, "Start this task from the chat with the copy.")

    if payload.repo_id and not get_repo(payload.repo_id):
        raise HTTPException(400, "That folder is not available.")
    # An external run is checked before the row is written, the same way the
    # chat composer's turns are and through the same preflight. Without this a
    # session created here would be admitted, handed a worker, and only then
    # discover that the CLI is signed out -- a failure the caller could have
    # been told about synchronously.
    from app.services.external_agents.preflight import preflight

    try:
        preflight(
            payload.executor, handoff=None, repo_id=payload.repo_id, mode=payload.mode or "normal"
        )
    except Exception as exc:
        _raise(exc)
    try:
        return {"session": _service().create(payload).model_dump()}
    except Exception as exc:
        _raise(exc)


@router.get("")
def list_sessions(limit: int = Query(default=25, ge=1, le=100), task_id: str | None = None):
    sessions = _service().list(limit=limit, task_id=task_id)
    return {"sessions": [item.model_dump() for item in sessions]}


@router.get("/{session_id}")
def read_session(session_id: str):
    try:
        return _service().detail(session_id)
    except Exception as exc:
        _raise(exc)


@router.get("/{session_id}/events")
def stream_events(session_id: str, after: int = Query(default=0, ge=0)):
    """Tail the durable event log as newline-delimited JSON.

    Streaming and resumption come from the same mechanism: the log is
    append-only with a monotonic sequence, so a browser that reloads reconnects
    with the last sequence it saw and misses nothing. This is what replaces the
    old 1 Hz poll of the entire run object.
    """

    service = _service()
    try:
        service.get(session_id)
    except Exception as exc:
        _raise(exc)

    def generate():
        cursor = after
        idle_since = time.monotonic()
        while True:
            if shutdown.requested():
                yield shutdown.SHUTDOWN_LINE
                return
            batch = service.events(session_id, after=cursor)
            for event in batch:
                cursor = event["seq"]
                yield json.dumps(event, default=str) + "\n"
                if event["type"] in event_types.TERMINAL_EVENTS:
                    return
            if batch:
                idle_since = time.monotonic()
            else:
                session = service.get(session_id)
                if session.status in TERMINAL_STATUSES:
                    return
                if time.monotonic() - idle_since > STREAM_IDLE_TIMEOUT:
                    yield json.dumps({"type": "idle", "seq": cursor}) + "\n"
                    return
                shutdown.wait(POLL_INTERVAL)
                yield shutdown.NOTHING_YET

    return StreamingResponse(generate(), media_type="application/x-ndjson")


@router.post("/{session_id}/messages")
def add_message(session_id: str, payload: MessageCreate):
    try:
        return {"session": _service().add_message(session_id, payload).model_dump()}
    except Exception as exc:
        _raise(exc)


@router.post("/{session_id}/approvals/{approval_id}")
def decide_approval(session_id: str, approval_id: str, payload: ApprovalDecision):
    try:
        return {"session": _service().decide(session_id, approval_id, payload).model_dump()}
    except Exception as exc:
        _raise(exc)


@router.post("/{session_id}/cancel")
def cancel_session(session_id: str, request: Request):
    try:
        cancelled = _service().cancel(session_id)
    except Exception as exc:
        _raise(exc)
    # An agent turn holds a concurrency slot like any other, so stopping one has
    # to release it here. Imported inside the call because the chat router owns
    # admission and importing it at module scope would tie these two together for
    # one function.
    from app.api.routes.accounts import session_for
    from app.api.routes.chat import _pump_turn_queue

    profile = session_for(request)
    if profile is not None:
        try:
            _pump_turn_queue(profile)
        except Exception:
            _LOG.exception("Draining the turn queue failed after cancelling %s", session_id)
    return {"session": cancelled.model_dump()}


@router.patch("/{session_id}")
def update_session(session_id: str, payload: SessionUpdate):
    try:
        return {"session": _service().set_mode(session_id, payload).model_dump()}
    except Exception as exc:
        _raise(exc)


@router.post("/{session_id}/undo")
def undo(session_id: str, request: Request) -> dict:
    """Put the user's folder back the way this run found it."""

    signed_in(request)
    try:
        return _service().undo(session_id)
    except Exception as exc:
        _raise(exc)


@router.post("/{session_id}/deliver")
def deliver(session_id: str, payload: DeliverRequest, request: Request) -> dict:
    signed_in(request)
    try:
        return _service().deliver(session_id, payload)
    except Exception as exc:
        _raise(exc)


@router.post("/{session_id}/scoped-delivery/preview")
def preview_scoped_delivery(session_id: str, request: Request):
    from app.api.routes.external_agents import _disclosure_profile, _require_disclosure_csrf
    from app.services.disclosure import scoped_delivery

    profile_id = _disclosure_profile(request)
    _require_disclosure_csrf(request, profile_id)
    try:
        return scoped_delivery.preview(profile_id, session_id)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{session_id}/scoped-delivery/{review_id}/apply")
def apply_scoped_delivery(session_id: str, review_id: str, request: Request):
    from app.api.routes.external_agents import _disclosure_profile, _require_disclosure_csrf
    from app.services.disclosure import scoped_delivery

    profile_id = _disclosure_profile(request)
    _require_disclosure_csrf(request, profile_id)
    try:
        return scoped_delivery.approve_and_apply(profile_id, session_id, review_id)
    except CopyError as exc:
        raise refusal(exc) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{session_id}/export")
def export(session_id: str, target: str = Query(default="note", pattern="^(note|tasks)$")):
    try:
        return _service().export(session_id, target)
    except Exception as exc:
        _raise(exc)
