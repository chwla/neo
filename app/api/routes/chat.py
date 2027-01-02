from __future__ import annotations

import contextlib
import functools
import json
import logging
import time
import uuid
from collections.abc import Iterator
from contextvars import copy_context
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock, RLock, Thread
from typing import Annotated, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import object_session

from app.api.copy_errors import copy_errors, refusal
from app.api.deps import get_store
from app.api.routes.accounts import session_for, signed_in
from app.core import shutdown
from app.core.config import active_profile_storage_dir, get_settings
from app.db.session import SessionLocal, empty_log
from app.models import Chat, ChatGeneration, ChatMessage, Project
from app.models.enums import ProjectStatus
from app.models.memory import MemoryRecord, MemorySource
from app.repositories.app_store import AppStore
from app.schemas.chat import ProjectRead
from app.services import answer_files, chat_events, chat_prefs, new_version, stay_awake
from app.services.agent_core import copies as folder_copies
from app.services.agent_core import events as agent_events
from app.services.agent_core import store as agent_store
from app.services.agent_core import worker as agent_worker
from app.services.agent_core.copy_files import CopyError
from app.services.agent_core.types import EXTERNAL_EXECUTORS, EngineChoice
from app.services.chat import NeoChatService
from app.services.disclosure.chat_rows import derived_metadata, joined_rows
from app.services.disclosure.labels import Label, public, to_json
from app.services.documents import chat as documents
from app.services.llm import (
    LLMClient,
    LLMMessage,
    LLMRegistry,
    ProviderUsagePersistenceError,
    get_llm_client,
)
from app.services.llm_registry.providers import ProviderConfigurationError
from app.services.memory import choices, copies
from app.services.memory.coding_app_extraction import would_need_a_yes
from app.services.memory.contracts import DetachMemorySourceCommand, TargetRevision
from app.services.memory.factory import build_memory_runtime, sensitive_reader
from app.services.memory.policy import turn_may_contain_memory
from app.services.memory_chat import answer_preferences, build_chat_memory_runtime
from app.services.profile_accounts import (
    active_profile,
    database_identity_for_profile,
    profile_database,
)
from app.services.provider_runtime import streaming
from app.services.provider_runtime.errors import (
    ContextTooLargeError,
    ProviderFailure,
    classify,
    user_message,
)
from app.services.repos import store as repos_store
from app.services.rules.resolver import RuleResolver
from app.services.rules.types import RuleResolveRequest
from app.services.skills import resolver as skills_resolver

router = APIRouter()
StoreDependency = Annotated[AppStore, Depends(get_store)]
PROCESS_WORKER_ID = str(uuid.uuid4())
GENERATION_LEASE_SECONDS = 120

#: How many loose chats one sidebar payload will carry. Not a cap on how many a
#: profile may keep -- nothing is archived for exceeding it. The sidebar scrolls,
#: so the list is as long as the history is, and this is only the point past
#: which sending more rows stops being useful to anyone and starts being a large
#: response nobody reads. Anything below the line is still reachable by search
#: and still opens by permalink.
SIDEBAR_CHAT_CEILING = 200
#: Generation id -> the profile storage it runs in. The concurrency cap is a
#: per-profile preference, so only the current profile's turns may count against
#: it; one shared set let one account's replies queue everyone else's.
_GENERATION_THREADS: dict[str, str] = {}
#: Generations the person stopped whose worker thread is still letting go. Alive
#: (profile deletion waits for them) but no longer holding a turn slot.
_RELEASED_GENERATIONS: set[str] = set()
#: Generations whose turn is over and whose worker is looking at the queue one last
#: time. They hold no turn slot, but that look reads the profile's database, so
#: profile deletion waits for them too.
_FINISHING_GENERATIONS: set[str] = set()
#: Generation id -> the stop scope its model streams run in, so Stop reaches a model
#: that is still reading the prompt and has sent nothing the worker could notice.
_GENERATION_STOPS: dict[str, streaming.StopScope] = {}
_GENERATION_THREADS_LOCK = Lock()


def _slot_profile() -> str:
    return active_profile_storage_dir.get() or ""


def _generation_slot_holders() -> set[str]:
    profile = _slot_profile()
    with _GENERATION_THREADS_LOCK:
        return {
            identifier
            for identifier, owner in _GENERATION_THREADS.items()
            if owner == profile and identifier not in _RELEASED_GENERATIONS
        }

#: Serialises the read-decide-write in ``create_chat``. Two clicks of New chat
#: land in two threadpool threads, and without this both can see no empty chat
#: and both insert one -- the exact duplicate the endpoint exists to avoid.
_CHAT_CREATION_LOCK = Lock()

#: Serialises "decide whether this turn may start, then start it". The decision
#: spans a database read and two in-process sets, and the row a spawned worker
#: will flip to ``running`` does not exist yet at spawn time -- so without this
#: two submissions landing together both see a free slot and both take it, and
#: two sends to one chat both see no active turn.
#:
#: Re-entrant because the admission path calls ``_recover_generation``, which
#: admits in turn; a plain lock would deadlock a thread against itself.
_ADMISSION_LOCK = RLock()
#: Chats whose next turn is being written down right now, as ``(profile storage, chat)``. It
#: takes several steps to start an agent, and until the last of them the database says that
#: the chat is free: two sends at the same instant would both have started.
_STARTING: set[tuple[str, int]] = set()
_GENERATION_LOG = logging.getLogger("neo.chat.generation")
#: Where a failed send records what actually went wrong. The response carries only
#: the safe sentence, so this is the only place the provider's own text survives.
_CHAT_LOG = logging.getLogger("neo.chat")


def _llm_client(
    config_id: str | None = None, route_name: str = "chat", *, effort: str = "low"
) -> LLMClient:
    try:
        return get_llm_client(config_id, route_name=route_name, disable_thinking=effort == "low")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


#: HTTP status per provider failure category. A provider that is simply not answering is
#: 503 rather than 502: nothing served the request, and the client may retry it as it is.
_FAILURE_STATUS = {
    "provider_unavailable": 503,
    "timeout": 504,
    "transient_network": 503,
    "rate_limited": 429,
    "auth_or_config": 502,
    "model_missing": 502,
    "unsupported_capability": 502,
    "incomplete_response": 502,
}
_FAILURE_HEADLINE = {
    "provider_unavailable": "Model unavailable",
    "timeout": "Model timed out",
    "transient_network": "Model unreachable",
    "rate_limited": "Rate limited",
    "auth_or_config": "Model not configured",
    "model_missing": "Model not downloaded",
    "unsupported_capability": "Model unsupported",
    "incomplete_response": "Reply cut off",
}


def _chat_failure(exc: Exception, config_id: str | None = None) -> tuple[int, str, str]:
    """Reduce any send failure to a status, a short headline, and one safe sentence.

    Nothing derived from the exception's own text is returned. A provider error carries
    the host, port and urllib3 frames that produced it, and every one of these three
    values is rendered verbatim by the UI, so the sentence is chosen from the failure's
    category instead. The exception itself goes to the log, where it belongs.
    """

    if isinstance(exc, ContextTooLargeError):
        # The message is simply bigger than the model can read. That is a limit the user
        # can act on, not an internal fault, so it must not read as one. The text is
        # Neo's own sentence about token counts, not the provider's.
        return 413, "Message too long", str(exc)
    if isinstance(exc, ProviderFailure):
        _CHAT_LOG.warning(
            "chat_provider_failure category=%s provider=%s detail=%s",
            exc.category,
            exc.provider or "unknown",
            exc.detail or str(exc),
        )
        return (
            _FAILURE_STATUS.get(exc.category, 502),
            _FAILURE_HEADLINE.get(exc.category, "Provider failed"),
            str(exc),
        )
    if isinstance(exc, (requests.RequestException, ProviderConfigurationError)):
        # A provider reached directly, outside the runtime client. Classify it the same
        # way so the user reads the same sentence either way.
        category = classify(exc)
        provider = _provider_type_for(config_id)
        _CHAT_LOG.warning(
            "chat_provider_failure category=%s provider=%s", category, provider, exc_info=exc
        )
        return (
            _FAILURE_STATUS.get(category, 502),
            _FAILURE_HEADLINE.get(category, "Provider failed"),
            user_message(category, provider),
        )
    if isinstance(exc, ProviderUsagePersistenceError):
        _CHAT_LOG.exception("chat_usage_persistence_failed")
        return (
            500,
            "Neo persistence failed",
            "Neo could not record this response. Try again.",
        )
    _CHAT_LOG.exception("chat_failed_unexpectedly")
    return 500, "Chat failed", "Neo could not finish this response. Try again."


def _provider_type_for(config_id: str | None) -> str:
    """The provider's type, for wording only, never its name, URL, or model.

    This runs on the failure path, so it must never raise on its own: an unknown or
    disabled configuration would otherwise mask the provider error being reported.
    """

    try:
        return LLMRegistry().get(config_id).provider
    except Exception:
        return ""


class ChatRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    project_id: int | None
    archived: bool
    pinned: bool = False
    #: What an agent turn in this chat runs against. The workspace and the
    #: permission mode belong to the conversation, not to one message.
    repo_id: str | None = None
    agent_mode: str = "normal"
    agent_definition_id: str | None = None
    disabled_tools: list[str] = Field(default_factory=list)
    #: ``{slug: bool}`` for skills this chat has an opinion about. Absent slugs
    #: follow the skill's own default; the panel resolves the two.
    skill_overrides: dict[str, bool] = Field(default_factory=dict)
    effort: str = "low"
    executor: str = "neo"
    #: ``{executor: model}`` and ``{executor: effort}``. An engine absent from
    #: either map runs on whatever its own CLI configuration names.
    external_models: dict[str, str] = Field(default_factory=dict)
    external_efforts: dict[str, str] = Field(default_factory=dict)
    #: Set only while a run in this chat is unfinished, so the sidebar can badge
    #: the row without a second request. A chat whose agent turns are all done
    #: is an ordinary chat again.
    agent_status: str | None = None
    #: Set while *any* turn in this chat is unfinished, agent or plain reply.
    #: Kept apart from ``agent_status`` rather than widening it: that field means
    #: "an agent run is unfinished here" and the transcript reads it that way, so
    #: overloading it would make every caller guess which sense was meant.
    turn_status: str | None = None
    created_at: datetime
    updated_at: datetime


class ChatMessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    chat_id: int
    role: str
    content: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    duration_ms: int | None = None
    thinking: str | None = None
    response_kind: str | None = None
    provider_name: str | None = None
    model_name: str | None = None
    route_name: str | None = None
    finish_reason: str | None = None
    trace_id: str | None = None
    generation_id: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)
    search_trace: dict[str, object] = Field(default_factory=dict)
    connector_trace: dict[str, object] = Field(default_factory=dict)
    #: Present on `response_kind == "agent_run"` rows: the run this turn is,
    #: with everything the transcript needs to draw it on first paint rather
    #: than after a second request per turn.
    agent: dict[str, object] | None = None
    #: On the question a chat ends with, when nothing is answering it: why no answer came.
    unanswered: str | None = None
    #: And as much of the answer as had come. It is no message: an AI never reads it again.
    arrived: str | None = None
    created_at: datetime


class ProjectWithChatsRead(ProjectRead):
    chats: list[ChatRead] = Field(default_factory=list)


class SidebarRead(BaseModel):
    """Every thread, in one list.

    Agent runs used to be carried separately because they had their own view to
    open. Now a run is a turn of a chat, so it appears wherever that chat does
    and its status rides on ``ChatRead.agent_status``.
    """

    projects: list[ProjectWithChatsRead]
    chats: list[ChatRead]
    #: How many chats sit in the archive, so the sidebar can label the section
    #: without a second request for a list it has not been asked to show yet.
    archived_count: int = 0


class ChatThreadRead(BaseModel):
    chat: ChatRead
    messages: list[ChatMessageRead]
    #: The sequence number to tail the chat's live log from. The server decides
    #: it because only the server knows whether a turn is still in flight, and a
    #: browser guessing wrong either replays the whole thread or misses the
    #: part of a running turn it did not see.
    stream_after: int = 0
    #: The messages written ahead in this chat, if there are any (``routes.waiting``).
    waiting: dict[str, object] | None = None


class ChatCreateRequest(BaseModel):
    project_id: int | None = None


class ChatForkRequest(BaseModel):
    #: The message to branch from -- this message and everything before it is
    #: copied into the new chat.
    message_id: int


class ChatCompactRequest(BaseModel):
    llm_id: str | None = Field(default=None, max_length=80)


class ChatCompactResponse(BaseModel):
    chat: ChatRead
    summary_message: ChatMessageRead | None = None
    compacted_message_count: int
    kept_message_count: int


class ChatSendRequest(BaseModel):
    chat_copy: str | None = None
    folder_choice: Literal["copy", "same"] | None = None
    prompt: str = Field(min_length=1)
    llm_id: str | None = Field(default=None, max_length=80)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=80)
    timezone: str | None = Field(default=None, max_length=80)
    locale: str | None = Field(default=None, min_length=2, max_length=40)
    memory_enabled: bool = True
    memory_incognito: bool = False
    #: With a question asked again: only while nothing newer stands below it.
    only_last: bool = False
    #: Gallery items shown to the model with this message. Ids rather than bytes:
    #: the image is already stored, and the whole point of the gallery is that it
    #: is not uploaded again on every turn that refers to it.
    image_ids: list[str] = Field(default_factory=list, max_length=8)
    #: Documents and other files that came with it: rows of the Files page.
    file_ids: list[str] = Field(default_factory=list, max_length=20)
    #: Which kind of turn this message starts. Chosen per message, defaulting to
    #: whatever the chat was last set to, so a thread can answer a question and
    #: then go and do the work without changing where the user is.
    mode: Literal["chat", "agent"] | None = None
    #: Overrides for the chat's agent settings. Sent when the composer's chips
    #: changed in the same gesture as the message, and persisted onto the chat
    #: so the next turn inherits them.
    repo_id: str | None = Field(default=None, max_length=64)
    agent_mode: Literal["plan", "normal", "auto"] | None = None
    agent_definition_id: str | None = Field(default=None, max_length=64)
    #: Which engine runs this agent turn. A Literal rather than a free string so
    #: an unknown name is a 422 at the edge instead of a session that reaches the
    #: worker and finds no runner. Absent means "whatever the chat is set to".
    executor: EngineChoice | None = None
    #: A named handoff chain to run as this one turn, e.g. "plan_build". Absent
    #: runs the single executor above.
    handoff: str | None = Field(default=None, max_length=40)
    #: How much work this turn may spend. Absent means "whatever the chat is set
    #: to", so the thread carries the choice and one message can still override
    #: it without changing where the user is.
    effort: Literal["low", "high"] | None = None

    @field_validator("prompt")
    @classmethod
    def require_nonblank_prompt(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("prompt_must_not_be_blank")
        return value

    @field_validator("timezone", mode="before")
    @classmethod
    def normalize_timezone(cls, value: object) -> str | None:
        """Accept valid browser timezones without letting optional metadata reject chat.

        The timezone is client-supplied context, not part of the user prompt.  A browser can
        report an IANA backwards-compatibility name (for example ``Asia/Calcutta``), and a
        stale or malformed value must simply fall back to the profile/default timezone.
        """
        if not isinstance(value, str):
            return None
        cleaned = value.strip()
        if not cleaned or len(cleaned) > 80:
            return None
        try:
            return ZoneInfo(cleaned).key
        except (ZoneInfoNotFoundError, ValueError):
            return None

    @field_validator("locale")
    @classmethod
    def normalize_locale(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class ChatUpdateRequest(BaseModel):
    """A rename, a pin, an agent setting, or any combination.

    Every field is optional so one can move alone: the composer's chips patch a
    single setting without having to restate the title it is not changing.
    """

    title: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None
    #: Out of the sidebar, or back into it. Only ever set because someone chose
    #: Archive or Unarchive on the row -- Neo never archives a chat on its own.
    archived: bool | None = None
    repo_id: str | None = Field(default=None, max_length=64)
    agent_mode: Literal["plan", "normal", "auto"] | None = None
    agent_definition_id: str | None = Field(default=None, max_length=64)
    disabled_tools: list[str] | None = None
    #: ``{slug: bool}``, replaced wholesale like the engine maps below. A slug
    #: the map omits falls back to the skill's own default, so clearing this
    #: puts the chat back on the library's defaults rather than turning
    #: everything off.
    skill_overrides: dict[str, bool] | None = None
    effort: Literal["low", "high"] | None = None
    executor: EngineChoice | None = None
    #: The whole map, replaced wholesale. The composer patches one engine's
    #: entry by sending the map it already has with that key changed, which
    #: keeps this endpoint free of merge semantics that only one caller needs.
    external_models: dict[str, str] | None = None
    external_efforts: dict[str, str] | None = None

    @field_validator("external_models", "external_efforts")
    @classmethod
    def only_known_engines(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        """Reject an engine Neo cannot run, and an empty choice.

        An unknown key would sit in the map forever doing nothing; a blank value
        is spelled by *omitting* the key, so that "use the CLI's own default"
        has one representation rather than two.
        """

        if value is None:
            return None
        from app.services.external_agents import detect

        cleaned: dict[str, str] = {}
        for executor, model in value.items():
            if executor not in detect.SPECS:
                raise ValueError(f"unknown_engine:{executor}")
            if isinstance(model, str) and model.strip():
                cleaned[executor] = model.strip()[:120]
        return cleaned

    @field_validator("title")
    @classmethod
    def require_nonblank_title(cls, value: str | None) -> str | None:
        # A title of only whitespace collapses to nothing in the sidebar, so it is
        # rejected the same way a blank prompt is.
        if value is not None and not value.strip():
            raise ValueError("title_must_not_be_blank")
        return value


class ChatToolCatalogEntry(BaseModel):
    """One tool as offered to this chat's agent, whether built in or bridged
    from a connector definition -- see ``agent_core.tools.connectors``."""

    name: str
    display_name: str
    description: str
    risk: str
    category: str
    requires_repo: bool
    source: Literal["built_in", "connector"]
    enabled: bool
    available: bool
    unavailable_reason: str | None = None
    tool_id: str | None = None
    server_name: str | None = None
    group: str | None = None


class ChatToolsRead(BaseModel):
    tools: list[ChatToolCatalogEntry]


class ChatMessageUpdateRequest(BaseModel):
    content: str = Field(min_length=1)
    memory_enabled: bool = True
    memory_incognito: bool = False

    @field_validator("content")
    @classmethod
    def require_nonblank_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content_must_not_be_blank")
        return value


class ChatSendResponse(BaseModel):
    chat: ChatRead
    messages: list[ChatMessageRead]
    reply: str
    web_debug: dict[str, object] = Field(default_factory=dict)


class ChatGenerationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    chat_id: int
    status: str
    status_detail: str | None = None
    partial_response: str
    thinking: str | None = None
    reply: str | None = None
    error: str | None = None
    timezone: str | None = None
    locale: str | None = None
    response_kind: str | None = None
    provider_name: str | None = None
    model_name: str | None = None
    route_name: str | None = None
    finish_reason: str | None = None
    trace_id: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    duration_ms: int | None = None
    metadata: dict[str, object] = Field(default_factory=dict)
    search_trace: dict[str, object] = Field(default_factory=dict)
    connector_trace: dict[str, object] = Field(default_factory=dict)
    user_message_id: int | None = None
    assistant_message_id: int | None = None
    created_at: datetime
    started_at: datetime | None = None
    heartbeat_at: datetime | None = None
    completed_at: datetime | None = None


class ChatGenerationStartResponse(BaseModel):
    #: Absent for an agent turn, which has no generation row -- its durable
    #: state is the session, and the anchor row below is its place in the chat.
    generation: ChatGenerationRead | None = None
    #: Set when the turn was an agent run. The browser needs both: the anchor to
    #: know which row in the transcript is filling in, and the session to send
    #: approvals, steering and delivery to.
    agent_session_id: str | None = None
    anchor_message_id: int | None = None


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1)


class ProjectUpdateRequest(BaseModel):
    name: str = Field(min_length=1)
    description: str | None = None
    priority: int = Field(ge=1, le=10)


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _get_required_chat(store: AppStore, chat_id: int):
    """The chat, archived or not.

    Archived used to mean gone here, which was harmless while nothing ever set
    the flag. Archiving is now a thing the user does to a thread they want out
    of the way, so an archived chat is one you can still open, read, rename,
    reply to and delete -- it is simply not in the list. Reporting it missing
    would make Unarchive unreachable through the very endpoint that performs it.
    """

    chat = store.get_chat(chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat


def _get_required_project(store: AppStore, project_id: int):
    project = store.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _thread_payload(store: AppStore, chat_id: int) -> ChatThreadRead:
    chat = _get_required_chat(store, chat_id)
    messages = store.list_chat_messages(chat_id)
    runs = _agent_runs_by_anchor(chat_id)
    active = next(
        (run for run in runs.values() if run["session"]["status"] in _ACTIVE_AGENT_STATUSES),
        None,
    )
    shown = [_chat_message_read(message, runs.get(message.id)) for message in messages]
    if shown and shown[-1].role == "user":
        shown[-1].unanswered, shown[-1].arrived = _unanswered(store, shown[-1].id)
    return ChatThreadRead(
        chat=ChatRead.model_validate(chat).model_copy(
            update={"agent_status": active["session"]["status"] if active else None}
        ),
        messages=shown,
        stream_after=_stream_cursor(store, chat_id, active),
        waiting=_written_ahead(chat_id),
    )


def _unanswered(store: AppStore, message_id: int) -> tuple[str | None, str | None]:
    """Why the last try at this question ended without an answer, and what had come of it."""

    tries = list(store.db.scalars(
        select(ChatGeneration)
        .where(ChatGeneration.user_message_id == message_id)
        .order_by(ChatGeneration.created_at.desc(), ChatGeneration.completed_at.desc())
    ))
    # Two tries can begin in the same second, so the one that runs is looked for by its state.
    if not tries or any(one.status in {"queued", "running"} for one in tries):
        return None, None
    last = tries[0]  # it may have been answered before it was edited
    if last.status not in {"failed", "cancelled"}:
        return None, None
    if last.status == "failed":
        return last.error or "No answer came.", (last.partial_response or "").strip() or None
    # What a stopped answer had said is saved a moment after it stops.
    said = _LIVE_REPLIES.original((last.id, "partial_response")) or last.partial_response
    return None if said else "Stopped before an answer.", None


def _written_ahead(chat_id: int) -> dict[str, object] | None:
    from app.api.routes.waiting import _shown

    shown = _shown(chat_id)
    return shown.model_dump() if shown.messages or shown.used_up else None


_ACTIVE_AGENT_STATUSES = frozenset({"queued", "running", "waiting_approval"})


def _agent_runs_by_anchor(chat_id: int) -> dict[int, dict[str, object]]:
    """Every agent turn in this chat, keyed by the row that holds its place.

    Read here rather than per message so a long thread costs one query instead
    of one per turn, and so a transcript arrives complete: the trace, the
    checklist and any pending approval are all on the first paint, which is what
    lets a reopened chat show a waiting run without a second request.

    The run transcript itself is deliberately left out. The anchor row already
    carries what the agent said; the model-facing messages are the run's
    working state, not the conversation.
    """

    try:
        from app.services.agent_core import store as agent_store
        from app.services.agent_core.service import AgentCoreService

        sessions = agent_store.sessions_for_chat(chat_id)
    except Exception:
        return {}
    service = AgentCoreService()
    runs: dict[int, dict[str, object]] = {}
    for row in sessions:
        anchor_id = row.get("anchor_message_id")
        if not anchor_id:
            continue
        try:
            detail = service.detail(str(row["id"]))
        except Exception:
            continue
        runs[int(anchor_id)] = {
            "session": detail["session"],
            "tool_calls": detail["tool_calls"],
            "order": detail["order"],
            "pending_approval": detail["pending_approval"],
            "grants": detail["grants"],
            "delivery": detail["delivery"],
            "said": agent_store.said_during(str(row["id"])),
        }
    return runs


def _stream_cursor(store: AppStore, chat_id: int, active: dict[str, object] | None) -> int:
    """Where a reader should start tailing this chat.

    A finished thread is fully described by its message rows, so the tail starts
    at the end and replays nothing. A thread with a turn still running starts
    just before that turn's first event instead, so reopening a chat mid-run
    rebuilds the narration and tool cards produced while nobody was watching.
    """

    if active is not None:
        first = chat_events.first_seq_for(chat_id, agent_session_id=str(active["session"]["id"]))
        if first:
            return first - 1
    generation = store.db.scalar(
        select(ChatGeneration)
        .where(ChatGeneration.chat_id == chat_id, ChatGeneration.status.in_(("queued", "running")))
        .order_by(ChatGeneration.created_at.desc())
    )
    if generation is not None:
        first = chat_events.first_seq_for(chat_id, generation_id=generation.id)
        if first:
            return first - 1
    return chat_events.latest_seq(chat_id)


def _tidying_settings():
    """The settings for taking a deleted or changed message out of memory.

    That happens while the person has memory turned off, too: a memory never points at a message
    that is gone. The memory itself stays until the person forgets it.
    """

    with choices.managed_by_owner():
        return get_settings()


def _tidying_runtime(profile: dict):
    with choices.managed_by_owner():
        return build_memory_runtime(profile)


def _detach_sources_for_message(runtime, db, message_id: int, *, reason: str) -> list[dict]:
    rows = db.execute(
        select(MemorySource, MemoryRecord.revision)
        .join(
            MemoryRecord,
            and_(
                MemoryRecord.owner_id == MemorySource.owner_id,
                MemoryRecord.id == MemorySource.memory_id,
            ),
        )
        .where(
            MemorySource.owner_id == runtime.execution.owner_id,
            MemorySource.message_id == str(message_id),
        )
    ).all()
    results = []
    for source, revision in rows:
        result = runtime.adapter.detach_source(
            runtime.context(
                source_kind=source.source_kind,
                source_id=source.source_id,
                request_id=f"source-change:{message_id}:{source.id}",
                conversation_id=source.conversation_id,
                message_id=str(message_id),
            ),
            DetachMemorySourceCommand(
                owner_id=runtime.execution.owner_id,
                idempotency_key=f"source-change:{message_id}:{source.id}:{reason}",
                target=TargetRevision(memory_id=source.memory_id, expected_revision=revision),
                source_id=source.id,
                detachment_reason=reason,
            ),
        )
        results.append(result.model_dump(mode="json"))
    return results


#: How far each reply being written now has got. Its row leaves out any credential, and
#: whoever asks for it while it is being written is told what it really says.
_LIVE_REPLIES = copies.LiveCopies()
_LIVE_TEXTS = ("partial_response", "thinking")
#: Messages before this one whose credentials are kept out of what this turn stores.
_CONVERSATION_LOOKBACK = 200


def _message(generation: ChatGeneration, message_id: int | None) -> ChatMessage | None:
    session = object_session(generation)
    if session is None or message_id is None:
        return None
    message = session.get(ChatMessage, message_id)
    return message if message is not None and message.chat_id == generation.chat_id else None


def _asked(generation: ChatGeneration) -> str:
    """What the person asked: the message itself. The generation's own copy holds no
    credential, and an answer about a password needs the password that was typed."""

    message = _message(generation, generation.user_message_id)
    copy = (generation.prompt or "").strip()
    if message is not None:
        asked = (message.content or "").strip()
        if not copy or copies.text(asked) == copy:
            return asked
    return generation.prompt or ""


def _answered(generation: ChatGeneration) -> str:
    """What the generation answered, from its message where there is one."""

    message = _message(generation, generation.assistant_message_id)
    return (message.content if message is not None else generation.reply) or ""


def _told_by_messages(db, generation_id: str, answer_id: int | None) -> dict[str, object]:
    """What the row of a turn that ends need not hold, for the write that ends it: its
    messages say it, and what was said is not kept a second time. A reply that never became
    a message (one that failed midway) stays: the row is the only place it is."""

    values: dict[str, object] = {}
    asked = (
        select(ChatMessage.id)
        .join(ChatGeneration, ChatGeneration.user_message_id == ChatMessage.id)
        .where(ChatGeneration.id == generation_id)
    )
    if db.scalar(asked) is not None:
        values["prompt"] = ""
    if answer_id is not None:
        values.update(reply="", partial_response="", thinking=None)
    return values


def _said_before(db, chat_id: int) -> list[str]:
    """The conversation so far, newest first."""

    return list(
        db.scalars(
            select(ChatMessage.content)
            .where(ChatMessage.chat_id == chat_id)
            .order_by(ChatMessage.id.desc())
            .limit(_CONVERSATION_LOOKBACK)
        )
    )


def _in_conversation(start, *texts: str):
    """The stream ``start`` returns, run as part of the conversation ``texts`` came from.

    A streamed response is advanced on whichever thread is free, each time in a context of
    its own, so the conversation is kept here and entered again for every step.
    """

    context = copy_context()
    conversation = contextlib.ExitStack()
    context.run(conversation.enter_context, copies.during(*texts))
    stream = context.run(start)
    try:
        while True:
            try:
                event = context.run(next, stream)
            except StopIteration:
                return
            yield event
    finally:
        context.run(stream.close)
        context.run(conversation.close)


def _json_object(value: str | None) -> dict[str, object]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _chat_message_read(
    message: ChatMessage,
    agent: dict[str, object] | None = None,
) -> ChatMessageRead:
    metadata = _json_object(message.metadata_json)
    search_trace = metadata.get("search_trace") or metadata.get("web_debug") or {}
    connector_trace = metadata.get("connector_trace") or {}
    payload = {
        field: getattr(message, field)
        for field in ChatMessageRead.model_fields
        if field not in {"metadata", "search_trace", "connector_trace", "agent",
                         "unanswered", "arrived"}
    }
    return ChatMessageRead.model_validate(
        {
            **payload,
            "metadata": metadata,
            "search_trace": search_trace if isinstance(search_trace, dict) else {},
            "connector_trace": connector_trace if isinstance(connector_trace, dict) else {},
            "agent": agent,
        },
    )


def _generation_read(generation: ChatGeneration) -> ChatGenerationRead:
    metadata = _json_object(generation.metadata_json)
    search_trace = metadata.get("search_trace") or metadata.get("web_debug") or {}
    connector_trace = metadata.get("connector_trace") or {}
    payload = {
        field: getattr(generation, field)
        for field in ChatGenerationRead.model_fields
        if field not in {"metadata", "search_trace", "connector_trace"}
    }
    answer = _message(generation, generation.assistant_message_id)
    if answer is not None and (
        not generation.reply or copies.PLACEHOLDER in generation.reply
    ):
        payload["reply"] = payload["partial_response"] = answer.content or ""
        payload["thinking"] = generation.thinking or answer.thinking
    for field in _LIVE_TEXTS:
        said = _LIVE_REPLIES.original((generation.id, field))
        if said and generation.status in ("running", "cancelled"):
            payload[field] = said
    return ChatGenerationRead.model_validate(
        {
            **payload,
            "metadata": metadata,
            "search_trace": search_trace if isinstance(search_trace, dict) else {},
            "connector_trace": connector_trace if isinstance(connector_trace, dict) else {},
        },
    )


def _generation_service(
    db,
    chat: Chat,
    llm_id: str | None,
    *,
    memory_enabled: bool,
    memory_incognito: bool,
    image_ids: list[str] | None = None,
    file_ids: list[str] | None = None,
    effort: str = "low",
    asked: str | None = None,
) -> NeoChatService:
    rule_result = RuleResolver().resolve(
        RuleResolveRequest(
            context_type="chat",
            context_id=str(chat.id),
            project_id=str(chat.project_id) if chat.project_id is not None else None,
        )
    )
    route_name = RuleResolver.route_name(rule_result, "chat", "chat")
    return _chat_service(
        db,
        db.info.get("neo_authenticated_profile"),
        request_id=f"generation:{chat.id}",
        ollama=_llm_client(llm_id, route_name, effort=effort),
        rule_result=rule_result,
        memory_enabled=memory_enabled,
        memory_incognito=memory_incognito,
        image_ids=image_ids,
        file_ids=file_ids,
        active_project_id=str(chat.project_id) if chat.project_id is not None else None,
        effort=effort,
        asked=asked or route_name,
    )


def _chat_service(
    db,
    profile: dict | None,
    *,
    request_id: str,
    ollama: LLMClient,
    rule_result: dict,
    memory_enabled: bool = True,
    memory_incognito: bool = False,
    active_project_id: str | None = None,
    image_ids: list[str] | None = None,
    file_ids: list[str] | None = None,
    effort: str = "low",
    asked: str,
) -> NeoChatService:
    """``asked``: the route whose model sees the message, or the coding app that does."""

    runtime = None
    mutation_runtime = None
    settings = get_settings()
    memory_active = bool(
        profile is not None
        and settings.memory_enabled
        and not settings.memory_incognito
        and memory_enabled
        and not memory_incognito
    )
    if memory_active and profile is not None:
        profile_id = str(profile["id"])
        is_guest = bool(profile.get("is_guest"))
        mutation_runtime = build_memory_runtime(profile, asked=asked)
        runtime = build_chat_memory_runtime(
            db,
            owner_id=str(profile["owner_id"]),
            database_identity=database_identity_for_profile(profile_id, guest=is_guest),
            profile_id=profile_id,
            request_id=request_id,
            session_id=(request_id.split(":", 2)[1] if ":" in request_id else request_id),
            memory_enabled=True,
            incognito=False,
            active_project_id=active_project_id,
            reveal=sensitive_reader(profile),
        )
    service = NeoChatService(
        db,
        ollama=ollama,
        rule_result=rule_result,
        memory_orchestrator=runtime.orchestrator if runtime is not None else None,
        memory_context_factory=runtime.context_factory if runtime is not None else None,
        memory_runtime=mutation_runtime,
        image_ids=image_ids,
        file_ids=file_ids,
        active_project_id=active_project_id,
        active_project_name=(
            db.scalar(select(Project.name).where(Project.id == int(active_project_id)))
            if active_project_id is not None
            else None
        ),
        effort=effort,
    )
    service.answers_by(asked)
    return service


def _lease_cutoff(now: datetime | None = None) -> datetime:
    current = now or datetime.now(UTC)
    return current - timedelta(seconds=_lease_duration_seconds())


def _lease_duration_seconds() -> int:
    """Keep a valid lease longer than one configured provider request."""

    return max(GENERATION_LEASE_SECONDS, get_settings().chat_timeout_seconds + 60)


def _heartbeat_is_stale(heartbeat: datetime | None, *, now: datetime | None = None) -> bool:
    if heartbeat is None:
        return True
    current = now or datetime.now(UTC)
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=UTC)
    return heartbeat <= _lease_cutoff(current)


def _claim_generation(
    db,
    generation_id: str,
    lease_token: str,
    *,
    now: datetime | None = None,
) -> ChatGeneration | None:
    """Atomically claim queued work or take over an expired running lease."""

    current = now or datetime.now(UTC)
    result = db.execute(
        update(ChatGeneration)
        .where(
            ChatGeneration.id == generation_id,
            or_(
                ChatGeneration.status == "queued",
                and_(
                    ChatGeneration.status == "running",
                    or_(
                        ChatGeneration.heartbeat_at.is_(None),
                        ChatGeneration.heartbeat_at <= _lease_cutoff(current),
                    ),
                ),
            ),
        )
        .values(
            status="running",
            status_detail="Preparing your response",
            worker_id=PROCESS_WORKER_ID,
            lease_token=lease_token,
            started_at=func.coalesce(ChatGeneration.started_at, current),
            heartbeat_at=current,
            error=None,
            completed_at=None,
            attempt_count=func.coalesce(ChatGeneration.attempt_count, 0) + 1,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    if result.rowcount != 1:
        return None
    return db.get(ChatGeneration, generation_id)


def _update_leased_generation(
    db,
    generation_id: str,
    lease_token: str,
    **values,
) -> bool:
    """Write worker state only while the caller still owns the lease."""

    if values.get("status") in {"completed", "failed"}:
        values |= _told_by_messages(db, generation_id, values.get("assistant_message_id"))
    result = db.execute(
        update(ChatGeneration)
        .where(
            ChatGeneration.id == generation_id,
            ChatGeneration.status == "running",
            ChatGeneration.worker_id == PROCESS_WORKER_ID,
            ChatGeneration.lease_token == lease_token,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        return False
    db.commit()
    return True


def _persist_cancelled_partial(
    db, generation_id: str, partial_response: str, thinking: str
) -> None:
    """Save a stopped response so the user keeps what had already been written."""

    generation = db.get(ChatGeneration, generation_id, populate_existing=True)
    if generation is None or generation.status != "cancelled":
        return
    # Stopped just after the whole answer was saved: that message is the answer.
    answer_id = generation.assistant_message_id or db.scalar(
        select(ChatMessage.id).where(ChatMessage.generation_id == generation_id)
    )
    if answer_id is None:
        if not partial_response.strip():
            return
        message = ChatMessage(
            chat_id=generation.chat_id,
            role="assistant",
            content=partial_response,
            thinking=thinking or None,
            finish_reason="cancelled",
            generation_id=generation.id,
            provider_name=generation.provider_name,
            model_name=generation.model_name,
            metadata_json=json.dumps({
                "source_label": to_json(Label.unknown("cancelled_partial_without_call_label"))
            }),
        )
        db.add(message)
        db.flush()
        answer_id = message.id
    generation.assistant_message_id = answer_id
    for name, value in _told_by_messages(db, generation_id, answer_id).items():
        setattr(generation, name, value)
    db.commit()


def _chat_id_for_generation(db, generation_id: str) -> int | None:
    """Read a generation's chat without trusting an ORM instance to still be bound."""

    try:
        return db.scalar(select(ChatGeneration.chat_id).where(ChatGeneration.id == generation_id))
    except Exception:  # pragma: no cover - the session is already failing
        return None


class _ChatEventEmitter:
    """Publish a generation's progress into the chat's live log.

    A reply arrives token by token, and a row per token would turn the log into
    the transcript's largest table for no reader's benefit -- the browser
    repaints far slower than the provider emits.  Deltas are therefore buffered
    and flushed on a short interval, and always ahead of any event whose meaning
    depends on the text before it.

    The generation row remains the durable record.  This log is how a reader
    watches, so a failure to write one is never allowed to reach the worker.
    """

    FLUSH_SECONDS = 0.12

    def __init__(self, chat_id: int, generation_id: str) -> None:
        self.chat_id = chat_id
        self.generation_id = generation_id
        self._pending = ""
        self._last_flush = 0.0

    def _append(self, event_type: str, payload: dict | None = None) -> None:
        try:
            chat_events.append(
                self.chat_id,
                event_type,
                payload,
                generation_id=self.generation_id,
            )
        except Exception:  # pragma: no cover - watching must not break generating
            _GENERATION_LOG.debug("chat event dropped for generation %s", self.generation_id)

    def chunk(self, text: str) -> None:
        if not text:
            return
        self._pending += text
        if time.monotonic() - self._last_flush >= self.FLUSH_SECONDS:
            self.flush()

    def flush(self) -> None:
        if not self._pending:
            return
        pending, self._pending = self._pending, ""
        self._last_flush = time.monotonic()
        self._append(agent_events.CHUNK, {"content": pending})

    def event(self, event_type: str, payload: dict | None = None) -> None:
        """Emit something that is only correct after the text preceding it."""

        self.flush()
        self._append(event_type, payload)


def _run_chat_generation(profile: dict, generation_id: str) -> None:
    """Finish a response independently of the browser connection."""

    with (
        profile_database(profile["id"], guest=bool(profile.get("is_guest"))),
        stay_awake.working(),
    ):
        db = SessionLocal()
        lease_token = str(uuid.uuid4())
        # Captured as a plain value so the failure handler below never has to
        # touch an ORM instance that may be unbound (the claim itself raised),
        # rebound to ``None``, or expired by the rollback it performs first.
        llm_id: str | None = None
        partial_response = ""
        thinking = ""
        conversation = contextlib.ExitStack()
        stops = streaming.StopScope()
        stops_token = streaming.enter_scope(stops)
        with _GENERATION_THREADS_LOCK:
            _GENERATION_STOPS[generation_id] = stops
        try:
            generation = _claim_generation(db, generation_id, lease_token)
            if generation is None:
                return
            llm_id = generation.llm_id
            workflow_step = str(generation.client_request_id or "").startswith("workflow-")
            prompt = _asked(generation)
            # A password typed earlier in this chat stays out of what this turn stores,
            # even where the reply repeats it without saying what it is.
            conversation.enter_context(copies.during(prompt, *_said_before(db, generation.chat_id)))
            chat = db.get(Chat, generation.chat_id)
            # Deleted, not archived. Archiving is the user's decision and can
            # be made about a thread whose reply is still being written; failing
            # the turn for it would lose an answer the user is waiting on.
            if chat is None:
                _update_leased_generation(
                    db,
                    generation_id,
                    lease_token,
                    status="failed",
                    status_detail="Failed",
                    error="Chat is no longer available.",
                    completed_at=datetime.now(UTC),
                )
                return

            db.info["neo_authenticated_profile"] = profile
            generation_options = json.loads(generation.metadata_json or "{}")
            service = _generation_service(
                db,
                chat,
                generation.llm_id,
                memory_enabled=bool(generation_options.get("memory_enabled", True)),
                memory_incognito=bool(generation_options.get("memory_incognito", False)),
                # Low is the default everywhere: a generation recorded without an
                # effort follows its chat's setting, and a chat without one is Low.
                effort=str(generation_options.get("effort") or chat.effort or "low"),
                image_ids=list(generation_options.get("image_ids") or []),
                file_ids=list(generation_options.get("file_ids") or []),
            )
            prepare_next = functools.partial(
                _prepare_chat,
                chat.id,
                effort=str(generation_options.get("effort") or chat.effort or "low"),
                timezone=generation.timezone,
                memory_enabled=bool(generation_options.get("memory_enabled", True)),
                memory_incognito=bool(generation_options.get("memory_incognito", False)),
            )
            # A step of a workflow has a kind of its own, and it is not for this one to change.
            service.can_use_apps = not workflow_step
            service.apps_blocked = lambda: _apps_blocked(chat)
            if generation_options.get("offline"):
                service.stay_offline()
            # A new answer preference changes the prompt that was read ahead below.
            service.after_memory_change = prepare_next
            partial_response = ""
            thinking = ""
            emitter = _ChatEventEmitter(chat.id, generation_id)
            emitter.event(agent_events.RUN_STARTED, {"objective": prompt})
            stream = service.stream_message(
                chat.id,
                prompt,
                existing_user_message_id=generation.user_message_id,
                timezone=generation.timezone,
                locale=generation.locale,
                generation_id=generation.id,
                generation_lease_token=lease_token,
                # The user's clock starts when the turn was accepted, not when a
                # worker got to it, so a turn that waited its way through the
                # queue reports the wait the composer showed.
                turn_started_at=generation.created_at,
            )
            for event in stream:
                values: dict[str, object] = {"heartbeat_at": datetime.now(UTC)}
                if event["type"] == "chunk":
                    partial_response += str(event.get("content") or "")
                    values["partial_response"] = _LIVE_REPLIES.copy(
                        (generation_id, "partial_response"), partial_response
                    )
                    emitter.chunk(str(event.get("content") or ""))
                elif event["type"] == "thinking":
                    thinking += str(event.get("content") or "")
                    values["thinking"] = _LIVE_REPLIES.copy(
                        (generation_id, "thinking"), thinking
                    )
                    emitter.event(agent_events.THINKING, {"content": event.get("content") or ""})
                elif event["type"] == "replace":
                    partial_response = str(event.get("content") or "")
                    values["partial_response"] = _LIVE_REPLIES.copy(
                        (generation_id, "partial_response"), partial_response
                    )
                    emitter.event(agent_events.REPLACE, {"content": partial_response})
                elif event["type"] == "status":
                    values["status_detail"] = str(event.get("content") or "")[:120] or None
                    emitter.event(agent_events.STATUS, {"content": event.get("content") or ""})
                elif event["type"] == "apps":
                    anchor_id = _hand_to_agent(db, chat, prompt)
                    values.update({
                        "status": "completed", "status_detail": "Completed", "reply": "",
                        "partial_response": "", "assistant_message_id": anchor_id,
                        "response_kind": "agent_run", "completed_at": datetime.now(UTC),
                    })
                    emitter.event(agent_events.RUN_COMPLETED, {
                        "message_id": anchor_id, "reply": "", "response_kind": "agent_run",
                        # Not the end for the person, only for this reply.
                        "goes_on": True,
                    })
                elif event["type"] == "done":
                    reply = str(event.get("reply") or partial_response)
                    values.update(
                        {
                            "status": "completed",
                            "status_detail": "Completed",
                            "reply": reply,
                            "partial_response": reply,
                            "thinking": str(event.get("thinking") or thinking) or None,
                            "assistant_message_id": event.get("message_id"),
                            "response_kind": event.get("response_kind"),
                            "provider_name": (event.get("provider_name") or event.get("provider")),
                            "model_name": event.get("model_name") or event.get("model"),
                            "route_name": event.get("route_name"),
                            "finish_reason": event.get("finish_reason"),
                            "trace_id": (event.get("trace_id") or event.get("provider_request_id")),
                            "prompt_tokens": event.get("prompt_tokens"),
                            "completion_tokens": event.get("completion_tokens"),
                            "total_tokens": event.get("total_tokens"),
                            "duration_ms": event.get("duration_ms"),
                            "metadata_json": json.dumps(
                                {
                                    "response_metadata": event.get("metadata") or {},
                                    "web_debug": event.get("web_debug") or {},
                                    "search_trace": event.get("search_trace") or {},
                                    "connector_trace": event.get("connector_trace") or {},
                                },
                                default=str,
                                sort_keys=True,
                            ),
                            "completed_at": datetime.now(UTC),
                        }
                    )
                    emitter.event(
                        agent_events.RUN_COMPLETED,
                        {
                            # A step of a workflow, which says itself when it is finished.
                            "workflow": workflow_step,
                            "message_id": event.get("message_id"),
                            "reply": reply,
                            "thinking": str(event.get("thinking") or thinking) or None,
                            "response_kind": event.get("response_kind"),
                            "provider_name": event.get("provider_name") or event.get("provider"),
                            "model_name": event.get("model_name") or event.get("model"),
                            "route_name": event.get("route_name"),
                            "finish_reason": event.get("finish_reason"),
                            "prompt_tokens": event.get("prompt_tokens"),
                            "completion_tokens": event.get("completion_tokens"),
                            "total_tokens": event.get("total_tokens"),
                            "duration_ms": event.get("duration_ms"),
                        },
                    )
                if not _update_leased_generation(
                    db,
                    generation_id,
                    lease_token,
                    **values,
                ):
                    # The lease is gone. If the user stopped this response, keep the text
                    # generated so far instead of discarding it, and stop the model now
                    # rather than whenever the abandoned stream is collected.
                    stream.close()
                    _persist_cancelled_partial(db, generation_id, partial_response, thinking)
                    emitter.event(agent_events.RUN_CANCELLED, {"reply": partial_response})
                    return

            generation = db.get(ChatGeneration, generation_id)
            if generation is not None and generation.status == "completed":
                # The person is reading the reply now: read ahead what their next
                # message will replay (this exchange included), ahead of extraction.
                try:
                    prepare_next()
                except Exception:  # noqa: BLE001 - preparation is best effort
                    _GENERATION_LOG.debug("prepare_next_turn_failed", exc_info=True)
            if generation is not None and generation.status == "running":
                _update_leased_generation(
                    db,
                    generation_id,
                    lease_token,
                    status="failed",
                    status_detail="Failed",
                    error="The response ended without a completion event.",
                    completed_at=datetime.now(UTC),
                )
                emitter.event(
                    agent_events.RUN_FAILED,
                    {"error": "The response ended without a completion event."},
                )
        except streaming.StreamStopped:
            # Stop reached the model directly (``cancel_chat_generation``), before it
            # sent anything this loop could notice: the same ending as a lost lease.
            db.rollback()
            _persist_cancelled_partial(db, generation_id, partial_response, thinking)
            stopped_chat_id = _chat_id_for_generation(db, generation_id)
            if stopped_chat_id is not None:
                _ChatEventEmitter(stopped_chat_id, generation_id).event(
                    agent_events.RUN_CANCELLED, {"reply": partial_response}
                )
        except Exception as exc:
            db.rollback()
            if isinstance(exc, ContextTooLargeError):
                # A prompt over the limit is a user-facing outcome, not a defect. Logging
                # a traceback for it would bury the failures that do need attention.
                _GENERATION_LOG.info(
                    "Chat generation %s exceeded the model context: %s", generation_id, exc
                )
            elif isinstance(exc, ProviderFailure):
                # The provider runtime already logged this one with its original
                # traceback; a stopped Ollama is not a defect in the worker.
                _GENERATION_LOG.info(
                    "Chat generation %s ended on a provider failure (%s): %s",
                    generation_id,
                    exc.category,
                    exc.detail or exc,
                )
            else:
                _GENERATION_LOG.exception(
                    "Chat generation %s failed for profile %s",
                    generation_id,
                    profile.get("id"),
                )
            _status_code, status_detail, error = _chat_failure(exc, llm_id)
            _update_leased_generation(
                db,
                generation_id,
                lease_token,
                status="failed",
                status_detail=status_detail,
                error=error,
                completed_at=datetime.now(UTC),
            )
            # A reader tailing this chat is waiting on a terminal event, and the
            # failure above is one. Without it the tail would sit until its idle
            # timeout before the browser learned anything went wrong.
            failed_chat_id = _chat_id_for_generation(db, generation_id)
            if failed_chat_id is not None:
                _ChatEventEmitter(failed_chat_id, generation_id).event(
                    agent_events.RUN_FAILED, {"error": error}
                )
        finally:
            db.close()
            conversation.close()
            _LIVE_REPLIES.forget(*((generation_id, field) for field in _LIVE_TEXTS))
            streaming.exit_scope(stops_token)
            with _GENERATION_THREADS_LOCK:
                _GENERATION_THREADS.pop(generation_id, None)
                _FINISHING_GENERATIONS.add(generation_id)
                _RELEASED_GENERATIONS.discard(generation_id)
                _GENERATION_STOPS.pop(generation_id, None)
            # After the discard, never before: until this turn has let go of its
            # slot, the pump would count it and find no room for the turn waiting
            # on it. Still inside ``profile_database``, so the pump reads the
            # right database. This is the fast path -- the next turn starts in
            # milliseconds rather than waiting for a poll.
            try:
                _pump_turn_queue(profile)
            except Exception:
                # A queue that fails to drain here is drained by the tail within
                # two seconds. Never let it turn a finished turn into a failed one.
                _GENERATION_LOG.exception("Draining the turn queue failed after %s", generation_id)
            finally:
                with _GENERATION_THREADS_LOCK:
                    _FINISHING_GENERATIONS.discard(generation_id)


def _spawn_generation(profile: dict, generation_id: str) -> None:
    """Start at most one generation worker in this process."""

    with _GENERATION_THREADS_LOCK:
        if generation_id in _GENERATION_THREADS:
            return
        # Every caller is inside the profile's own database context.
        _GENERATION_THREADS[generation_id] = _slot_profile()
    try:
        Thread(
            target=_run_chat_generation,
            args=(profile, generation_id),
            daemon=True,
            name=f"neo-chat-{generation_id[:8]}",
        ).start()
    except Exception:
        with _GENERATION_THREADS_LOCK:
            _GENERATION_THREADS.pop(generation_id, None)
        raise


def live_generation_threads(generation_ids) -> set[str]:
    """Which of these generations still have a worker thread in this process.

    Read by profile deletion, which waits for a cancelled turn's worker to let go
    before it removes the database that worker writes to.
    """

    with _GENERATION_THREADS_LOCK:
        return (set(_GENERATION_THREADS) | _FINISHING_GENERATIONS) & set(generation_ids)


def all_live_generation_threads() -> set[str]:
    """Every generation with a worker thread in this process, whatever its stored status.

    A turn the person stopped is already marked cancelled while its worker is still
    letting go, so profile deletion cannot find it by status alone.
    """

    with _GENERATION_THREADS_LOCK:
        return set(_GENERATION_THREADS) | _FINISHING_GENERATIONS


def _occupied_slots() -> int:
    """How many turns are using a concurrency slot right now.

    Counted as a union of ids rather than a sum of counts, and that is the point:
    ``_GENERATION_THREADS`` holds a generation from the moment a thread is handed
    to it until that thread's ``finally``, which strictly contains the window in
    which the row still says ``queued`` because the worker has not claimed it
    yet.  Summing the two sources would double-count every turn outside that
    window; unioning them counts each turn exactly once on both sides of it.

    After a restart both sets are empty and the rows are the whole answer, which
    is exactly right -- nothing is running, whatever the rows last said.
    """

    running_generations, running_sessions = chat_events.running_turn_ids()
    # A row whose worker was killed says "running" until something reclaims it.
    # Letting it hold a slot means three such rows wedge the profile, and nothing
    # clears them until someone opens each of those chats -- so a lease that has
    # verifiably expired stops counting here, exactly as it stops blocking a
    # re-claim in ``_claim_generation``.
    generations = {
        identifier
        for identifier, heartbeat in running_generations.items()
        if not _heartbeat_is_stale(heartbeat)
    }
    sessions = {
        identifier
        for identifier, heartbeat in running_sessions.items()
        if not _heartbeat_is_stale(heartbeat)
    }
    generations |= _generation_slot_holders()
    sessions |= agent_worker.slot_holders()
    return len(generations) + len(sessions)


def _free_slots() -> int:
    return chat_prefs.max_concurrent_turns() - _occupied_slots()


def _running_session_ids() -> set[str]:
    """Agent sessions holding a slot right now, by the same union as above."""

    _generations, running_sessions = chat_events.running_turn_ids()
    sessions = {
        identifier
        for identifier, heartbeat in running_sessions.items()
        if not _heartbeat_is_stale(heartbeat)
    }
    return sessions | agent_worker.slot_holders()


def _external_free_slots() -> int:
    """Room under the external sub-cap, which sits on top of the global one.

    An external run is a whole coding agent -- it reads, edits, runs tests and
    iterates for minutes -- so several at once mostly makes all of them slower
    while saturating the machine. The global cap alone would happily admit three.

    This is a second *limit*, not a second queue: over the cap a turn stays in
    the same queued state, emits the same ``turn.queued`` event, and is released
    by the same pump.
    """

    running = _running_session_ids()
    if not running:
        return chat_prefs.max_concurrent_external_turns()
    executors = agent_store.executors_for(running)
    external = sum(
        1 for identifier in running if executors.get(identifier, "neo") in EXTERNAL_EXECUTORS
    )
    return chat_prefs.max_concurrent_external_turns() - external


def _admit_or_queue(
    profile: dict, generation_id: str, chat_id: int, *, announce: bool = True
) -> bool:
    """Start this turn now, or leave it queued for the pump to pick up.

    The caller must hold ``_ADMISSION_LOCK``: the count this reads is only
    meaningful if nothing else can claim a slot between reading it and taking one.

    ``announce`` is False on the recovery path.  Recovery runs on every poll of a
    waiting generation, and telling the browser "queued" once per poll would bury
    the turn's real events under a repeating one.  The turn is announced when it
    is first refused a slot, which is the only moment the news is new.
    """

    if _free_slots() <= 0:
        if not announce:
            return False
        chat_events.append(
            chat_id,
            agent_events.QUEUED,
            {"reason": "concurrency_cap", "limit": chat_prefs.max_concurrent_turns()},
            generation_id=generation_id,
        )
        return False
    _spawn_generation(profile, generation_id)
    return True


def _pump_turn_queue(profile: dict, *, patient: bool = True) -> None:
    """Start as many waiting turns as there are free slots, oldest first.

    The messages written ahead in a chat come first: one that may go out now becomes a turn
    here, and takes its place like any other (``routes.waiting``).

    Oldest first because it is the only order a user can predict, and the
    composer told them the turn was accepted the moment it was written.

    Safe to call from anywhere and as often as anything likes: ``_spawn_generation``
    and ``worker.start`` both dedupe on their in-process sets, and the database
    claims underneath them are atomic, so a double pump costs a wasted read.
    """

    # Cheapest possible answer first. This is called from the sidebar, which is
    # polled, and from a tail that wakes every couple of seconds -- and almost
    # every one of those calls has nothing to do. Asking the queue before taking
    # the lock or counting slots keeps the whole spawn path out of the common
    # case, where it would only be a side effect nobody asked for.
    from app.api.routes import waiting as waiting_routes

    waiting_routes.send_waiting(profile, patient=patient)
    if not chat_events.queued_generations(1) and not chat_events.queued_agent_sessions(1):
        return
    with _ADMISSION_LOCK:
        free = _free_slots()
        if free <= 0:
            return
        for generation_id, _chat_id in chat_events.queued_generations(free):
            _spawn_generation(profile, generation_id)
            free -= 1
        if free <= 0:
            return
        queued = chat_events.queued_agent_sessions(free)
        executors = agent_store.executors_for([session_id for session_id, _ in queued])
        external_free = _external_free_slots()
        for session_id, chat_id in queued:
            if (_slot_profile(), chat_id) in _STARTING:
                continue
            if free <= 0:
                break
            if executors.get(session_id, "neo") in EXTERNAL_EXECUTORS:
                # Skipped, not stopped: a local turn behind an external one in
                # the queue should not wait for a cap that does not apply to it.
                if external_free <= 0:
                    continue
                external_free -= 1
            agent_worker.start(session_id)
            free -= 1


def _recover_generation(
    profile: dict | None,
    store: AppStore,
    generation: ChatGeneration,
) -> None:
    """Schedule queued work or work whose lease has verifiably expired."""

    if generation.status not in {"queued", "running"} or profile is None:
        return
    if generation.status == "queued":
        # Through admission, not around it. This runs on every poll of a waiting
        # turn, and after a restart it runs for every queued row at once -- so
        # spawning unconditionally here would start the whole backlog together
        # and make the cap a suggestion.
        with _ADMISSION_LOCK:
            _admit_or_queue(profile, generation.id, generation.chat_id, announce=False)
        return
    if _heartbeat_is_stale(generation.heartbeat_at):
        # This turn already holds its slot; taking the work back after a crashed
        # worker is resumption, not a new admission.
        _spawn_generation(profile, generation.id)


def _active_turn_in_chat(store: AppStore, chat_id: int) -> bool:
    """Whether this chat already has a turn that has not finished.

    Read through the request's ORM session rather than a fresh sqlite3
    connection, and that is the whole subtlety: ``rerun_edited_chat_message``
    fences the turn it is replacing with an ``UPDATE`` that is still
    **uncommitted** when it calls into here.  A separate connection cannot see
    that write, so it would report the superseded turn as live and refuse every
    rerun.  Agent sessions are a different store and are never modified in this
    transaction, so reading those through their own layer is correct.
    """

    generation = store.db.scalar(
        select(ChatGeneration).where(
            ChatGeneration.chat_id == chat_id,
            ChatGeneration.status.in_(("queued", "running")),
        )
    )
    if generation is not None:
        return True
    return chat_id in _active_agent_status_by_chat()


def _refuse_if_it_went_on(store: AppStore, chat_id: int, message_id: int, asked: str) -> None:
    """"Try again" is for the last question as it stands, which nobody is answering. Another
    window may have asked something after it, changed it or tried again itself."""

    message = store.db.get(ChatMessage, message_id, populate_existing=True)
    later = store.db.scalar(
        select(ChatMessage.id)
        .where(ChatMessage.chat_id == chat_id, ChatMessage.id > message_id)
        .limit(1)
    )
    if (
        message is None or later is not None or (message.content or "").strip() != asked
        or (_slot_profile(), chat_id) in _STARTING or _active_turn_in_chat(store, chat_id)
    ):  # fmt: skip
        raise HTTPException(status_code=409, detail={
            "code": "went_on", "message": "This chat went on in another window.",
        })  # fmt: skip


def _refuse_if_busy(store: AppStore, chat_id: int) -> None:
    """Refuse a second concurrent turn in one chat.

    One chat answers one thing at a time.  Two live turns would interleave into
    a single event log that ``_stream_cursor`` reads with a ``scalar()`` -- it
    would silently pick one and replay the other from the wrong offset.  The
    composer already prevents this per browser tab; this is what makes it true
    for a stale tab, a retry, or the CLI.
    """

    if (_slot_profile(), chat_id) in _STARTING or _active_turn_in_chat(store, chat_id):
        raise HTTPException(
            status_code=409,
            detail="This chat is already working on a reply. Wait for it to finish or stop it.",
        )


@contextlib.contextmanager
def _only_one_starting(store: AppStore, chat_id: int):
    """This chat is free, and is taken until the turn that is being started stands."""

    key = (_slot_profile(), chat_id)
    with _ADMISSION_LOCK:
        _refuse_if_busy(store, chat_id)
        _STARTING.add(key)
    try:
        yield
    finally:
        with _ADMISSION_LOCK:
            _STARTING.discard(key)


def _start_chat_generation(
    profile: dict | None,
    store: AppStore,
    chat_id: int,
    payload: ChatSendRequest,
    *,
    user_message_id: int | None = None,
    offline: bool = False,
) -> ChatGeneration:
    if profile is None:
        raise HTTPException(status_code=401, detail="Choose a profile to continue.")
    chat = _get_required_chat(store, chat_id)
    ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
    # Chosen per message, but remembered: answering one question carefully must
    # not leave the user somewhere they did not ask to be next time they type.
    if payload.effort is not None and payload.effort != chat.effort:
        chat.effort = payload.effort
        store.db.commit()
    cleaned_prompt = payload.prompt.strip()
    if payload.client_request_id:
        # Same key space as the synchronous path, so a key cannot be spent twice across
        # the two, and scoped like the unique index rather than by chat.
        existing = _generation_for_client_request(store, payload.client_request_id)
        if existing is not None:
            _require_matching_claim(existing, chat.id, cleaned_prompt, payload.client_request_id)
            _recover_generation(profile, store, existing)
            return existing
    # Everything from here is one decision: this chat is free, so claim it.
    # Held across the commit so a second submission cannot read "free" from
    # between this check and the insert that answers it.
    with _ADMISSION_LOCK:
        if payload.only_last and user_message_id is not None:
            _refuse_if_it_went_on(store, chat.id, user_message_id, cleaned_prompt)
        _refuse_if_busy(store, chat.id)
        generation_id = str(uuid.uuid4())
        if user_message_id is None:
            user_message = store.add_chat_message(
                chat.id,
                "user",
                cleaned_prompt,
                metadata={
                    "generation_id": generation_id,
                    "client_request_id": payload.client_request_id,
                    # What this turn showed Neo. Recorded on the message, not only on
                    # the generation: the generation is execution state that the
                    # transcript never reads, so without this the picture reached the
                    # model and then vanished from the conversation it was part of.
                    **({"image_ids": payload.image_ids} if payload.image_ids else {}),
                    **documents.sent_with(payload.file_ids),
                },
            )
            store.rename_chat_from_prompt(chat.id, cleaned_prompt)
            user_message_id = user_message.id
        else:
            user_message = store.db.get(ChatMessage, user_message_id)
            if (
                user_message is None
                or user_message.chat_id != chat.id
                or user_message.role != "user"
            ):
                raise HTTPException(status_code=404, detail="User message not found")
            # A message whose words were changed still has what came with it.
            before = _json_object(user_message.metadata_json)
            kept_images = payload.image_ids or before.get("image_ids") or []
            kept_files = payload.file_ids or [
                one["id"] for one in documents.notes_on(user_message.metadata_json)
            ]
            payload = payload.model_copy(
                update={"image_ids": kept_images, "file_ids": kept_files}
            )
        generation = ChatGeneration(
            id=generation_id,
            chat_id=chat.id,
            prompt=cleaned_prompt,
            llm_id=payload.llm_id,
            client_request_id=payload.client_request_id,
            user_message_id=user_message_id,
            status="queued",
            status_detail="Queued",
            timezone=payload.timezone,
            locale=payload.locale,
            metadata_json=json.dumps(
                {
                    "memory_enabled": payload.memory_enabled,
                    "memory_incognito": payload.memory_incognito,
                    "image_ids": payload.image_ids,
                    "file_ids": payload.file_ids,
                    "effort": payload.effort or chat.effort,
                    **({"offline": True} if offline else {}),
                }
            ),
            worker_id=None,
            lease_token=None,
            heartbeat_at=None,
            attempt_count=0,
        )
        store.db.add(generation)
        try:
            store.db.commit()
        except IntegrityError:
            store.db.rollback()
            if payload.client_request_id:
                # Match the unique index, which spans the profile database rather than one
                # chat. A chat-scoped lookup here missed the blocking row and re-raised.
                existing = _generation_for_client_request(store, payload.client_request_id)
                if existing is not None:
                    _require_matching_claim(
                        existing, chat.id, cleaned_prompt, payload.client_request_id
                    )
                    _recover_generation(profile, store, existing)
                    return existing
            raise
        store.db.refresh(generation)
        _admit_or_queue(profile, generation.id, chat.id)
        return generation


def _supersede_generations_for_messages(
    db,
    chat_id: int,
    message_ids: list[int],
) -> None:
    """Fence active workers before an edit removes or changes their source turn."""

    if not message_ids:
        return
    db.execute(
        update(ChatGeneration)
        .where(
            ChatGeneration.chat_id == chat_id,
            ChatGeneration.user_message_id.in_(message_ids),
            ChatGeneration.status.in_(("queued", "running")),
        )
        .values(
            status="failed",
            status_detail="Superseded",
            error="The source user message was edited before this response completed.",
            prompt="",
            completed_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )


@router.get("/sidebar", response_model=SidebarRead)
def get_sidebar(request: Request, store: StoreDependency) -> SidebarRead:
    # The backstop for a client that never opens a tail -- the CLI, a script, or
    # a browser whose stream dropped. Cheap when the queue is empty.
    profile = session_for(request)
    if profile is not None:
        try:
            _pump_turn_queue(profile, patient=False)
        except Exception:
            _GENERATION_LOG.exception("Draining the turn queue failed from the sidebar")
    running = _active_agent_status_by_chat()
    # Read once for the whole sidebar. Resolving these per row is a database
    # query per chat, which is the shape of thing that only shows up once a
    # profile has a hundred of them.
    turn_statuses = _turn_status_by_chat(running)
    projects = []
    for project in store.list_projects(ProjectStatus.ACTIVE):
        chats = store.list_chats(project_id=project.id, with_messages_only=True, limit=12)
        project_data = ProjectRead.model_validate(project).model_dump()
        projects.append(
            ProjectWithChatsRead(
                **project_data,
                chats=[_sidebar_chat_read(chat, running, turn_statuses) for chat in chats],
            )
        )
    chats = store.list_chats(
        unprojected_only=True,
        with_messages_only=True,
        limit=SIDEBAR_CHAT_CEILING,
        always_include_ids=set(turn_statuses),
    )
    return SidebarRead(
        projects=projects,
        chats=[_sidebar_chat_read(chat, running, turn_statuses) for chat in chats],
        archived_count=store.count_archived_chats(),
    )


def _restore_if_archived(store: AppStore, chat: Chat) -> None:
    """Bring a chat back into the sidebar because it was just spoken to.

    Sending into an archived thread makes it the most recent conversation there
    is, so leaving it out of the list would mean a reply arriving somewhere the
    user cannot see it. This is the one thing that moves a chat between the two
    lists without the user having pressed Archive or Unarchive, and it only ever
    moves it the safe way -- back into view, never out of it.
    """

    if not chat.archived:
        return
    store.set_chat_archived(chat.id, False)
    store.db.commit()


@router.get("/chats/archived", response_model=list[ChatRead])
def list_archived_chats(
    store: StoreDependency, limit: int = Query(default=200, ge=1, le=500)
) -> list[ChatRead]:
    """Everything the sidebar is not showing.

    Registered above ``/chats/{chat_id}`` so "archived" is read as this route
    rather than as a chat id that fails to parse.
    """

    return [ChatRead.model_validate(chat) for chat in store.list_archived_chats(limit=limit)]


def _sidebar_chat_read(
    chat: Chat, running: dict[int, str], turns: dict[int, str] | None = None
) -> ChatRead:
    return ChatRead.model_validate(chat).model_copy(
        update={
            "agent_status": running.get(chat.id),
            "turn_status": (turns or {}).get(chat.id),
        }
    )


#: Which unfinished state wins when a chat somehow holds more than one. Louder
#: first: a run waiting on a person is the one the user has to act on.
_STATUS_PRECEDENCE = ("waiting_approval", "running", "queued")


def _active_agent_status_by_chat() -> dict[int, str]:
    """Which chats have an agent run still going, for the sidebar badge.

    The agent store is a separate SQLite layer from the chat ORM, so a failure to
    read it must not take the whole sidebar down with it -- the chats are still
    the answer, just without their badges.
    """

    try:
        from app.services.agent_core import store as agent_store

        return agent_store.active_status_by_chat()
    except Exception:
        return {}


def _turn_status_by_chat(agent_statuses: dict[int, str] | None = None) -> dict[int, str]:
    """Which chats are working at all -- agent run or plain reply.

    The sidebar badged only agent runs, which was fine while one chat answered at
    a time and the composer's own spinner said the rest. With several chats
    working at once the sidebar is the only place their state is visible, so a
    plain reply has to badge too.
    """

    statuses: dict[int, str] = {}
    try:
        statuses.update(chat_events.active_turns())
    except Exception:
        pass
    if agent_statuses is None:
        agent_statuses = _active_agent_status_by_chat()
    for chat_id, agent_status in agent_statuses.items():
        current = statuses.get(chat_id)
        if current is None or _rank(agent_status) < _rank(current):
            statuses[chat_id] = agent_status
    return statuses


def _rank(status: str) -> int:
    try:
        return _STATUS_PRECEDENCE.index(status)
    except ValueError:
        return len(_STATUS_PRECEDENCE)


@router.post("/chats", response_model=ChatRead, status_code=status.HTTP_201_CREATED)
def create_chat(request: ChatCreateRequest, response: Response, store: StoreDependency) -> ChatRead:
    """Hand back a thread with nothing in it yet.

    Clicking New chat twice is one intent, not two conversations -- so an empty
    chat already sitting in that scope is what the second click gets, reset to
    the state a new one would have been in, rather than another id spent on a
    conversation nobody started. A thread only earns an id of its own once
    something is actually said in it, which is why the id in the URL stops
    climbing while the composer stays empty.

    The reuse is honest about which it did: ``200`` for a recycled thread,
    ``201`` only when a row was really inserted.
    """

    if request.project_id is not None:
        _get_required_project(store, request.project_id)
    with _CHAT_CREATION_LOCK:
        chat = store.find_empty_chat(request.project_id)
        from app.services import waiting

        if (
            chat is not None and not folder_copies.of_chat(chat.id)
            and not waiting.works_in(chat.id)
        ):
            store.reset_chat_for_reuse(chat)
            response.status_code = status.HTTP_200_OK
        else:
            chat = store.create_chat(project_id=request.project_id)
        store.db.commit()
    store.db.refresh(chat)
    return ChatRead.model_validate(chat)


class ChatWarmRequest(BaseModel):
    effort: Literal["low", "high"] = "low"
    timezone: str | None = Field(default=None, max_length=80)
    #: The open chat, whose history the next message replays. None for a new chat.
    chat_id: int | None = None
    memory_enabled: bool = True
    memory_incognito: bool = False


def _prepare_chat(
    chat_id: int | None,
    *,
    effort: str,
    timezone: str | None,
    memory_enabled: bool = True,
    memory_incognito: bool = False,
) -> str:
    """Queue reading ahead the prompts this chat's next message will send.

    Returns the worker's status. Preparation is best effort: any failure here
    only means the next message reads its prompt itself, as it always did.
    """

    from app.services.provider_runtime import warmup

    if not get_settings().chat_model_warmup:
        return "disabled"
    items, route_name = next_prompts(
        chat_id, effort=effort, timezone=timezone,
        memory_enabled=memory_enabled, memory_incognito=memory_incognito,
    )
    return warmup.submit(items, route_name=route_name)


def next_prompts(
    chat_id: int | None,
    *,
    effort: str,
    timezone: str | None,
    memory_enabled: bool = True,
    memory_incognito: bool = False,
) -> tuple[list, str]:
    """The starts of the prompts this chat's next message will send, and the route it takes.

    The first is the chat's own: its system prompt and the conversation so far.
    """

    from app.services.chat import chat_preparation_items

    settings = get_settings()
    db = SessionLocal()
    try:
        chat = db.get(Chat, chat_id) if chat_id is not None else None
        rule_result = RuleResolver().resolve(
            RuleResolveRequest(
                context_type="chat",
                context_id=str(chat.id) if chat is not None else None,
                project_id=(
                    str(chat.project_id)
                    if chat is not None and chat.project_id is not None
                    else None
                ),
            )
        )
        history = (
            NeoChatService._history_turns(AppStore(db).list_chat_messages(chat.id))
            if chat is not None
            else []
        )
        reasoning = (effort or (chat.effort if chat is not None else None) or "low") == "high"
        memory_active = bool(
            settings.memory_enabled
            and not settings.memory_incognito
            and memory_enabled
            and not memory_incognito
        )
        preferences = memory_active and bool(answer_preferences(db))
    finally:
        db.close()
    items = chat_preparation_items(
        history=history,
        reasoning=reasoning,
        timezone=timezone,
        rule_result=rule_result,
        memory_active=memory_active,
        settings=settings,
        preferences=preferences,
    )
    return items, RuleResolver.route_name(rule_result, "chat", "chat")


@router.post("/chat-model/warm", status_code=status.HTTP_202_ACCEPTED)
def warm_chat_model(payload: ChatWarmRequest | None = None) -> dict[str, str]:
    """Read ahead the prompts the next message will send, so it does not wait for them.

    The browser calls this when Neo opens, a chat opens, the tab becomes visible
    or the composer is focused. It returns at once; the work happens in the
    background, never in front of an answer, and is skipped when it is already
    done (``provider_runtime.warmup``).
    """

    from app.services.llm_registry.engines import engine_traits
    from app.services.provider_runtime.router import select

    payload = payload or ChatWarmRequest()
    if not get_settings().chat_model_warmup:
        return {"status": "disabled"}
    try:
        route = select("chat", "chat")
    except Exception:
        return {"status": "no_route"}
    if not engine_traits(route["provider"]).primes:
        return {"status": "not_local"}
    try:
        queued = _prepare_chat(
            payload.chat_id,
            effort=payload.effort,
            timezone=payload.timezone,
            memory_enabled=payload.memory_enabled,
            memory_incognito=payload.memory_incognito,
        )
    except Exception:  # noqa: BLE001 - preparation is best effort
        _CHAT_LOG.debug("chat_model_warmup_plan_failed", exc_info=True)
        return {"status": "failed"}
    return {"status": "started" if queued == "queued" else queued}


class ChatFound(BaseModel):
    chat: ChatRead
    #: The words around the first place it was found in a message, or None for a title.
    snippet: str | None = None


@router.get("/chats/search", response_model=list[ChatFound])
def search_chats(
    store: StoreDependency,
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(default=30, ge=1, le=100),
) -> list[ChatFound]:
    """Chats whose title or messages hold ``q``, also those the sidebar does not list."""

    return [
        ChatFound(chat=ChatRead.model_validate(found["chat"]), snippet=found["snippet"])
        for found in store.search_chats(q, limit)
    ]


@router.get("/chats/{chat_id}", response_model=ChatThreadRead)
def get_chat(chat_id: int, store: StoreDependency) -> ChatThreadRead:
    return _thread_payload(store, chat_id)


# A generation still doing work must not be replayed as if it had an answer.
_ACTIVE_GENERATION_STATUSES = frozenset({"queued", "running", "streaming"})
# How long a concurrent duplicate waits for the original before giving up on it.
SYNC_IDEMPOTENCY_WAIT_SECONDS = 180


def _generation_for_client_request(store: AppStore, client_request_id: str):
    """Find the row holding this idempotency key.

    Deliberately not scoped by chat: the unique index spans ``client_request_id`` across
    the whole profile database, so a chat-scoped lookup would miss a row that still
    blocks the insert and turn a reused key into an integrity error.
    """
    return store.db.scalar(
        select(ChatGeneration).where(ChatGeneration.client_request_id == client_request_id)
    )


def _claims(generation: ChatGeneration, prompt: str) -> bool:
    """Whether this request was made for ``prompt``."""

    if _asked(generation).strip() == prompt:
        return True
    # A request that has no message yet has only its copy to go by.
    return generation.user_message_id is None and (
        (generation.prompt or "").strip() == copies.text(prompt).strip()
    )


def _require_matching_claim(
    generation: ChatGeneration, chat_id: int, prompt: str, client_request_id: str
) -> None:
    """An idempotency key names one request; reusing it for another is a client error.

    Returning the first request's answer for a different prompt would be worse than
    failing, so this conflicts explicitly rather than replying with unrelated output.
    """
    if generation.chat_id != chat_id or not _claims(generation, prompt):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"client_request_id '{client_request_id}' was already used for a different "
                "prompt or chat in this profile. Send a new client_request_id."
            ),
        )


def _await_terminal_generation(
    store: AppStore,
    generation: ChatGeneration,
    timeout: float = SYNC_IDEMPOTENCY_WAIT_SECONDS,
) -> ChatGeneration:
    """Wait out an in-flight original so a duplicate converges on its result."""
    deadline = time.monotonic() + timeout
    while generation.status in _ACTIVE_GENERATION_STATUSES and time.monotonic() < deadline:
        time.sleep(0.2)
        # Ending the read transaction is what lets the next read observe the commit made
        # by the connection that owns the claim.
        store.db.rollback()
        refreshed = store.db.get(ChatGeneration, generation.id)
        if refreshed is None:
            break
        generation = refreshed
    return generation


def _acquire_sync_claim(
    store: AppStore, chat: Chat, payload: ChatSendRequest, prompt: str
) -> tuple[ChatGeneration | None, ChatGeneration | None]:
    """Claim the key, or hand back the generation that already owns it.

    The claim is committed before any model work begins. That is what makes the unique
    index effective against a concurrent duplicate: the loser of the race sees a
    committed row and reuses it instead of starting a second generation.
    """
    key = payload.client_request_id
    existing = _generation_for_client_request(store, key)
    if existing is not None:
        _require_matching_claim(existing, chat.id, prompt, key)
        return None, existing

    generation = ChatGeneration(
        id=str(uuid.uuid4()),
        chat_id=chat.id,
        prompt=prompt,
        llm_id=payload.llm_id,
        client_request_id=key,
        status="running",
        status_detail="Running",
        timezone=payload.timezone,
        locale=payload.locale,
        metadata_json=json.dumps(
            {
                "memory_enabled": payload.memory_enabled,
                "memory_incognito": payload.memory_incognito,
                "image_ids": payload.image_ids,
                "file_ids": payload.file_ids,
                "transport": "sync",
            }
        ),
        worker_id=PROCESS_WORKER_ID,
        attempt_count=1,
        started_at=datetime.now(UTC),
    )
    store.db.add(generation)
    try:
        store.db.commit()
    except IntegrityError:
        # Another request committed the same key first; adopt its row.
        store.db.rollback()
        existing = _generation_for_client_request(store, key)
        if existing is None:
            raise
        _require_matching_claim(existing, chat.id, prompt, key)
        return None, existing
    store.db.refresh(generation)
    return generation, None


def _replay_sync_send(
    store: AppStore, chat_id: int, generation: ChatGeneration, client_request_id: str
) -> ChatSendResponse:
    """Return the original turn's outcome without creating a second one."""
    generation = _await_terminal_generation(store, generation)
    if generation.status in _ACTIVE_GENERATION_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"A request with client_request_id '{client_request_id}' is still running. "
                "Retry once it finishes."
            ),
        )
    if generation.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                generation.error
                or f"The original request for client_request_id '{client_request_id}' failed."
            ),
        )
    payload = _thread_payload(store, chat_id)
    return ChatSendResponse(
        chat=payload.chat,
        messages=payload.messages,
        reply=_answered(generation),
        web_debug={},
    )


def _release_sync_claim(store: AppStore, generation: ChatGeneration) -> None:
    """Drop the claim after a failure so the same key may be retried."""
    try:
        store.db.rollback()
        store.db.delete(generation)
        store.db.commit()
    except Exception:  # noqa: BLE001 - never mask the original failure
        store.db.rollback()


def _complete_sync_claim(
    store: AppStore,
    generation: ChatGeneration,
    chat_id: int,
    reply: str,
    baseline_message_id: int,
    client_request_id: str,
) -> None:
    """Record the outcome and tie the new turn to the claim.

    The chat service creates the message rows itself and returns only the reply text, so
    the new turn is identified here by id. This is also what puts ``generation_id`` and
    ``client_request_id`` on a synchronous turn, which previously carried neither.
    """
    created = [
        message for message in store.list_chat_messages(chat_id) if message.id > baseline_message_id
    ]
    user_message = next((item for item in created if item.role == "user"), None)
    assistant_message = next((item for item in reversed(created) if item.role == "assistant"), None)
    if user_message is not None:
        metadata = _json_object(user_message.metadata_json)
        metadata.update({"generation_id": generation.id, "client_request_id": client_request_id})
        user_message.metadata_json = json.dumps(metadata, default=str, sort_keys=True)
        generation.user_message_id = user_message.id
    if assistant_message is not None:
        assistant_message.generation_id = generation.id
        generation.assistant_message_id = assistant_message.id
    generation.status = "completed"
    generation.status_detail = "Completed"
    generation.reply = "" if assistant_message is not None else reply
    if user_message is not None:
        generation.prompt = ""
    generation.completed_at = datetime.now(UTC)
    store.db.commit()


def _latest_message_id(store: AppStore, chat_id: int) -> int:
    messages = store.list_chat_messages(chat_id)
    return messages[-1].id if messages else 0


@router.post("/chats/{chat_id}/messages", response_model=ChatSendResponse)
def send_chat_message(
    chat_id: int,
    request: ChatSendRequest,
    http_request: Request,
    store: StoreDependency,
) -> ChatSendResponse:
    chat = _get_required_chat(store, chat_id)
    _restore_if_archived(store, chat)
    cleaned_prompt = request.prompt.strip()

    # A client_request_id makes the send idempotent. The claim is taken and committed
    # before any model work, so a duplicate (whether it arrives after the first
    # finished or concurrently with it) reuses that turn instead of creating another.
    claim: ChatGeneration | None = None
    if request.client_request_id:
        ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
        claim, replay = _acquire_sync_claim(store, chat, request, cleaned_prompt)
        if replay is not None:
            return _replay_sync_send(store, chat_id, replay, request.client_request_id)

    baseline_message_id = _latest_message_id(store, chat_id)
    rule_result = RuleResolver().resolve(
        RuleResolveRequest(
            context_type="chat",
            context_id=str(chat_id),
            project_id=str(chat.project_id) if chat.project_id is not None else None,
        )
    )
    route_name = RuleResolver.route_name(rule_result, "chat", "chat")
    service = _chat_service(
        store.db,
        session_for(http_request),
        request_id=f"chat:{chat_id}:{uuid.uuid4()}",
        ollama=_llm_client(request.llm_id, route_name, effort=request.effort or chat.effort),
        rule_result=rule_result,
        memory_enabled=request.memory_enabled,
        memory_incognito=request.memory_incognito,
        image_ids=request.image_ids,
        file_ids=request.file_ids,
        active_project_id=str(chat.project_id) if chat.project_id is not None else None,
        effort=request.effort or chat.effort,
        asked=route_name,
    )
    with copies.during(request.prompt, *_said_before(store.db, chat_id)):
        try:
            reply = service.send_message(
                chat_id,
                request.prompt,
                timezone=request.timezone,
                locale=request.locale,
            )
        except Exception as exc:
            if claim is not None:
                # A failed send consumes no key, so the client may retry the same one.
                _release_sync_claim(store, claim)
            status_code, _status_detail, detail = _chat_failure(exc, request.llm_id)
            raise HTTPException(status_code=status_code, detail=detail) from exc
        if claim is not None:
            _complete_sync_claim(
                store,
                claim,
                chat_id,
                reply,
                baseline_message_id,
                request.client_request_id,
            )
    payload = _thread_payload(store, chat_id)
    return ChatSendResponse(
        chat=payload.chat,
        messages=payload.messages,
        reply=reply,
        web_debug=service.last_web_debug,
    )


@router.post("/chats/{chat_id}/generations", response_model=ChatGenerationStartResponse)
def start_chat_generation(
    chat_id: int,
    payload: ChatSendRequest,
    request: Request,
    store: StoreDependency,
) -> ChatGenerationStartResponse:
    """Start the next turn, of whichever kind the composer asked for.

    One entry point rather than two because from the thread's point of view the
    user did the same thing either way: they sent a message. What differs is
    what runs, not where it lands.
    """

    if not payload.prompt.strip():
        raise HTTPException(status_code=422, detail="Message content is required")
    chat = _get_required_chat(store, chat_id)
    with copy_errors():
        folder_copies.check_copy(chat_id, payload.chat_copy)
    _restore_if_archived(store, chat)
    # A message with no stated kind is a reply, never a run -- it must not start
    # something that edits files because an earlier turn in this chat did. The
    # composer always states its kind; this is the answer for everything that
    # does not, including the CLI and older clients.
    if payload.mode == "agent":
        signed_in(request)
        return _start_agent_turn(store, chat, payload)
    generation = _start_chat_generation(session_for(request), store, chat_id, payload)
    return ChatGenerationStartResponse(generation=_generation_read(generation))


def _apply_agent_settings(store: AppStore, chat: Chat, payload: ChatSendRequest) -> None:
    """Persist chips that moved in the same gesture as the message."""

    if payload.repo_id is not None:
        chat.repo_id = payload.repo_id or None
    if payload.agent_mode is not None:
        chat.agent_mode = payload.agent_mode
    if payload.agent_definition_id is not None:
        chat.agent_definition_id = payload.agent_definition_id or None
    if payload.executor is not None:
        chat.executor = payload.executor
    store.db.commit()


def _check_folder(chat: Chat, repo_id: str | None) -> dict | None:
    owned = folder_copies.of_chat(chat.id)
    if owned and owned["folder_repo_id"] != repo_id:
        raise HTTPException(400, "Leave this copy before choosing another folder.")
    if not owned and repo_id and not repos_store.get_repo(repo_id):
        raise HTTPException(400, "That folder is not available.")
    return owned


def _folder_choice(chat: Chat, payload: ChatSendRequest, *, waiting: bool = False) -> str | None:
    repo_id = chat.repo_id if payload.repo_id is None else payload.repo_id or None
    if (active_profile() or {}).get("is_guest"):
        return None
    with copy_errors():
        folder_copies.check_copy(chat.id, payload.chat_copy)
    owned = _check_folder(chat, repo_id)
    if owned and payload.folder_choice == "same":
        # Chosen before a message ahead of this one made the copy.
        raise HTTPException(
            400, "You chose to work in the folder itself, but this chat now works in a copy. "
            "Leave the copy first, or send this again to work in the copy."
        )
    if owned:
        return "copy"
    if not repo_id:
        return None
    if payload.folder_choice:
        return payload.folder_choice
    if folder_copies.folder_is_busy(repo_id, but_chat=chat.id):
        if waiting:
            return "copy"
        raise refusal(folder_copies.FolderChoice())
    return None


def _refuse_unusable_executor(
    chat: Chat, payload: ChatSendRequest, *, check_git: bool = True
) -> None:
    """Refuse an external turn at submit time, while it still costs nothing.

    Delegates to the shared preflight so this and the agent-session route cannot
    drift apart about what "runnable" means. Translated into a 400 here because
    the caller is a browser and the reason is actionable.
    """

    from app.services.external_agents.preflight import preflight
    from app.services.external_agents.types import ExternalAgentError

    # The *effective* settings, not the persisted ones: this runs before
    # `_apply_agent_settings` (deliberately -- nothing may be written until the
    # turn is known to be runnable), so a repository or engine chosen in the same
    # gesture as the message is still only on the payload.
    try:
        preflight(
            payload.executor or chat.executor or "neo",
            handoff=payload.handoff,
            check_git=check_git,
            repo_id=payload.repo_id if payload.repo_id is not None else chat.repo_id,
            mode=payload.agent_mode or chat.agent_mode or "normal",
        )
    except ExternalAgentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


TOO_LONG_FOR_A_TASK = (
    "This is too long for a task (at most 20,000 characters, attached files included). "
    "Say what is to be done in fewer words, or keep the text in a file and name it."
)


def _apps_blocked(chat: Chat) -> str:
    """Why whoever does this chat's tasks may not use the person's apps, or nothing."""

    from app.services.external_agents import auto

    if folder_copies.of_chat(chat.id):
        return "Leave the copy before asking Neo to use your apps."
    return auto.apps_blocked(
        chat.executor or auto.NEO, mode=chat.agent_mode or "normal", chat_id=chat.id,
        repo_id=chat.repo_id,
    )


def _hand_to_agent(db, chat: Chat, prompt: str) -> int:
    """Let the agent take over a message of an ordinary chat, which it can carry out.

    Its place in the conversation and its session are written here; it starts when this
    reply has let go of its slot, through the queue like every turn that waits.
    """

    from app.services.agent_core.service import MAX_OBJECTIVE, AgentCoreService
    from app.services.external_agents import auto

    if len(prompt) > MAX_OBJECTIVE:  # before a place is kept for a task that cannot start
        raise ValueError(TOO_LONG_FOR_A_TASK)
    db.commit()
    if folder_copies.of_chat(chat.id):
        raise ValueError("Leave the copy before asking Neo to use your apps.")
    anchor = ChatMessage(
        chat_id=chat.id, role="assistant", content="", response_kind="agent_run"
    )
    db.add(anchor)
    db.commit()
    mode, executor, handoff = chat.agent_mode or "normal", chat.executor or auto.NEO, None
    if executor == "auto":
        executor = auto.first(mode=mode, chat_id=chat.id, repo_id=chat.repo_id, apps=True)
        handoff = {"auto": True, "apps": True} if executor != auto.NEO else None
    session = AgentCoreService().create(
        _agent_request(chat, prompt, anchor.id, executor=executor, handoff=handoff), start=False
    )
    anchor.metadata_json = json.dumps({"agent_session_id": session.id}, sort_keys=True)
    db.commit()
    return anchor.id


def _agent_request(chat: Chat, prompt: str, anchor_id: int, **more):
    from app.services.agent_core.service import SessionCreate

    return SessionCreate(
        objective=prompt,
        mode=chat.agent_mode or "normal",
        repo_id=chat.repo_id,
        agent_definition_id=chat.agent_definition_id,
        disabled_tools=chat.disabled_tools or [],
        # Resolved here and carried on the session rather than read
        # again later, so every engine sees one answer and a toggle
        # flipped mid-run changes the next turn, not this one.
        skills=skills_resolver.effective_skills(chat.skill_overrides or {}),
        external_models=chat.external_models or {},
        external_efforts=chat.external_efforts or {},
        chat_id=chat.id,
        anchor_message_id=anchor_id,
        **more,
    )


def _start_agent_turn(
    store: AppStore,
    chat: Chat,
    payload: ChatSendRequest,
    *,
    apps: bool = False,
    waiting: bool = False,
    workflow: bool = False,
) -> ChatGenerationStartResponse:
    """Run the agent as a turn of this chat. ``apps``: the task is in the person's apps.

    The user's prompt is persisted the same way any message is, then an empty
    assistant row is written to hold the turn's place while the run works. That
    row is what the transcript draws the trace into and what the finished run
    writes its answer back onto, so an agent turn occupies one position in the
    conversation from the moment it starts rather than appearing at the end.
    """

    from app.services import waiting as waiting_store
    from app.services.agent_core import store as agent_store
    from app.services.agent_core.service import MAX_OBJECTIVE

    cleaned_prompt = payload.prompt.strip()
    if len(cleaned_prompt) > MAX_OBJECTIVE:
        raise HTTPException(status_code=400, detail=TOO_LONG_FOR_A_TASK)
    if payload.file_ids and (name := documents.still_reading(payload.file_ids, 20)):
        # A task is told everything at its start, so it cannot begin before that is there.
        raise HTTPException(
            status_code=409, detail=f"Neo is still reading {name}. Send this again in a moment"
        )
    if payload.client_request_id:
        # Checked before anything is written: a retried submit must not add a
        # second pair of rows to the transcript for one send.
        existing = agent_store.get_session_by_request(payload.client_request_id)
        if existing is not None:
            if existing["chat_id"] != chat.id:
                raise HTTPException(409, "This message belongs to another chat.")
            return ChatGenerationStartResponse(
                agent_session_id=str(existing["id"]),
                anchor_message_id=existing.get("anchor_message_id"),
            )

    # Before anything is written, for the same reason the retry check above is:
    # a refused turn that had already added the user row and the anchor would
    # leave the transcript holding half a turn that never runs.
    with _only_one_starting(store, chat.id):
        store.db.commit()
        choice = None if workflow or apps else _folder_choice(chat, payload, waiting=waiting)
        repo_id = chat.repo_id if payload.repo_id is None else payload.repo_id or None
        if (workflow or apps) and folder_copies.of_chat(chat.id):
            what = "starting a workflow" if workflow else "asking Neo to use your apps"
            raise HTTPException(400, f"Leave the copy before {what}.")
        if choice == "copy" and waiting_store.works_in(chat.id):
            raise HTTPException(400, "A workflow cannot use a chat's copy.")
        with copy_errors():
            if choice == "copy" and not folder_copies.of_chat(chat.id):
                folder_copies.check_copy(chat.id, payload.chat_copy)
                _apply_agent_settings(store, chat, payload)
                folder_copies.start(chat.id, repo_id)
            chat_copy = folder_copies.for_task(chat.id)
            folder_copies.check_copy(chat.id, payload.chat_copy)
        effective = payload.model_copy(update={"repo_id": chat_copy or repo_id})
        _refuse_unusable_executor(chat, effective)
        return _write_agent_turn(
            store, chat, payload, cleaned_prompt, apps=apps, chat_copy=chat_copy,
            ask_if_busy=not (
                choice or workflow or apps or (active_profile() or {}).get("is_guest")
            ),
        )


def _write_agent_turn(
    store: AppStore, chat: Chat, payload: ChatSendRequest, cleaned_prompt: str, *,
    apps: bool, chat_copy: str | None = None, ask_if_busy: bool = False,
) -> ChatGenerationStartResponse:
    """The rows of an agent's turn, and its start or its place in the queue."""

    from app.services.agent_core import store as agent_store
    from app.services.agent_core.service import (
        MAX_OBJECTIVE,
        AgentCoreService,
        AgentCoreValidationError,
    )

    _apply_agent_settings(store, chat, payload)
    objective, material = documents.for_a_task(cleaned_prompt, payload.file_ids, MAX_OBJECTIVE)
    asked = store.add_chat_message(
        chat.id,
        "user",
        cleaned_prompt,
        metadata={
            "client_request_id": payload.client_request_id,
            **({"files": material.kept} if material.kept else {}),
        },
    )
    store.rename_chat_from_prompt(chat.id, cleaned_prompt)
    anchor = store.add_chat_message(chat.id, "assistant", "", response_kind="agent_run")
    store.db.commit()

    executor = payload.executor or chat.executor or "neo"
    handoff = {"preset": payload.handoff} if payload.handoff else None
    if executor == "auto" and not handoff:
        from app.services.external_agents import auto

        executor = auto.first(
            mode=chat.agent_mode or "normal", chat_id=chat.id,
            repo_id=chat_copy or chat.repo_id, apps=apps
        )
        if executor != auto.NEO:
            handoff = {"auto": True, "apps": apps}
    elif handoff:
        # A chain names its own executors per step, so the chat's single-executor
        # setting does not decide anything here. Recorded as the first step's
        # engine purely so the session row is never a lie about who ran.
        from app.services.external_agents.chain import preset_steps

        try:
            executor = preset_steps(payload.handoff)[0].executor
        except Exception as exc:
            anchor.content = str(exc)
            anchor.response_kind = "agent_error"
            store.db.commit()
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        session = AgentCoreService().create(
            _agent_request(
                chat, objective, anchor.id, executor=executor, handoff=handoff,
                client_request_id=payload.client_request_id,
            ),
            start=False, chat_copy=chat_copy, ask_if_busy=ask_if_busy,
        )
        # An agent turn is the heaviest kind there is, so a cap that ignored it
        # would not be a cap. Decided under the lock for the same reason a plain
        # turn is: the slot has to still be free when it is taken.
        with _ADMISSION_LOCK:
            admitted = _free_slots() > 0
            queue_reason = "concurrency_cap"
            if admitted and (executor in EXTERNAL_EXECUTORS or handoff):
                # The external sub-cap, applied only to the turns it governs so a
                # local turn is never delayed by an external backlog.
                if _external_free_slots() <= 0:
                    admitted = False
                    queue_reason = "external_cap"
            if admitted:
                agent_worker.start(session.id)
        if not admitted:
            # Through the agent store rather than chat_events directly, so the
            # record lands in both logs and carries the anchor -- which is what
            # lets the placeholder in the transcript say "Queued" instead of
            # sitting blank until a slot opens.
            agent_store.append_event(
                session.id,
                agent_events.QUEUED,
                {
                    "reason": queue_reason,
                    "limit": (
                        chat_prefs.max_concurrent_external_turns()
                        if queue_reason == "external_cap"
                        else chat_prefs.max_concurrent_turns()
                    ),
                },
            )
    except (AgentCoreValidationError, CopyError) as exc:
        if isinstance(exc, CopyError):
            store.db.delete(anchor)
            store.db.delete(asked)
            store.db.commit()
            raise refusal(exc) from exc
        # The turn never started, so the placeholder would sit empty forever.
        # Saying why in the row itself keeps the refusal in the conversation
        # where it was asked for.
        anchor.content = str(exc)
        anchor.response_kind = "agent_error"
        store.db.commit()
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    anchor.metadata_json = json.dumps({"agent_session_id": session.id}, sort_keys=True)
    store.db.commit()
    _remember_from_task(
        store.db, chat, payload, cleaned_prompt, asked.id, anchor.id, executor
    )
    return ChatGenerationStartResponse(
        agent_session_id=session.id,
        anchor_message_id=anchor.id,
    )


def _remember_from_task(
    db,
    chat: Chat,
    payload: ChatSendRequest,
    prompt: str,
    message_id: int,
    anchor_id: int,
    engine: str,
) -> None:
    """Save what the person said about themselves in a task, whichever engine does the task.

    From their own words only, and never at the cost of the task itself.
    """

    try:
        if payload.memory_enabled and not payload.memory_incognito and choices.on():
            if turn_may_contain_memory(prompt) and would_need_a_yes(engine):
                agent_store.note_on_anchor(anchor_id, "memory_plan", "ask")
        service = _generation_service(
            db,
            chat,
            payload.llm_id,
            memory_enabled=payload.memory_enabled,
            memory_incognito=payload.memory_incognito,
            asked="agent" if engine == "neo" else engine,
        )
        # Written down before it starts, like that of a reply: a later turn goes by it when
        # Neo stops first, or when the message has to wait for its own model.
        agent_store.note_on_anchor(
            anchor_id, "memory_extraction", service._extraction_planned(message_id)
        )
        service._extract_after_response(
            prompt,
            chat_id=chat.id,
            message_id=message_id,
            assistant_message_id=anchor_id,
            history=[],
            transport="sync",
        )
    except Exception:  # noqa: BLE001
        _CHAT_LOG.exception("memory_after_task_failed chat_id=%s", chat.id)


#: How long a chat tail waits for new events before closing. The browser
#: reconnects with its last sequence number, so a close costs nothing and keeps
#: a stalled connection from holding a worker thread forever.
CHAT_STREAM_IDLE_TIMEOUT = 90.0
CHAT_STREAM_POLL_INTERVAL = 0.25


@router.get("/chats/{chat_id}/events")
def stream_chat_events(
    chat_id: int,
    store: StoreDependency,
    after: int = 0,
) -> StreamingResponse:
    """Tail one chat's live log as newline-delimited JSON.

    This is the single live transport for a thread, whichever kind of turn is
    producing: the generation worker and the agent loop both append here, so a
    browser watching a conversation that answers a question and then goes and
    edits files holds one connection with one cursor.

    Streaming and resumption are the same mechanism, as they already were for a
    run: the log is append-only with a monotonic sequence, so a reload asks for
    everything after the last sequence it saw and misses nothing.

    The browser no longer uses this: it holds one ``/chat-events`` tail over
    every conversation, because a tail per chat would need a connection and a
    threadpool slot per chat.  This remains the single-chat variant, for a
    client that wants exactly one -- and it is the one that rewinds into a run
    parked on an approval, because asking for that chat is a request for that
    run.
    """

    _get_required_chat(store, chat_id)

    def generate():
        cursor = max(0, after)
        idle_since = time.monotonic()
        while True:
            if shutdown.requested():
                yield shutdown.SHUTDOWN_LINE
                return
            seen = chat_events.event_counter()
            batch = chat_events.list_events(chat_id, after=cursor)
            for event in batch:
                cursor = event["seq"]
                yield json.dumps(event, default=str) + "\n"
                if event["type"] in agent_events.TERMINAL_EVENTS:
                    return
            if batch:
                idle_since = time.monotonic()
                continue
            if not chat_events.has_active_turn(chat_id):
                # Nothing is generating, so nothing will arrive. A chat has no
                # terminal state of its own; this stands in for one.
                yield json.dumps({"type": "idle", "seq": cursor}) + "\n"
                return
            if time.monotonic() - idle_since > CHAT_STREAM_IDLE_TIMEOUT:
                yield json.dumps({"type": "idle", "seq": cursor}) + "\n"
                return
            chat_events.wait_for_events(seen, CHAT_STREAM_POLL_INTERVAL)
            yield shutdown.NOTHING_YET

    return StreamingResponse(generate(), media_type="application/x-ndjson")


#: How often a held-open tail drains the waiting queue. This is the path that
#: covers what the finishing worker cannot: an agent turn ending (its worker
#: cannot call into the routes layer without an import cycle), a restart that
#: left rows queued, and the cap being raised in Settings while turns wait.
QUEUE_PUMP_INTERVAL = 2.0


@router.get("/chat-events")
def stream_all_chat_events(request: Request, after: int | None = None) -> StreamingResponse:
    """Tail every chat in the profile as newline-delimited JSON.

    One connection carries all of them, and that is the point.  ``seq`` is the
    log's ``INTEGER PRIMARY KEY``, so it is monotonic across the whole profile
    and a single cursor orders every conversation; the reader routes each record
    by its ``chat_id``.  A tail per running chat would instead cost a connection
    and one of the server's forty threadpool slots each, and browsers only allow
    about six connections to an origin -- four background chats would have
    starved the sidebar and every other request in the app.

    Deliberately **not** named ``/chats/events``: ``/chats/{chat_id}`` matches
    first and would reject it as a malformed id.

    Also deliberately without a store dependency.  The per-chat tail takes one
    only to check that its chat exists; this has no chat to check, and not
    taking it means a ninety-second connection no longer pins a request-scoped
    database session open for its whole life.
    """

    profile = session_for(request)
    storage = active_profile_storage_dir.get()

    def generate():
        # ``after`` omitted means "you decide", and the answer comes back on the
        # stream rather than in a prior request: computing the start and
        # subscribing are then one act, with no window between them for an event
        # to slip through unseen.
        cursor = chat_events.live_stream_start() if after is None else max(0, after)
        if after is None:
            yield json.dumps({"type": "cursor", "seq": cursor}) + "\n"
        idle_since = time.monotonic()
        told = chat_events.news_start()
        last_pump = 0.0
        with chat_events.event_reader() as read_events:
            while True:
                if shutdown.requested():
                    yield shutdown.SHUTDOWN_LINE
                    return
                seen = chat_events.event_counter()
                news, told = chat_events.news_after(told, storage)
                for event in news:
                    yield json.dumps(event, default=str) + "\n"
                batch = read_events(after=cursor)
                for event in batch:
                    cursor = event["seq"]
                    yield json.dumps(event, default=str) + "\n"
                if batch:
                    idle_since = time.monotonic()
                    continue
                # Unlike the per-chat tail, this one closes on neither a terminal
                # event nor an idle profile.  A terminal event belongs to one chat
                # and the others are still going.  And closing the moment nothing is
                # active would spin: the client reconnects 400ms later, so an idle
                # profile would reopen this connection twice a second forever.  The
                # idle timeout alone ends it, which is one reconnect every 90s.
                if time.monotonic() - idle_since > CHAT_STREAM_IDLE_TIMEOUT:
                    yield json.dumps({"type": "idle", "seq": cursor}) + "\n"
                    return
                now = time.monotonic()
                if profile is not None and now - last_pump > QUEUE_PUMP_INTERVAL:
                    last_pump = now
                    if storage and not Path(storage).exists():
                        # The profile was deleted while this tail was open. Its
                        # session is revoked, so end rather than poll a database
                        # that no longer exists.
                        yield json.dumps({"type": "idle", "seq": cursor}) + "\n"
                        return
                    _pump_turn_queue(profile, patient=False)
                # Wakes as soon as this process writes an event; the interval
                # remains the most it waits, for writers elsewhere.
                chat_events.wait_for_events(seen, CHAT_STREAM_POLL_INTERVAL)
                yield shutdown.NOTHING_YET

    return StreamingResponse(generate(), media_type="application/x-ndjson")


@router.get("/chats/{chat_id}/messages/{message_id}/file")
def message_as_file(
    chat_id: int, message_id: int, store: StoreDependency, kind: Literal["word", "excel"]
) -> Response:
    """An answer as a Word document, or its tables as an Excel file."""

    chat = _get_required_chat(store, chat_id)
    message = store.db.get(ChatMessage, message_id)
    if message is None or message.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Message not found")
    made = (answer_files.word if kind == "word" else answer_files.excel)(message.content or "")
    if made is None:
        raise HTTPException(status_code=422, detail="There is no table in this answer.")
    name = f"{answer_files.named(chat.title or '')}.{'docx' if kind == 'word' else 'xlsx'}"
    return Response(
        made,
        media_type=answer_files.WORD if kind == "word" else answer_files.EXCEL,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
    )


@router.get("/chats/{chat_id}/messages/{message_id}/memory")
def message_memory(
    chat_id: int, message_id: int, store: StoreDependency
) -> dict[str, str | list[str]]:
    """How looking for memories after a reply ended, or that it has not yet."""

    message = store.db.get(ChatMessage, message_id)
    if message is None or message.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Message not found")
    state = _json_object(message.metadata_json).get("memory_extraction")
    found = state if isinstance(state, dict) else {}
    said = {key: str(found[key]) for key in ("status", "notice") if found.get(key)}
    asks = found.get("asks")
    return said | ({"asks": [str(one) for one in asks]} if isinstance(asks, list) else {})


@router.get("/chats/{chat_id}/generations/active", response_model=ChatGenerationRead | None)
def active_chat_generation(
    chat_id: int,
    request: Request,
    store: StoreDependency,
) -> ChatGenerationRead | None:
    _get_required_chat(store, chat_id)
    ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
    generation = store.db.scalar(
        select(ChatGeneration)
        .where(ChatGeneration.chat_id == chat_id, ChatGeneration.status.in_(("queued", "running")))
        .order_by(ChatGeneration.created_at.desc())
    )
    if generation is not None:
        _recover_generation(session_for(request), store, generation)
        store.db.refresh(generation)
    return _generation_read(generation) if generation is not None else None


@router.get("/chats/{chat_id}/generations/{generation_id}", response_model=ChatGenerationRead)
def get_chat_generation(
    chat_id: int,
    generation_id: str,
    request: Request,
    store: StoreDependency,
) -> ChatGenerationRead:
    _get_required_chat(store, chat_id)
    ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
    generation = store.db.get(ChatGeneration, generation_id)
    if generation is None or generation.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Chat generation not found")
    _recover_generation(session_for(request), store, generation)
    store.db.refresh(generation)
    return _generation_read(generation)


@router.post(
    "/chats/{chat_id}/generations/{generation_id}/cancel", response_model=ChatGenerationRead
)
def cancel_chat_generation(
    chat_id: int,
    generation_id: str,
    request: Request,
    store: StoreDependency,
) -> ChatGenerationRead:
    """Stop an in-flight response.

    Flipping the row out of "running" is enough: every worker write is guarded by a lease
    that requires that status, so the worker gives up at its next event rather than being
    killed mid-write.
    """
    _get_required_chat(store, chat_id)
    ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
    generation = store.db.get(ChatGeneration, generation_id)
    if generation is None or generation.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Chat generation not found")
    _stop_generation(session_for(request), store, generation)
    return _generation_read(generation)


def _stop_generation(profile: dict | None, store: AppStore, generation: ChatGeneration) -> None:
    """Stop a reply that is queued or being written, and give its place to the next."""

    chat_id, generation_id = generation.chat_id, generation.id
    if generation.status in {"queued", "running"}:
        generation.status = "cancelled"
        generation.status_detail = "Stopped"
        generation.completed_at = datetime.now(UTC)
        for name, value in _told_by_messages(store.db, generation_id, None).items():
            setattr(generation, name, value)
        store.db.commit()
        store.db.refresh(generation)
        # Its slot comes back now rather than when the worker lets go, which
        # can be as long as the provider takes to answer.
        with _GENERATION_THREADS_LOCK:
            if generation_id in _GENERATION_THREADS:
                _RELEASED_GENERATIONS.add(generation_id)
            stops = _GENERATION_STOPS.get(generation_id)
        if stops is not None:
            # The worker notices the row at its next event, which a model still
            # reading the prompt does not send: stop its model call directly too.
            stops.stop()
        # The worker will notice at its next event, but it may be blocked on the
        # provider for a while yet. Saying so here is what makes Stop feel like
        # it stopped something.
        chat_events.append(
            chat_id,
            agent_events.RUN_CANCELLED,
            {
                "reply": _LIVE_REPLIES.original((generation.id, "partial_response"))
                or generation.partial_response
                or ""
            },
            generation_id=generation.id,
        )
        # Stopping a turn frees its slot, so whatever was waiting behind it should
        # start now rather than when something else happens to pump. A cancelled
        # *queued* turn never had a worker, so its own `finally` will never run --
        # this is the only prompt drain it gets.
        if profile is not None:
            try:
                _pump_turn_queue(profile)
            except Exception:
                _GENERATION_LOG.exception("Draining the turn queue failed after a cancel")


@router.post("/chats/{chat_id}/messages/stream")
def stream_chat_message(
    chat_id: int,
    request: ChatSendRequest,
    http_request: Request,
    store: StoreDependency,
) -> StreamingResponse:
    chat = _get_required_chat(store, chat_id)
    rule_result = RuleResolver().resolve(
        RuleResolveRequest(
            context_type="chat",
            context_id=str(chat_id),
            project_id=str(chat.project_id) if chat.project_id is not None else None,
        )
    )
    route_name = RuleResolver.route_name(rule_result, "chat", "chat")
    service = _chat_service(
        store.db,
        session_for(http_request),
        request_id=f"chat-stream:{chat_id}:{uuid.uuid4()}",
        ollama=_llm_client(request.llm_id, route_name, effort=request.effort or chat.effort),
        rule_result=rule_result,
        memory_enabled=request.memory_enabled,
        memory_incognito=request.memory_incognito,
        image_ids=request.image_ids,
        file_ids=request.file_ids,
        active_project_id=str(chat.project_id) if chat.project_id is not None else None,
        effort=request.effort or chat.effort,
        asked=route_name,
    )

    said_before = _said_before(store.db, chat_id)

    def events():
        try:
            for event in _in_conversation(
                lambda: service.stream_message(
                    chat_id,
                    request.prompt,
                    timezone=request.timezone,
                    locale=request.locale,
                ),
                request.prompt,
                *said_before,
            ):
                yield json.dumps(event, default=str) + "\n"
        except Exception as exc:
            _status_code, _status_detail, detail = _chat_failure(exc, request.llm_id)
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "detail": detail,
                        "web_debug": service.last_web_debug,
                    }
                )
                + "\n"
            )

    return StreamingResponse(events(), media_type="application/x-ndjson")


@router.patch("/chats/{chat_id}/messages/{message_id}", response_model=ChatMessageRead)
def update_chat_message(
    chat_id: int,
    message_id: int,
    request: ChatMessageUpdateRequest,
    http_request: Request,
    store: StoreDependency,
) -> ChatMessageRead:
    _get_required_chat(store, chat_id)
    message = store.db.get(ChatMessage, message_id)
    if message is None or message.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Message not found")
    if message.role != "user":
        raise HTTPException(status_code=400, detail="Only user messages can be edited")
    cleaned = request.content.strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="Message content is required")
    settings = _tidying_settings()
    profile = session_for(http_request)
    use_memory = (
        profile is not None
        and settings.memory_enabled
        and not settings.memory_incognito
        and request.memory_enabled
        and not request.memory_incognito
    )
    # Built *before* this request writes anything. Building the runtime may run
    # the profile's memory migration on its own connection with BEGIN IMMEDIATE;
    # done after the supersede UPDATE below, that waited on the write lock this
    # very request already held, and failed after the full busy timeout.
    runtime = _tidying_runtime(profile) if use_memory else None
    try:
        _supersede_generations_for_messages(store.db, chat_id, [message_id])
        if runtime is not None:
            _detach_sources_for_message(runtime, store.db, message_id, reason="replacement")
        message = store.update_chat_message_content(message_id, cleaned)
        store.db.commit()
    except OperationalError as exc:
        store.db.rollback()
        _CHAT_LOG.warning("chat_message_edit_busy chat=%s message=%s", chat_id, message_id)
        raise HTTPException(
            status_code=503,
            detail="Neo is busy saving. Try the edit again in a moment.",
        ) from exc
    except Exception as exc:
        store.db.rollback()
        _CHAT_LOG.warning(
            "chat_message_edit_failed chat=%s message=%s", chat_id, message_id, exc_info=exc
        )
        raise HTTPException(
            status_code=500,
            detail="The message could not be updated safely.",
        ) from exc
    store.db.refresh(message)
    return _chat_message_read(message)


@router.post(
    "/chats/{chat_id}/messages/{message_id}/rerun",
    response_model=ChatGenerationStartResponse,
)
def rerun_edited_chat_message(
    chat_id: int,
    message_id: int,
    payload: ChatSendRequest,
    request: Request,
    store: StoreDependency,
    discard: str | None = None,
) -> ChatGenerationStartResponse:
    _get_required_chat(store, chat_id)
    ChatGeneration.__table__.create(bind=store.db.get_bind(), checkfirst=True)
    if payload.client_request_id:
        existing_generation = store.db.scalar(
            select(ChatGeneration).where(
                ChatGeneration.chat_id == chat_id,
                ChatGeneration.client_request_id == payload.client_request_id,
            )
        )
        if existing_generation is not None:
            _recover_generation(session_for(request), store, existing_generation)
            return ChatGenerationStartResponse(generation=_generation_read(existing_generation))
    message = store.db.get(ChatMessage, message_id)
    if message is None or message.chat_id != chat_id:
        raise HTTPException(status_code=404, detail="Message not found")
    if message.role != "user":
        raise HTTPException(status_code=400, detail="Only user messages can be edited")
    cleaned = payload.prompt.strip()
    if not cleaned:
        raise HTTPException(status_code=422, detail="Message content is required")
    messages_after = list(
        store.db.scalars(
            select(ChatMessage).where(
                ChatMessage.chat_id == chat_id,
                ChatMessage.id > message_id,
            )
        )
    )
    if payload.only_last:
        _refuse_if_it_went_on(store, chat_id, message_id, cleaned)
    affected_message_ids = [message_id, *(item.id for item in messages_after)]
    with copy_errors():
        folder_copies.keep_what_hangs_on(chat_id, affected_message_ids, discard)
    settings = _tidying_settings()
    profile = session_for(request)
    memory_active = bool(
        profile is not None
        and settings.memory_enabled
        and not settings.memory_incognito
        and payload.memory_enabled
        and not payload.memory_incognito
    )
    if payload.only_last:
        # The same question once more: nothing of it is written, and no try of another window
        # is ended for it.
        generation = _start_chat_generation(
            profile, store, chat_id, payload, user_message_id=message_id
        )
        return ChatGenerationStartResponse(generation=_generation_read(generation))
    # Before anything is written here: the first time, it sets up memory's own tables.
    runtime = _tidying_runtime(profile) if memory_active else None
    _supersede_generations_for_messages(store.db, chat_id, affected_message_ids)
    if runtime is not None:
        for later_message in messages_after:
            if later_message.role == "user":
                _detach_sources_for_message(runtime, store.db, later_message.id, reason="deletion")
        _detach_sources_for_message(runtime, store.db, message_id, reason="replacement")
    message.content = cleaned
    store.db.execute(
        delete(ChatMessage).where(
            ChatMessage.chat_id == chat_id,
            ChatMessage.id > message_id,
        )
    )
    generation = _start_chat_generation(
        session_for(request),
        store,
        chat_id,
        payload,
        user_message_id=message_id,
    )
    folder_copies.take_back(chat_id, affected_message_ids[1:])
    return ChatGenerationStartResponse(generation=_generation_read(generation))


@router.post("/chats/{chat_id}/fork", response_model=ChatRead, status_code=status.HTTP_201_CREATED)
def fork_chat(chat_id: int, request: ChatForkRequest, store: StoreDependency) -> ChatRead:
    """Branch a conversation into a new, independent chat.

    The fork keeps the conversation up to the chosen message. A chat working in a
    copy passes on the choice to work in a copy, without sharing its files or undo.
    """

    chat = _get_required_chat(store, chat_id)
    messages = store.list_chat_messages(chat_id)
    try:
        cut = next(
            index for index, message in enumerate(messages) if message.id == request.message_id
        )
    except StopIteration:
        raise HTTPException(status_code=404, detail="Message not found in this chat.") from None
    copied = messages[: cut + 1]
    copied_ids = {message.id for message in copied}

    from app.services.agent_core import store as agent_store

    sessions_by_anchor = {
        row["anchor_message_id"]: row
        for row in agent_store.sessions_for_chat(chat_id)
        if row.get("anchor_message_id")
    }
    still_running = [
        row
        for anchor_id, row in sessions_by_anchor.items()
        if anchor_id in copied_ids and row["status"] in _ACTIVE_AGENT_STATUSES
    ]
    if still_running:
        raise HTTPException(
            status_code=400,
            detail="This run hasn't finished yet, so this conversation can't be forked past it.",
        )

    owned = folder_copies.of_chat(chat_id)
    new_chat = store.add(
        Chat(
            title=(f"{chat.title} (fork)")[:160],
            project_id=chat.project_id,
            repo_id=chat.repo_id,
            agent_mode=chat.agent_mode,
            agent_definition_id=chat.agent_definition_id,
            disabled_tools=list(chat.disabled_tools or []),
        )
    )
    if owned:
        # Record the intent with the fork itself. The first task refills a resting copy.
        params = {
            "id": agent_store.new_id(), "chat": new_chat.id, "folder": owned["folder_repo_id"],
            "path": owned["folder_path"], "now": agent_store.now_iso(),
        }
        store.db.execute(text(
            "INSERT INTO workspace_repos (id, name, original_path, workspace_path, access,"
            " status, created_at, updated_at) SELECT :id, name, 'copy:' || :id, :work,"
            " 'copy', 'ready', :now, :now FROM workspace_repos WHERE id = :folder"
        ), {**params, "work": str(folder_copies._work(params["id"]))})
        store.db.execute(text(
            "INSERT INTO workspace_copies (id, chat_id, folder_repo_id, folder_path,"
            " folder_identity, state, left_out_json, process, created_at)"
            " VALUES (:id, :chat, :folder, :path, '[]', 'resting', :note, '', :now)"
        ), {**params, "note": json.dumps({"fork": True})})
    id_map: dict[int, int] = {}
    for message in copied:
        clone = store.add(
            ChatMessage(
                chat_id=new_chat.id,
                role=message.role,
                content=message.content,
                prompt_tokens=message.prompt_tokens,
                completion_tokens=message.completion_tokens,
                total_tokens=message.total_tokens,
                duration_ms=message.duration_ms,
                thinking=message.thinking,
                response_kind=message.response_kind,
                provider_name=message.provider_name,
                model_name=message.model_name,
                route_name=message.route_name,
                finish_reason=message.finish_reason,
                trace_id=message.trace_id,
                metadata_json=derived_metadata(
                    message.metadata_json, Label.private(f"chat:{new_chat.id}")
                ),
                # A generation row is durable worker state for the original
                # chat's own turn; the copy has no execution to resume, and the
                # unique index on generation_id would collide on a literal copy.
                generation_id=None,
                created_at=message.created_at,
            )
        )
        if owned and message.id in sessions_by_anchor:
            metadata = _json_object(clone.metadata_json)
            metadata.pop("agent_session_id", None)
            metadata.pop("thread_id", None)
            clone.metadata_json = json.dumps(metadata)
        id_map[message.id] = clone.id
    store.db.commit()
    store.db.refresh(new_chat)

    # Best-effort: the agent-core session store is a separate SQLite database
    # from the chat ORM above, so this cannot share one transaction with it.
    # A clone that fails here still leaves a complete, readable chat behind --
    # that turn simply renders without a trace/diff, matching how AgentTurn
    # already handles an anchor with no session.
    from app.services.agent_core.service import AgentCoreService

    service = AgentCoreService()
    for old_anchor_id, session_row in sessions_by_anchor.items():
        new_anchor_id = id_map.get(old_anchor_id)
        if new_anchor_id is None:
            continue
        try:
            cloned = service.clone_for_fork(
                str(session_row["id"]), chat_id=new_chat.id, anchor_message_id=new_anchor_id
            )
            if owned:
                agent_store.set_anchor_session(new_anchor_id, cloned.id)
        except Exception:
            _CHAT_LOG.exception("Failed to clone agent session %s for fork", session_row["id"])

    return ChatRead.model_validate(new_chat)


#: How many of a chat's most recent messages compaction always leaves untouched.
#: Matches both chat_history_turns' default and agent_core/context.py's
#: KEEP_RECENT without coupling to either -- this governs which persisted rows
#: survive a compact, not what one prompt sends to the model.
COMPACT_KEEP_RECENT = 8

_COMPACT_SUMMARY_SYSTEM_PROMPT = (
    "You compress an earlier portion of a conversation into a compact, faithful "
    "summary so the conversation can continue with less context. Preserve concrete "
    "facts, decisions, names, numbers, code identifiers, file paths, and any "
    "commitments made -- anything a later reply might need to stay consistent. Do "
    "not add commentary or claim actions were taken that were not. Write it as "
    "neutral third-person notes, not as a new reply in the conversation. Keep it "
    "under roughly 400 words."
)


@router.post("/chats/{chat_id}/compact", response_model=ChatCompactResponse)
def compact_chat(
    chat_id: int, request: ChatCompactRequest, store: StoreDependency
) -> ChatCompactResponse:
    """Fold the older part of a conversation into one summary message.

    The most recent ``COMPACT_KEEP_RECENT`` messages, and any message that
    anchors an agent run, are left untouched -- deleting an anchor would
    permanently orphan that run's tool-call trace, diff and undo. Everything
    else older is summarized by the model and replaced with a single assistant
    message carrying ``response_kind="compaction_summary"``.
    """

    chat = _get_required_chat(store, chat_id)

    active_generation = store.db.scalar(
        select(ChatGeneration).where(
            ChatGeneration.chat_id == chat_id,
            ChatGeneration.status.in_(("queued", "running")),
        )
    )
    if active_generation is not None:
        raise HTTPException(status_code=409, detail="A response is still generating for this chat.")

    from app.services.agent_core import store as agent_store

    sessions = agent_store.sessions_for_chat(chat_id)
    if any(row["status"] in _ACTIVE_AGENT_STATUSES for row in sessions):
        raise HTTPException(
            status_code=409, detail="An agent run is still in progress for this chat."
        )

    messages = store.list_chat_messages(chat_id)

    def _no_op() -> ChatCompactResponse:
        return ChatCompactResponse(
            chat=ChatRead.model_validate(chat),
            summary_message=None,
            compacted_message_count=0,
            kept_message_count=len(messages),
        )

    if not messages:
        return _no_op()

    candidates = messages[:-COMPACT_KEEP_RECENT] if len(messages) > COMPACT_KEEP_RECENT else []
    to_keep = messages[-COMPACT_KEEP_RECENT:]
    if not candidates:
        return _no_op()

    anchor_ids = {row["anchor_message_id"] for row in sessions if row.get("anchor_message_id")}
    to_summarize = [message for message in candidates if message.id not in anchor_ids]
    preserved_ids = [message.id for message in candidates if message.id in anchor_ids]
    if not to_summarize:
        return _no_op()

    transcript = "\n\n".join(
        f"{message.role.upper()}: {message.content}" for message in to_summarize
    )
    transcript = transcript[-120_000:]
    summary_label = joined_rows(to_summarize)
    try:
        client = get_llm_client(request.llm_id, num_predict=900, timeout=180, route_name="chat")
        result = client.chat_with_metadata(
            [
                LLMMessage(
                    role="system",
                    content=_COMPACT_SUMMARY_SYSTEM_PROMPT,
                    source_label=public("builtin:chat_compaction"),
                ),
                LLMMessage(
                    role="user",
                    content=f"{transcript}\n\nSummarize the conversation above.",
                    source_label=summary_label,
                ),
            ],
            temperature=0.2,
            num_predict=900,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail="Could not generate a summary right now; nothing was changed."
        ) from exc

    summary = store.add(
        ChatMessage(
            chat_id=chat_id,
            role="assistant",
            content=result.content,
            prompt_tokens=result.prompt_tokens,
            completion_tokens=result.completion_tokens,
            total_tokens=result.total_tokens,
            duration_ms=result.duration_ms,
            response_kind="compaction_summary",
            provider_name=result.provider_name,
            model_name=result.model_name,
            route_name=result.route_name or "chat",
            finish_reason=result.finish_reason,
            metadata_json=json.dumps(
                {
                    "compacted_message_ids": [message.id for message in to_summarize],
                    "compacted_message_count": len(to_summarize),
                    "kept_message_ids": [message.id for message in to_keep],
                    "preserved_agent_anchor_ids": preserved_ids,
                    "source_label": to_json(summary_label),
                },
                sort_keys=True,
            ),
            created_at=to_summarize[-1].created_at,
        )
    )
    # ChatGeneration.user_message_id/assistant_message_id are real FKs with
    # ondelete="SET NULL", and PRAGMA foreign_keys=ON is set on every connection
    # (app/db/session.py), so SQLite nulls those out on delete -- no cleanup
    # needed here. ChatEvent.message_id has no FK and is only ever read live
    # during an active generation (blocked above), so it going stale is harmless.
    store.db.execute(
        delete(ChatMessage).where(
            ChatMessage.chat_id == chat_id,
            ChatMessage.id.in_([message.id for message in to_summarize]),
        )
    )
    store.db.commit()
    store.db.refresh(summary)
    store.db.refresh(chat)

    return ChatCompactResponse(
        chat=ChatRead.model_validate(chat),
        summary_message=_chat_message_read(summary),
        compacted_message_count=len(to_summarize),
        kept_message_count=len(to_keep) + len(preserved_ids),
    )


@router.patch("/chats/{chat_id}", response_model=ChatRead)
def update_chat(chat_id: int, request: ChatUpdateRequest, store: StoreDependency) -> ChatRead:
    chat = _get_required_chat(store, chat_id)
    if request.title is not None:
        chat = store.rename_chat(chat_id, request.title)
    if request.pinned is not None:
        chat = store.set_chat_pinned(chat_id, request.pinned)
    if request.archived is not None:
        chat = store.set_chat_archived(chat_id, request.archived)
    # An empty string clears the workspace, which is a real choice ("stop
    # pointing this conversation at a folder") and distinct from not saying.
    if request.repo_id is not None:
        _check_folder(chat, request.repo_id or None)
        chat.repo_id = request.repo_id or None
    if request.agent_mode is not None:
        chat.agent_mode = request.agent_mode
    if request.agent_definition_id is not None:
        chat.agent_definition_id = request.agent_definition_id or None
    if request.disabled_tools is not None:
        chat.disabled_tools = request.disabled_tools
    if request.skill_overrides is not None:
        chat.skill_overrides = request.skill_overrides
    if request.effort is not None:
        chat.effort = request.effort
    if request.executor is not None:
        chat.executor = request.executor
    if request.external_models is not None:
        chat.external_models = request.external_models
    if request.external_efforts is not None:
        chat.external_efforts = request.external_efforts
    store.db.commit()
    store.db.refresh(chat)
    return ChatRead.model_validate(chat)


@router.get("/chats/{chat_id}/tools", response_model=ChatToolsRead)
def list_chat_tools(chat_id: int, store: StoreDependency) -> ChatToolsRead:
    """List Neo's tool preferences and availability for this chat."""

    chat = _get_required_chat(store, chat_id)
    from app.services.agent_core.tools.connectors import chat_tools_catalog
    from app.services.agent_core.tools.registry import ToolRegistry
    from app.services.agent_core.workspace import has_workspace, is_live

    has_repo = has_workspace(chat.repo_id)
    catalog = chat_tools_catalog(
        ToolRegistry(),
        set(chat.disabled_tools or []),
        mode=chat.agent_mode or "normal",
        has_repo=has_repo,
        live=has_repo and is_live(chat.repo_id),
        skills=skills_resolver.effective_skills(chat.skill_overrides or {}),
    )
    return ChatToolsRead(tools=catalog)


@contextlib.contextmanager
def _deleting(store: AppStore, ids: list[int], discard: str | None) -> Iterator[int]:
    keys = {(_slot_profile(), chat_id) for chat_id in ids}
    with _ADMISSION_LOCK:
        if keys & _STARTING:
            raise HTTPException(409, "A task is starting. Try again in a moment.")
        _STARTING.update(keys)
    try:
        store.db.commit()
        with copy_errors():
            folder_copies.leave(ids, discard=discard, deleting=True)
        yield _end_agent_runs(ids)
        store.db.commit()
        agent_store.delete_runs_of_gone_chats()
        empty_log(store.db)
    finally:
        with _ADMISSION_LOCK:
            _STARTING.difference_update(keys)


@router.delete("/chats/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chat(
    chat_id: int,
    request: Request,
    store: StoreDependency,
    memory_enabled: bool = True,
    memory_incognito: bool = False,
    discard: str | None = None,
) -> Response:
    _get_required_chat(store, chat_id)
    profile = session_for(request)
    with _deleting(store, [chat_id], discard) as ended:
        settings = _tidying_settings()
        if (
            profile is not None
            and settings.memory_enabled
            and not settings.memory_incognito
            and memory_enabled
            and not memory_incognito
        ):
            # Collect the work first: building the runtime probes the configured model, so
            # a chat with no user messages must not pay for a loop body that never runs.
            user_messages = [
                message for message in store.list_chat_messages(chat_id) if message.role == "user"
            ]
            if user_messages:
                runtime = _tidying_runtime(profile)
                for message in user_messages:
                    _detach_sources_for_message(runtime, store.db, message.id, reason="deletion")
        store.delete_chat(chat_id)
    if ended and profile is not None:
        _pump_turn_queue(profile)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _end_agent_runs(chat_ids: list[int]) -> int:
    """Stop what an agent still does in these chats, or asks there: nobody could see it any
    more, or answer. Returns how many were stopped."""

    going = [
        str(run["id"])
        for chat_id in chat_ids
        for run in agent_store.sessions_for_chat(chat_id)
        if run["status"] in agent_store.ACTIVE_STATUSES
    ]
    if going:
        from app.services.agent_core.service import AgentCoreService

        for session_id in going:
            AgentCoreService().cancel(session_id)
    return len(going)


def _list_chat_projects(store: StoreDependency) -> list[ProjectRead]:
    return [
        ProjectRead.model_validate(project) for project in store.list_projects(ProjectStatus.ACTIVE)
    ]


def _create_chat_project(request: ProjectCreateRequest, store: StoreDependency) -> ProjectRead:
    cleaned = " ".join(request.name.split())
    if not cleaned:
        raise HTTPException(status_code=422, detail="Project name is required")
    project = store.create_project(cleaned)
    store.db.commit()
    store.db.refresh(project)
    return ProjectRead.model_validate(project)


def _update_chat_project(
    project_id: int,
    request: ProjectUpdateRequest,
    store: StoreDependency,
) -> ProjectRead:
    _get_required_project(store, project_id)
    store.update_project(
        project_id,
        request.name.strip(),
        _clean_optional_text(request.description),
        request.priority,
    )
    store.db.commit()
    project = store.get_project(project_id)
    return ProjectRead.model_validate(project)


def _delete_chat_project(
    project_id: int, store: StoreDependency, profile: dict | None = None, discard: str | None = None
) -> Response:
    project = _get_required_project(store, project_id)
    with _deleting(store, [chat.id for chat in project.chats], discard) as ended:
        store.delete_project(project_id)
    if ended and profile is not None:
        _pump_turn_queue(profile)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class ChatConfig(BaseModel):
    """How this profile runs its chats."""

    #: Whether the computer stays awake while Neo works; None where Neo cannot ask for it.
    stay_awake: bool | None

    max_concurrent_turns: int = Field(
        ge=chat_prefs.MIN_CONCURRENT_TURNS, le=chat_prefs.MAX_CONCURRENT_TURNS
    )


class ChatConfigUpdate(BaseModel):
    """A change to one of the settings above.

    Optional rather than required, so a dialog that owns one of these does not
    have to restate the others, and so a client still sending a setting that has
    since been removed is ignored rather than refused.
    """

    max_concurrent_turns: int | None = Field(
        default=None, ge=chat_prefs.MIN_CONCURRENT_TURNS, le=chat_prefs.MAX_CONCURRENT_TURNS
    )
    stay_awake: bool | None = None


def _chat_config() -> ChatConfig:
    return ChatConfig(
        max_concurrent_turns=chat_prefs.max_concurrent_turns(),
        stay_awake=stay_awake.wanted() if stay_awake.available() else None,
    )


@router.get("/chat-config", response_model=ChatConfig)
def read_chat_config() -> ChatConfig:
    return _chat_config()


@router.post("/chat-config", response_model=ChatConfig)
def update_chat_config(request: ChatConfigUpdate) -> ChatConfig:
    """Set how many chats may generate at once.

    Raising the concurrency releases turns that are already waiting: the next
    pump sees the larger number and starts them.  Lowering it never stops
    anything already running -- the excess simply drains and nothing new is
    admitted until the count falls below the new limit.
    """

    if request.max_concurrent_turns is not None:
        chat_prefs.set_max_concurrent_turns(request.max_concurrent_turns)
    if request.stay_awake is not None:
        stay_awake.choose(request.stay_awake)
    return _chat_config()


class NewVersionChoice(BaseModel):
    looks: bool


@router.get("/new-version")
def read_new_version() -> dict:
    """This version, and a newer one if the person lets Neo look for it."""

    return new_version.look()


@router.post("/new-version")
def choose_new_version(request: NewVersionChoice) -> dict:
    new_version.choose(request.looks)
    return new_version.look()


@router.get("/chat-projects", response_model=list[ProjectRead])
def list_chat_projects(store: StoreDependency) -> list[ProjectRead]:
    return _list_chat_projects(store)


@router.post("/chat-projects", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
def create_chat_project(request: ProjectCreateRequest, store: StoreDependency) -> ProjectRead:
    return _create_chat_project(request, store)


@router.patch("/chat-projects/{project_id}", response_model=ProjectRead)
def update_chat_project(
    project_id: int,
    request: ProjectUpdateRequest,
    store: StoreDependency,
) -> ProjectRead:
    return _update_chat_project(project_id, request, store)


@router.delete("/chat-projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chat_project(
    project_id: int, request: Request, store: StoreDependency, discard: str | None = None
) -> Response:
    signed_in(request)
    return _delete_chat_project(project_id, store, session_for(request), discard)
