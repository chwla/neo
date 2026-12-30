"""The person's memory for work that runs without a request: a task, or a step of one.

The same recall the chat uses, for the profile the work belongs to. What comes back are the
serializer's ``<memory>`` blocks, so a model that may not read them never gets them: they are
taken out where the request leaves (``outbound.for_remote``).
"""

from __future__ import annotations

from typing import NamedTuple

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.memory import shelf
from app.services.memory.factory import sensitive_reader
from app.services.memory_chat import RecallQuery, build_chat_memory_runtime
from app.services.profile_accounts import active_profile, database_identity_for_profile


def remembered(query: str, *, request_id: str, project_id: str | None = None) -> str | None:
    """What Neo remembers that fits ``query``; None when there is nothing, or memory is off."""

    return fitting(query, request_id=request_id, project_id=project_id).text


class Fitting(NamedTuple):
    text: str | None = None
    #: The memories in it, and those of them that never leave this computer.
    ids: tuple[str, ...] = ()
    here_only: frozenset[str] = frozenset()


def fitting(query: str, *, request_id: str, project_id: str | None = None) -> Fitting:
    """The same, and which memories they are."""

    settings, profile = get_settings(), active_profile()
    if profile is None or not settings.memory_enabled or settings.memory_incognito:
        return Fitting()
    with SessionLocal() as db:
        runtime = build_chat_memory_runtime(
            db,
            owner_id=profile["owner_id"],
            database_identity=database_identity_for_profile(
                profile["id"], guest=profile["is_guest"]
            ),
            profile_id=profile["id"],
            request_id=request_id,
            session_id=request_id,
            active_project_id=project_id,
            reveal=sensitive_reader(profile),
        )
        if runtime is None:
            return Fitting()
        selection = runtime.orchestrator.build(
            RecallQuery(context=runtime.context_factory(query), text=query), purpose="chat_prompt"
        )
        block = selection.serialized if selection else None
        # When it was last used is worth keeping, but not worth losing the answer for.
        db.commit() if selection and selection.usage_recorded else db.rollback()
        if block is None:
            return Fitting()
        ids = tuple(str(one) for one in block.canonical_ids)
        return Fitting(block.content, ids, frozenset(shelf.here_only(db, ids)))
