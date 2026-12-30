from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.api.routes.accounts import session_for
from app.db.session import empty_log, get_db
from app.models.chat import Chat
from app.models.memory import MemoryCandidate, MemoryRecord, MemorySource
from app.models.project import Project
from app.repositories.memory import MemoryProhibitedContentError
from app.services.memory import choices, keeping, shelf
from app.services.memory.adapters import StructuredMemoryInput
from app.services.memory.contracts import (
    CandidateIntent,
    MemoryCommandResult,
    MemoryLifecycleState,
    MemoryOutcome,
    MemoryRejectionCode,
    MemoryUpdatePatch,
    ReplacementAuthority,
    Sensitivity,
    SourceKind,
    TargetRevision,
)
from app.services.memory.factory import MemoryRuntime, build_memory_runtime
from app.services.memory.mutations import together_with
from app.services.memory.policy import classify_sensitivity
from app.services.memory.queries import LONGEST_IN_MIND, MOST_IN_MIND
from app.services.memory.taxonomy import Cardinality, MemoryType, memory_field_for_type

router = APIRouter(prefix="/memory", tags=["memory"])
Database = Annotated[Session, Depends(get_db)]


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Any
    display_text: str = Field(min_length=1, max_length=12_000)
    memory_type: MemoryType = MemoryType.KNOWLEDGE
    scope_type: str = Field(default="global", pattern="^(global|project)$")
    project_id: str | None = Field(default=None, max_length=80)
    # Kept as a compatibility-only taxonomy hint for existing API callers.  Scope
    # is authoritative; the redesigned UI never exposes this free-text field.
    domain: str = Field(default="global", min_length=1, max_length=200)
    slot: str | None = Field(default=None, max_length=400)
    cardinality: Cardinality = Cardinality.ADDITIVE
    importance: int = Field(default=7, ge=1, le=10)
    confidence: float = Field(default=1.0, ge=0, le=1)
    client_mutation_id: str | None = Field(default=None, min_length=1, max_length=200)
    #: Decided with the memory, so that it never stands anywhere without them.
    category: str | None = Field(default=None, max_length=60)
    here_only: bool = False
    pinned: bool = False
    until: datetime | None = None


class MemoryPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Any | None = None
    display_text: str | None = Field(default=None, min_length=1, max_length=12_000)
    importance: int | None = Field(default=None, ge=1, le=10)
    confidence: float | None = Field(default=None, ge=0, le=1)
    pinned: bool | None = None
    #: Null: Neo chooses the category. Null for the project: it counts everywhere.
    category: str | None = Field(default=None, max_length=60)
    project_id: str | None = Field(default=None, max_length=80)
    here_only: bool = False
    #: The memory is used until then; null: for good.
    until: datetime | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class CategoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=200)
    about: str | None = Field(default=None, max_length=400)


class ForgetRequest(BaseModel):
    """Which memories to forget. ``everything`` is said in so many words."""

    model_config = ConfigDict(extra="forbid")

    ids: list[UUID] = Field(default_factory=list, max_length=500)
    everything: bool = False


class ImportRequest(BaseModel):
    """A file Neo wrote (``memories``), or lines the person pasted (``text``)."""

    model_config = ConfigDict(extra="forbid")

    memories: list[dict[str, Any]] = Field(default_factory=list, max_length=keeping.MOST_AT_ONCE)
    text: str = Field(default="", max_length=200_000)


class MemoryChoicesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool | None = None
    saving: choices.Saving | None = None
    share_online: bool | None = None
    share_coding_apps: bool | None = None
    read_with_plan: bool | None = None


class CandidateDecisionRequest(BaseModel):
    expected_revision: int | None = Field(default=None, ge=1)


def _profile(request: Request) -> dict:
    profile = session_for(request)
    if profile is None:
        raise HTTPException(status_code=401, detail="authenticated_profile_required")
    return profile


def _runtime(request: Request) -> MemoryRuntime:
    profile = _profile(request)
    try:
        with choices.managed_by_owner():
            return build_memory_runtime(profile)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="memory_runtime_unavailable") from exc


def _context(runtime: MemoryRuntime, request_id: str):
    return runtime.context(
        source_kind=SourceKind.MANUAL_UI,
        source_id="memories-ui",
        request_id=request_id,
    )


def _scope(payload: MemoryCreateRequest, db: Session) -> tuple[str, str | None, str | None]:
    if payload.scope_type == "global":
        if payload.project_id is not None:
            raise HTTPException(status_code=422, detail="global_scope_cannot_have_project")
        return "global", None, None
    if not payload.project_id:
        raise HTTPException(status_code=422, detail="project_scope_requires_project")
    return _project_scope(payload.project_id, db)


def _project_scope(project_id: str | None, db: Session) -> tuple[str, str | None, str | None]:
    if project_id is None:
        return "global", None, None
    project = (
        db.scalar(select(Project).where(Project.id == int(project_id)))
        if project_id.isdigit()
        else None
    )
    if project is None:
        raise HTTPException(status_code=422, detail="project_scope_project_not_found")
    return "project", str(project.id), project.name


def _scope_response(row: MemoryRecord | MemoryCandidate | None, db: Session) -> dict[str, Any]:
    if row is None or row.scope_type != "project" or not row.scope_project_id:
        return {"type": "global"}
    project = (
        db.scalar(select(Project).where(Project.id == int(row.scope_project_id)))
        if row.scope_project_id.isdigit()
        else None
    )
    return {
        "type": "project",
        "project_id": row.scope_project_id,
        "project_name": project.name if project else "Deleted project",
    }


def _default_slot(payload: MemoryCreateRequest, mutation_id: str) -> tuple[str, Cardinality]:
    """Choose a slot and the cardinality that slot requires.

    The two must agree or normalization rejects the write as an invalid command.
    Identity and preference slots are always single-valued, so a caller that
    omits ``cardinality`` and takes the additive default would otherwise be
    refused.  Their manual slot is also made unique per memory: a shared slot is
    exclusive, so a second manually added profile fact would silently replace
    the first instead of being stored alongside it.
    """

    entity_id = uuid5(NAMESPACE_URL, f"neo.memory.manual:{mutation_id}")
    memory_type = payload.memory_type.value
    domain = payload.domain
    if payload.memory_type is MemoryType.PREFERENCE:
        return f"preference:{domain}:manual_{entity_id.hex}", Cardinality.EXCLUSIVE
    if payload.memory_type is MemoryType.IDENTITY:
        return f"identity:global:manual_{entity_id.hex}", Cardinality.EXCLUSIVE
    if payload.memory_type is MemoryType.GOAL:
        if payload.cardinality is Cardinality.EXCLUSIVE:
            return f"goal:{domain}:current_primary_goal", Cardinality.EXCLUSIVE
        return f"goal:{domain}:independent:{entity_id}", Cardinality.ADDITIVE
    if payload.cardinality is Cardinality.EXCLUSIVE and payload.memory_type in {
        MemoryType.EDUCATION,
        MemoryType.EMPLOYMENT,
    }:
        return f"{memory_type}:{domain}:current_status", Cardinality.EXCLUSIVE
    return f"{memory_type}:{domain}:item:{entity_id}", Cardinality.ADDITIVE


def _learned_in(
    db: Session, owner_id: str, memory_ids: list[str]
) -> dict[str, list[dict[str, str]]]:
    """The projects whose chats each memory was learned in.

    Separate from scope: personal facts stay global even when said inside a
    project, so the project a fact came from is provenance, not visibility. A
    chat's ``conversation_id`` is its id; anything else (agent runs, manual
    edits) names no chat and contributes nothing.
    """

    rows = db.execute(
        select(MemorySource.memory_id, Project.id, Project.name)
        .join(Chat, Chat.id == MemorySource.conversation_id)
        .join(Project, Project.id == Chat.project_id)
        .where(
            MemorySource.owner_id == owner_id,
            MemorySource.memory_id.in_(memory_ids),
            MemorySource.is_active.is_(True),
        )
        .order_by(Project.name)
    )
    learned: dict[str, list[dict[str, str]]] = {}
    for memory_id, project_id, name in rows:
        entries = learned.setdefault(memory_id, [])
        if all(entry["project_id"] != str(project_id) for entry in entries):
            entries.append({"project_id": str(project_id), "project_name": name})
    return learned


def _records(runtime: MemoryRuntime, db: Session) -> list[dict[str, Any]]:
    snapshots = runtime.adapter.list_active_memories(_context(runtime, f"list:{uuid4()}"))
    if not snapshots:
        return []
    decided = shelf.places(db, [str(item.memory_id) for item in snapshots])
    rows = {
        row.id: row
        for row in db.scalars(
            select(MemoryRecord).where(
                MemoryRecord.owner_id == runtime.execution.owner_id,
                MemoryRecord.id.in_([str(item.memory_id) for item in snapshots]),
            )
        )
    }
    learned = _learned_in(
        db, runtime.execution.owner_id, [str(item.memory_id) for item in snapshots]
    )
    result = []
    for item in snapshots:
        row = rows.get(str(item.memory_id))
        stands = shelf.stands(
            decided.get(str(item.memory_id)),
            memory_type=item.memory_type.value,
            domain=item.domain_key,
            slot=item.slot_key or "",
            said=item.display_text or "",
        )
        private = shelf.private(item.sensitivity.value, item.display_text)
        result.append(
            {
                "id": str(item.memory_id),
                "memory_type": item.memory_type.value,
                # The user-facing grouping. Derived from the storage type so it
                # stays consistent for records written before fields existed.
                "field": memory_field_for_type(item.memory_type).value,
                "domain": item.domain_key,
                "scope": _scope_response(row, db),
                "learned_in": learned.get(str(item.memory_id), []),
                "slot": item.slot_key,
                "cardinality": item.cardinality.value,
                "canonical_value": item.canonical_value,
                "display_text": item.display_text,
                "called": shelf.called(item.slot_key, item.display_text),
                "status": item.status.value,
                "revision": item.revision,
                "sensitivity": item.sensitivity.value,
                "category": stands.category,
                "category_chosen": stands.chosen,
                "here_only": stands.here_only or private,
                "private": private,
                "pinned": bool(row.pinned) if row else False,
                "until": row.expires_at if row else None,
                "created_at": row.created_at if row else None,
                "updated_at": row.updated_at if row else None,
            }
        )
    return result


def _record_or_404(runtime: MemoryRuntime, db: Session, memory_id: UUID) -> dict[str, Any]:
    record = next((item for item in _records(runtime, db) if item["id"] == str(memory_id)), None)
    if record is None:
        raise HTTPException(status_code=404, detail="memory_not_found")
    return record


_NOT_DONE = frozenset(
    {MemoryOutcome.REJECTED, MemoryOutcome.NEEDS_REVIEW, MemoryOutcome.FAILED}
)


def _ensure_applied(result) -> None:
    mutation = result.mutation
    if mutation is None:
        raise HTTPException(status_code=409, detail=result.reason or "memory_not_applied")
    if mutation.outcome in _NOT_DONE:
        raise HTTPException(
            status_code=409,
            detail={
                "outcome": mutation.outcome.value,
                "rejection_code": mutation.rejection_code.value
                if mutation.rejection_code
                else None,
                "error_code": mutation.error_code.value if mutation.error_code else None,
            },
        )


@router.get("")
def list_memories(request: Request, db: Database) -> list[dict[str, Any]]:
    return _records(_runtime(request), db)


@router.post("", status_code=status.HTTP_201_CREATED)
def create_memory(payload: MemoryCreateRequest, request: Request, db: Database) -> dict[str, Any]:
    runtime = _runtime(request)
    return _record_or_404(runtime, db, _create(runtime, payload, db))


def _kept_as(said: str, value: Any = None) -> Sensitivity:
    """Health, an address, an account number: kept encrypted, as when it is said in a chat."""

    written = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    # Each by itself: two short numbers in a row would read as a long one.
    found = {classify_sensitivity(one) for one in {said, written}}
    # What may not be kept at all is refused where every memory is checked.
    return Sensitivity.SENSITIVE if Sensitivity.SENSITIVE in found else Sensitivity.NORMAL


def _create(runtime: MemoryRuntime, payload: MemoryCreateRequest, db: Session) -> UUID:
    mutation_id = payload.client_mutation_id or str(uuid4())
    scope_type, project_id, _project_name = _scope(payload, db)
    # What cannot be had is said before anything is kept.
    until = _later(payload.until)
    if payload.pinned:
        _short_enough_to_keep_in_mind(payload.display_text)
        _one_more_in_mind(runtime, db)
    with _said_plainly():
        shelf.known(db, payload.category)
    # An explicit slot from an API caller keeps the cardinality it was sent with;
    # a server-chosen slot brings the cardinality that slot demands.
    if payload.slot:
        slot, cardinality = payload.slot, payload.cardinality
    else:
        slot, cardinality = _default_slot(payload, mutation_id)
    category = payload.category
    if category is None and not payload.slot and scope_type == "global":
        category = "answers" if shelf.is_a_wish(payload.display_text) else None
    decided = {"category": category} if category else {}
    if payload.here_only:
        decided["here_only"] = True
    placed: set[UUID] = set()

    def keep_with_it(session: Session, kept: MemoryCommandResult) -> None:
        if decided and kept.active_memory_ids:
            shelf.place(session, str(kept.active_memory_ids[-1]), **decided)
            placed.add(kept.active_memory_ids[-1])

    with _said_plainly(), together_with(keep_with_it):
        result = runtime.adapter.create(
            _context(runtime, f"create:{mutation_id}"),
            StructuredMemoryInput(
                memory_type=payload.memory_type,
                domain_key=payload.domain,
                slot_key=slot,
                cardinality=cardinality,
                canonical_value=payload.value,
                display_text=payload.display_text,
                scope_type=scope_type,
                scope_project_id=project_id,
                sensitivity=_kept_as(payload.display_text, payload.value),
                confidence=payload.confidence,
                importance=payload.importance,
                explicit_user_request=True,
            ),
            idempotency_key=f"manual:{runtime.execution.owner_id}:{mutation_id}",
        )
    _ensure_applied(result)
    db.expire_all()
    made = result.mutation.active_memory_ids[-1]
    changes = {"pinned": payload.pinned or None, "expires_at": until}
    changes = {name: value for name, value in changes.items() if value is not None}
    try:
        if decided and made not in placed:  # sent a second time: it was there already
            with _said_plainly():
                shelf.place(db, str(made), **decided)
            db.commit()
        if changes:
            row = db.get(MemoryRecord, str(made))
            context = _context(runtime, f"create-with:{made}")
            _ensure_applied(_change(runtime, context, made, row.revision, changes))
    except Exception:
        # Kept without what was asked for it, it could go where it must not.
        db.rollback()
        if result.mutation.outcome is MemoryOutcome.CREATED:
            row = db.get(MemoryRecord, str(made))
            _forget(runtime, db.get_bind(), made, row.revision)
        raise
    db.expire_all()
    return made


@router.get("/categories")
def list_categories(request: Request, db: Database) -> list[dict[str, object]]:
    _profile(request)
    return shelf.categories(db)


@router.post("/categories", status_code=status.HTTP_201_CREATED)
def make_category(payload: CategoryRequest, request: Request, db: Database) -> dict[str, object]:
    _profile(request)
    with _said_plainly():
        key = shelf.make_category(db, payload.name or "", payload.about or "")
    db.commit()
    return next(one for one in shelf.categories(db) if one["key"] == key)


@router.patch("/categories/{key}")
def change_category(
    key: str, payload: CategoryRequest, request: Request, db: Database
) -> dict[str, object]:
    _profile(request)
    with _said_plainly():
        shelf.change_category(db, key, name=payload.name, about=payload.about)
    db.commit()
    return next(one for one in shelf.categories(db) if one["key"] == key)


@router.delete("/categories/{key}", status_code=status.HTTP_204_NO_CONTENT)
def remove_category(key: str, request: Request, db: Database) -> None:
    _profile(request)
    with _said_plainly():
        shelf.remove_category(db, key)
    db.commit()


@router.get("/export")
def export_memory(request: Request, db: Database) -> dict[str, Any]:
    """Everything Neo remembers, as a file that ``/import`` reads again."""

    runtime = _runtime(request)
    return keeping.written_down(_records(runtime, db), shelf.categories(db))


@router.post("/import")
def import_memory(payload: ImportRequest, request: Request, db: Database) -> dict[str, Any]:
    """Add memories from a file or a list. Each passes the checks one typed in here does;
    what Neo has already, or may not keep, is left out and counted."""

    runtime = _runtime(request)
    known = {
        (keeping.same(item["display_text"]), item["scope"].get("project_id"))
        for item in _records(runtime, db)
    }
    own = {str(one["name"]).casefold(): str(one["key"]) for one in shelf.categories(db)}
    projects = defaultdict(list)
    for project in db.scalars(select(Project)):
        projects[project.name.casefold()].append(str(project.id))
    done = {"added": 0, "known": 0, "refused": [], "not_pinned": 0, "projects": []}
    for item in keeping.read(payload.memories, payload.text):
        # One that counts in a project only must not begin to count everywhere.
        its = projects[item.project.casefold()] if item.project else []
        if item.project and len(its) != 1:
            done["refused"].append(item.text[:200])
            if item.project not in done["projects"]:
                done["projects"].append(item.project)
            continue
        this = (keeping.same(item.text), its[0] if its else None)
        if this in known:
            done["known"] += 1
            continue
        if item.until is not None and item.until <= datetime.now(UTC):
            done["refused"].append(item.text[:200])  # its last day has passed
            continue
        try:
            category = own.get(item.category.casefold())
            if category is None and item.category:
                with _said_plainly():
                    category = own[item.category.casefold()] = shelf.make_category(
                        db, item.category
                    )
                db.commit()
            pinned = (
                item.pinned
                and len(item.text) <= LONGEST_IN_MIND
                and _pinned(runtime, db) < MOST_IN_MIND
            )
            _create(runtime, _imported(item, category, its[0] if its else None, pinned), db)
        except (HTTPException, ValidationError):
            db.rollback()
            done["refused"].append(item.text[:200])
            continue
        done["not_pinned"] += item.pinned and not pinned
        known.add(this)
        done["added"] += 1
    return done


def _imported(
    item: keeping.Written, category: str | None, project_id: str | None, pinned: bool
) -> MemoryCreateRequest:
    return MemoryCreateRequest(
        category=category,
        here_only=item.here_only,
        pinned=pinned,
        until=item.until,
        scope_type="project" if project_id else "global",
        project_id=project_id,
        value=item.value if item.value is not None else item.text,
        display_text=item.text,
        memory_type=item.kind,
        domain=item.domain,
        slot=item.slot,
        cardinality=item.cardinality,
    )


@router.post("/forget")
def forget_many(payload: ForgetRequest, request: Request, db: Database) -> dict[str, int]:
    """Forget several memories, or with ``everything`` all of them and what waits for a yes."""

    runtime = _runtime(request)
    if payload.everything:
        forgotten = keeping.forget_everything(db, runtime.execution.owner_id)
        empty_log(db)
        return {"forgotten": forgotten}
    kept = {item["id"]: item["revision"] for item in _records(runtime, db)}
    chosen = [one for one in dict.fromkeys(payload.ids) if str(one) in kept]
    for memory_id in chosen:
        _forget(runtime, db.get_bind(), memory_id, kept[str(memory_id)])
    db.expire_all()
    shelf.tidy(db)
    db.commit()
    empty_log(db)
    return {"forgotten": len(chosen)}


@contextmanager
def _said_plainly() -> Iterator[None]:
    """What the person asked for and cannot have, in the words they are shown."""

    try:
        yield
    except shelf.ShelfError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except MemoryProhibitedContentError:
        raise HTTPException(
            status_code=422, detail="Neo does not keep passwords, codes or keys."
        ) from None


@router.get("/choices")
def memory_choices(request: Request) -> dict[str, Any]:
    """What the person decided: whether Neo remembers, how it saves and who may read it."""

    _profile(request)
    return choices.everything()


@router.patch("/choices")
def change_memory_choices(payload: MemoryChoicesRequest, request: Request) -> dict[str, Any]:
    _profile(request)
    choices.decide(**payload.model_dump(exclude_unset=True))
    return choices.everything()


@router.get("/candidates")
def list_candidates(request: Request, db: Database) -> list[dict[str, Any]]:
    runtime = _runtime(request)
    runtime.adapter.list_active_memories(_context(runtime, f"candidates:{uuid4()}"), limit=1)
    rows = db.scalars(
        select(MemoryCandidate)
        .where(
            MemoryCandidate.owner_id == runtime.execution.owner_id,
            MemoryCandidate.state.in_(("validated", "needs_review")),
        )
        .order_by(MemoryCandidate.created_at.desc())
    )
    return [
        {
            "id": row.id,
            "memory_type": row.memory_type,
            "domain": row.domain_key,
            "scope": _scope_response(row, db),
            "slot": row.slot_key,
            "display_text": row.display_text
            if row.sensitivity == "normal"
            else "[sensitive memory]",
            "called": shelf.called(row.slot_key, row.display_text),
            "state": row.state,
            "intent": row.intent,
            "revision": row.revision,
            "created_at": row.created_at,
        }
        for row in rows
    ]


@router.post("/candidates/{candidate_id}/accept")
def accept_candidate(
    candidate_id: UUID,
    payload: CandidateDecisionRequest,
    request: Request,
    db: Database,
) -> dict[str, Any]:
    runtime = _runtime(request)
    runtime.adapter.list_active_memories(_context(runtime, f"candidate:{candidate_id}"), limit=1)
    candidate = db.scalar(
        select(MemoryCandidate).where(
            MemoryCandidate.owner_id == runtime.execution.owner_id,
            MemoryCandidate.id == str(candidate_id),
        )
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="candidate_not_found")
    if payload.expected_revision is not None and candidate.revision != payload.expected_revision:
        raise HTTPException(status_code=409, detail="candidate_revision_conflict")
    if candidate.sensitivity != Sensitivity.NORMAL.value:
        raise HTTPException(status_code=409, detail="sensitive_candidate_requires_explicit_reentry")
    item = StructuredMemoryInput(
        memory_type=MemoryType(candidate.memory_type),
        domain_key=candidate.domain_key,
        slot_key=candidate.slot_key,
        cardinality=Cardinality(candidate.cardinality),
        canonical_value=candidate.canonical_payload,
        display_text=candidate.display_text,
        scope_type=candidate.scope_type,
        scope_project_id=candidate.scope_project_id,
        sensitivity=Sensitivity(candidate.sensitivity),
        confidence=candidate.confidence,
        importance=candidate.importance,
        explicit_user_request=True,
        proposal_id=candidate_id,
    )
    context = _context(runtime, f"candidate-accept:{candidate_id}:{candidate.revision}")
    active = select(MemoryRecord).where(
        MemoryRecord.owner_id == runtime.execution.owner_id,
        MemoryRecord.status == MemoryLifecycleState.ACTIVE.value,
    )
    rows: list[MemoryRecord] = []
    if CandidateIntent(candidate.intent) is CandidateIntent.REPLACE:
        rows = list(
            db.scalars(active.where(MemoryRecord.id.in_(candidate.trusted_target_ids or [])))
        )
    if not rows and item.cardinality is Cardinality.EXCLUSIVE:
        # There is room for one name, and a yes to another is a yes to it in the old one's
        # place, also when that was changed after the question.
        rows = list(
            db.scalars(
                active.where(
                    MemoryRecord.subject_key == candidate.subject_key,
                    MemoryRecord.memory_type == candidate.memory_type,
                    MemoryRecord.domain_key == candidate.domain_key,
                    MemoryRecord.slot_key == candidate.slot_key,
                    MemoryRecord.scope_type == candidate.scope_type,
                    MemoryRecord.scope_project_id.is_(None)
                    if candidate.scope_project_id is None
                    else MemoryRecord.scope_project_id == candidate.scope_project_id,
                )
            )
        )
    targets = tuple(
        TargetRevision(memory_id=UUID(row.id), expected_revision=row.revision) for row in rows
    )
    until = (candidate.grounding_evidence_json or {}).get("expires_at")

    def with_its_last_day(session: Session, kept: MemoryCommandResult) -> None:
        if until and kept.outcome not in _NOT_DONE and kept.active_memory_ids:
            session.flush()
            made = session.get(MemoryRecord, str(kept.active_memory_ids[-1]))
            made.expires_at = datetime.fromisoformat(until)

    key = f"candidate-accept:{candidate_id}:{candidate.revision}"
    with together_with(with_its_last_day):
        if targets:
            result = runtime.adapter.replace(
                context,
                item,
                targets,
                authority=ReplacementAuthority.REVIEWED,
                idempotency_key=key,
            )
        else:
            result = runtime.adapter.create(context, item, idempotency_key=key)
    _ensure_applied(result)
    return result.mutation.model_dump(mode="json")


@router.post("/candidates/{candidate_id}/reject")
def reject_candidate(
    candidate_id: UUID,
    payload: CandidateDecisionRequest,
    request: Request,
    db: Database,
) -> dict[str, Any]:
    runtime = _runtime(request)
    candidate = db.scalar(
        select(MemoryCandidate).where(
            MemoryCandidate.owner_id == runtime.execution.owner_id,
            MemoryCandidate.id == str(candidate_id),
        )
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="candidate_not_found")
    result = runtime.coordinator.reject_candidate(
        runtime.execution,
        candidate_id,
        expected_revision=payload.expected_revision or candidate.revision,
    )
    return result.model_dump(mode="json")


@router.get("/{memory_id}")
def get_memory(memory_id: UUID, request: Request, db: Database) -> dict[str, Any]:
    return _record_or_404(_runtime(request), db, memory_id)


@router.patch("/{memory_id}")
def update_memory(
    memory_id: UUID,
    payload: MemoryPatchRequest,
    request: Request,
    db: Database,
) -> dict[str, Any]:
    runtime = _runtime(request)
    current = _record_or_404(runtime, db, memory_id)
    changes = payload.model_dump(exclude={"expected_revision"}, exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="memory_update_requires_a_change")
    # What cannot be had is said before anything is changed, above all before a memory that is
    # kept on this computer may leave it.
    revision = payload.expected_revision or current["revision"]
    if revision != current["revision"]:
        raise HTTPException(
            status_code=409,
            detail="This memory was changed in the meantime. Close it and open it again.",
        )
    if changes.get("pinned", current["pinned"]):
        _short_enough_to_keep_in_mind(changes.get("display_text") or current["display_text"])
        if not current["pinned"]:
            _one_more_in_mind(runtime, db)
    decided = {name: changes.pop(name) for name in ("category", "here_only") if name in changes}
    with _said_plainly():
        shelf.known(db, decided.get("category"))
    if "value" in changes:
        changes["canonical_value"] = changes.pop("value")
    if "until" in changes:
        changes["expires_at"] = _later(changes.pop("until"))
    moves = "project_id" in changes and changes["project_id"] != current["scope"].get("project_id")
    scope = _project_scope(changes.pop("project_id"), db) if moves else None
    changes.pop("project_id", None)
    context = _context(runtime, f"update:{memory_id}:{current['revision']}")
    placed: set[UUID] = set()
    # New words can put another memory in this one's place, which has its last day and its pin.
    chosen = {name: changes[name] for name in ("pinned", "expires_at") if name in changes}

    def place_with_it(session: Session, kept: MemoryCommandResult) -> None:
        if kept.outcome in _NOT_DONE or not kept.active_memory_ids:
            return
        its = kept.active_memory_ids[-1]
        if chosen and its != memory_id:
            session.flush()
            made = session.get(MemoryRecord, str(its))
            for name, value in chosen.items():
                setattr(made, name, value)
        if decided:
            shelf.place(session, str(its), **decided)
            placed.add(its)

    with _said_plainly(), together_with(place_with_it):
        if changes:
            result = _change(runtime, context, memory_id, revision, changes)
            if (
                result.mutation is not None
                and result.mutation.rejection_code is MemoryRejectionCode.CONFLICT_REQUIRES_REPLACE
                and "canonical_value" in changes
            ):
                # What someone writes on the Memory page is their correction, whatever it said
                # before.  A text that means something else is not written over in place: use the
                # same replacement lifecycle as chat corrections so the predecessor is
                # superseded, indexed for removal, and never becomes recall-eligible.
                result = _replace(runtime, context, db, current, changes, revision)
            _ensure_applied(result)
            db.expire_all()
            memory_id = result.mutation.active_memory_ids[-1]
        if scope is not None:
            current = _record_or_404(runtime, db, memory_id)
            moved = _replace(
                runtime,
                _context(runtime, f"move:{memory_id}:{current['revision']}"),
                db,
                current | {"scope": {"type": scope[0], "project_id": scope[1]}},
                {},
                current["revision"],
            )
            _ensure_applied(moved)
            db.expire_all()
            memory_id = moved.mutation.active_memory_ids[-1]
    if decided and memory_id not in placed:  # nothing else was changed
        shelf.place(db, str(memory_id), **decided)
        db.commit()
    return _record_or_404(runtime, db, memory_id)


def _pinned(runtime: MemoryRuntime, db: Session) -> int:
    found = db.scalar(
        select(func.count())
        .select_from(MemoryRecord)
        .where(
            MemoryRecord.owner_id == runtime.execution.owner_id,
            MemoryRecord.status == MemoryLifecycleState.ACTIVE.value,
            MemoryRecord.pinned.is_(True),
        )
    )
    return int(found or 0)


def _short_enough_to_keep_in_mind(text: str) -> None:
    if len(text) > LONGEST_IN_MIND:
        raise HTTPException(
            status_code=422,
            detail=f"This is too long to keep in mind at all times ({len(text)} characters, at "
            f"most {LONGEST_IN_MIND}). Make it shorter, or untick that box.",
        )


def _one_more_in_mind(runtime: MemoryRuntime, db: Session) -> None:
    if _pinned(runtime, db) >= MOST_IN_MIND:
        raise HTTPException(
            status_code=422,
            detail=f"Neo can keep {MOST_IN_MIND} memories in mind at all times. "
            "Untick another one first.",
        )


def _later(until: datetime | None) -> datetime | None:
    if until is None:
        return None
    until = until if until.tzinfo else until.replace(tzinfo=UTC)
    if until <= datetime.now(UTC):
        raise HTTPException(status_code=422, detail="Choose a day that is still to come.")
    return until


def _change(
    runtime: MemoryRuntime, context, memory_id: UUID, revision: int, changes: dict[str, Any]
):
    private = _kept_as(changes.get("display_text") or "", changes.get("canonical_value"))
    if private is Sensitivity.SENSITIVE:
        changes = changes | {"sensitivity": Sensitivity.SENSITIVE}
    return runtime.adapter.update(
        context,
        TargetRevision(memory_id=memory_id, expected_revision=revision),
        MemoryUpdatePatch(**changes),
        idempotency_key=f"manual-update:{memory_id}:{revision}",
    )


def _replace(
    runtime: MemoryRuntime,
    context,
    db: Session,
    current: dict[str, Any],
    changes: dict[str, Any],
    revision: int,
):
    """Put a memory in the place of ``current``, which stays as what was true before."""

    record = db.scalar(
        select(MemoryRecord).where(
            MemoryRecord.owner_id == runtime.execution.owner_id,
            MemoryRecord.id == current["id"],
        )
    )
    if record is None:
        raise HTTPException(status_code=404, detail="memory_not_found")
    said = changes.get("display_text", current["display_text"])
    value = changes.get("canonical_value", current["canonical_value"])
    private = Sensitivity.SENSITIVE in (_kept_as(said, value), current["sensitivity"])
    return runtime.adapter.replace(
        context,
        StructuredMemoryInput(
            memory_type=MemoryType(current["memory_type"]),
            domain_key=current["domain"],
            slot_key=current["slot"],
            cardinality=Cardinality(current["cardinality"]),
            canonical_value=value,
            display_text=said,
            scope_type=current["scope"]["type"],
            scope_project_id=current["scope"].get("project_id"),
            sensitivity=Sensitivity.SENSITIVE if private else Sensitivity.NORMAL,
            confidence=changes.get("confidence") or record.confidence,
            importance=changes.get("importance") or record.importance,
            explicit_user_request=True,
        ),
        (TargetRevision(memory_id=UUID(current["id"]), expected_revision=revision),),
        authority=ReplacementAuthority.EXPLICIT_CORRECTION,
        idempotency_key=f"manual-replace:{current['id']}:{revision}",
    )


@router.get("/{memory_id}/history")
def memory_history(memory_id: UUID, request: Request, db: Database) -> list[dict[str, Any]]:
    """What Neo knew before in this one's place, the latest first."""

    runtime = _runtime(request)
    _record_or_404(runtime, db, memory_id)
    earlier = shelf.before(db, str(memory_id))
    rows = {
        row.id: row
        for row in db.scalars(
            select(MemoryRecord).where(
                MemoryRecord.owner_id == runtime.execution.owner_id, MemoryRecord.id.in_(earlier)
            )
        )
    }
    return [
        {
            "text": rows[one].display_text
            if rows[one].sensitivity == Sensitivity.NORMAL.value
            else "[sensitive memory]",
            "since": rows[one].created_at,
            "until": rows[one].updated_at,
        }
        for one in earlier
        if one in rows
    ]


@router.delete("/{memory_id}")
def forget_memory(memory_id: UUID, request: Request, db: Database) -> dict[str, Any]:
    runtime = _runtime(request)
    current = _record_or_404(runtime, db, memory_id)
    result = _forget(runtime, db.get_bind(), memory_id, current["revision"])
    db.expire_all()
    shelf.tidy(db)
    db.commit()
    empty_log(db)
    return result.mutation.model_dump(mode="json")


def _forget(runtime: MemoryRuntime, engine: Engine, memory_id: UUID, revision: int):
    result = runtime.adapter.forget(
        _context(runtime, f"forget:{memory_id}:{revision}"),
        TargetRevision(memory_id=memory_id, expected_revision=revision),
        idempotency_key=f"manual-forget:{memory_id}:{revision}",
    )
    _ensure_applied(result)
    keeping.out_of_the_index(engine, runtime.execution.owner_id, str(memory_id))
    return result
