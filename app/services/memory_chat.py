"""Production chat integration for canonical personal memory."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.memory import MemoryOwnerBinding, MemoryRecord
from app.repositories.memory import MemoryRepository, MemoryRepositoryError
from app.services.memory import shelf
from app.services.memory.contracts import MemoryLifecycleState, Sensitivity
from app.services.memory.prompt import (
    STABLE_MEMORY_POLICY,
    RecallPromptOrchestrator,
    SecureMemoryPromptSerializer,
    repository_usage_recorder,
)
from app.services.memory.queries import (
    MemoryQueryContext,
    RecallMode,
    RecallPromptSelection,
    RecallQuery,
)
from app.services.memory.recall import CanonicalRecallService
from app.services.memory.runtime import build_memory_recall_dependencies
from app.services.memory.settings import MemoryConfigurationError, MemorySettings
from app.services.memory.statements import about_power
from app.services.memory.taxonomy import MemoryType, is_answer_style

_BROAD_MEMORY_QUERY = re.compile(
    r"\b(?:what do you remember|show (?:me )?(?:my )?saved memories|"
    r"summari[sz]e my current (?:goals|preferences|memories))\b",
    re.IGNORECASE,
)


#: How many answer preferences chat follows, the latest ones, and how long one may be.
MAX_ANSWER_PREFERENCES = 8
MAX_ANSWER_PREFERENCE_CHARACTERS = 200


def answer_preferences(db: Session) -> dict[UUID, str]:
    """The profile's lasting wishes about how Neo answers, oldest first.

    Those are the wishes Neo learned, and whatever the person put under "How to answer me"
    themselves; one they put elsewhere is none. Only these are put to a model as something to
    follow, and only in chat; all other memories stay untrusted context. What could be more
    than a wish about style (what Neo may do, a link, code) is left out here too, however it
    was saved.
    """

    try:
        chosen = shelf.filed_under(db, "answers")
        records = db.scalars(
            select(MemoryRecord)
            .where(
                MemoryRecord.owner_id.in_(select(MemoryOwnerBinding.owner_id)),
                MemoryRecord.status == MemoryLifecycleState.ACTIVE.value,
                or_(
                    MemoryRecord.memory_type == MemoryType.PREFERENCE.value,
                    MemoryRecord.id.in_(chosen),
                ),
                MemoryRecord.scope_type == "global",
                MemoryRecord.sensitivity == Sensitivity.NORMAL.value,
                or_(
                    MemoryRecord.expires_at.is_(None),
                    MemoryRecord.expires_at > datetime.now(UTC),
                ),
            )
            .order_by(MemoryRecord.created_at.desc(), MemoryRecord.id)
        ).all()
        records = [one for one in records if one.id in chosen or is_answer_style(one.slot_key)]
        placed = shelf.places(db, [one.id for one in records])
    except SQLAlchemyError:
        return {}
    found: dict[UUID, str] = {}
    for record in records:
        text = " ".join((record.display_text or "").split())
        if (
            len(found) < MAX_ANSWER_PREFERENCES
            and (placed.get(record.id) or {}).get("category") in (None, "answers")
            and 0 < len(text) <= MAX_ANSWER_PREFERENCE_CHARACTERS
            and not about_power(text)
            and not re.search(r"[<>`{}]", text)
        ):
            found[UUID(record.id)] = text
    return dict(reversed(found.items()))


@dataclass(frozen=True)
class ChatMemoryRuntime:
    orchestrator: RecallPromptOrchestrator
    context_factory: Callable[[str], MemoryQueryContext]


def build_chat_memory_runtime(
    db: Session,
    *,
    owner_id: str,
    database_identity: str,
    profile_id: str,
    request_id: str,
    session_id: str | None = None,
    active_project_id: str | None = None,
    memory_enabled: bool = True,
    incognito: bool = False,
    reveal: Callable[[MemoryRecord], str | None] | None = None,
) -> ChatMemoryRuntime | None:
    """Build request-owned Phase 5 chat wiring or fail closed without legacy fallback.

    ``reveal`` reads sensitive memories (``CanonicalRecallService``); without it none is used.
    """
    try:
        settings = get_settings()
        flags = MemorySettings.from_settings(settings)
        if not flags.enabled:
            return None
        repository = MemoryRepository(
            db,
            owner_id=owner_id,
            database_identity=database_identity,
        )
    except (MemoryConfigurationError, MemoryRepositoryError, ValueError):
        return None
    recall_dependencies = build_memory_recall_dependencies(
        db.get_bind(),
        owner_id=owner_id,
        database_identity=database_identity,
        flags=flags,
        settings=settings,
    )
    recall = CanonicalRecallService(
        repository,
        flags=flags,
        fts_index=recall_dependencies.fts_index,
        semantic_provider=recall_dependencies.semantic_provider,
        vector_index=recall_dependencies.vector_index,
        repair_scheduler=recall_dependencies.repair_scheduler,
        metric_recorder=recall_dependencies.metric_recorder,
        semantic_weight=settings.memory_semantic_weight,
        semantic_cap=settings.memory_semantic_cap,
        semantic_threshold=settings.semantic_similarity_threshold,
        vector_candidate_limit=settings.memory_vector_candidate_limit,
        fts_candidate_limit=settings.memory_fts_candidate_limit,
        reveal=reveal,
    )
    orchestrator = RecallPromptOrchestrator(
        recall,
        serializer=SecureMemoryPromptSerializer(partial(shelf.here_only, db)),
        usage_recorder=repository_usage_recorder(repository),
    )

    def context_for(prompt: str) -> MemoryQueryContext:
        mode = RecallMode.BROAD if _BROAD_MEMORY_QUERY.search(prompt) else RecallMode.SCOPED_LEXICAL
        return MemoryQueryContext(
            owner_id=owner_id,
            database_identity=database_identity,
            profile_id=profile_id,
            memory_enabled=memory_enabled,
            incognito=incognito,
            request_id=request_id,
            session_id=session_id,
            active_project_id=active_project_id,
            current_time=datetime.now(UTC),
            maximum_records=flags.recall_max_records,
            maximum_characters=flags.recall_max_chars,
            mode=mode,
            always_in_mind=True,
            lexical_available=flags.lexical_recall_enabled,
        )

    return ChatMemoryRuntime(orchestrator, context_for)


__all__ = (
    "MemoryQueryContext",
    "ChatMemoryRuntime",
    "RecallPromptOrchestrator",
    "RecallPromptSelection",
    "RecallQuery",
    "STABLE_MEMORY_POLICY",
    "answer_preferences",
    "build_chat_memory_runtime",
)
