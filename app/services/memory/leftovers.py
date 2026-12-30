"""The words of a forgotten memory, wherever they led to it.

Its earlier versions, the suggestions, the log of changes and the quoted excerpts. The rows stay,
and so does the tombstone: Neo knows that something was forgotten and does not learn it again from
an old message, but no longer what it was. ``sweep`` does the same once for what was forgotten
before Neo did this, also in a copy that is put back.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection

from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.models.memory import (
    MemoryCandidate,
    MemoryOperation,
    MemoryOwnerBinding,
    MemoryRecord,
    MemoryRelation,
    MemorySource,
)
from app.services.memory.contracts import MemoryLifecycleState, Sensitivity

_LOG = logging.getLogger("neo.memory.leftovers")
#: Stands where a forgotten memory's words were.
FORGOTTEN = "[forgotten]"
_TOOK_ITS_PLACE = ("supersedes", "merged_from")
_NO_KEY = {
    "sensitivity": Sensitivity.NORMAL.value,
    "encryption_algorithm": None,
    "encryption_key_version": None,
    "encryption_aad": None,
}
NO_WORDS = _NO_KEY | {
    "canonical_payload": FORGOTTEN,
    "display_text": FORGOTTEN,
    "encrypted_canonical_payload": None,
    "encrypted_display_payload": None,
    "canonical_nonce": None,
    "display_nonce": None,
}
_swept: set[tuple[str, str]] = set()


def _set(row: object, values: dict[str, object]) -> None:
    for name, value in values.items():
        setattr(row, name, value)


def earlier_versions(session: Session, owner_id: str, ids: Collection[str]) -> list[MemoryRecord]:
    """What these took the place of, and what that did; none that is still used."""

    found: dict[str, MemoryRecord] = {}
    look_at = set(ids)
    while look_at:
        replaced = session.scalars(
            select(MemoryRecord)
            .join(
                MemoryRelation,
                (MemoryRelation.owner_id == MemoryRecord.owner_id)
                & (MemoryRelation.to_memory_id == MemoryRecord.id),
            )
            .where(
                MemoryRecord.owner_id == owner_id,
                MemoryRelation.from_memory_id.in_(look_at),
                MemoryRelation.relation_type.in_(_TOOK_ITS_PLACE),
                MemoryRecord.status != MemoryLifecycleState.ACTIVE.value,
            )
        ).all()
        look_at = {record.id for record in replaced} - found.keys() - set(ids)
        found.update({record.id: record for record in replaced if record.id in look_at})
    return list(found.values())


def remove_words(
    session: Session,
    owner_id: str,
    ids: Collection[str],
    *,
    said: Collection[str | None] = (),
    but: str | None = None,
) -> None:
    """Take what these forgotten memories ``said`` out of everything but operation ``but``."""

    earlier = earlier_versions(session, owner_id, ids)
    ids = {*ids, *(record.id for record in earlier)}
    said = {*said, *(record.display_text for record in earlier)} - {None, FORGOTTEN}
    for record in earlier:
        _set(record, NO_WORDS)
        record.canonical_fingerprint = f"forgotten:{record.id}"
    led_here = set()
    for operation in session.scalars(
        select(MemoryOperation).where(MemoryOperation.owner_id == owner_id)
    ):
        command = operation.normalized_command_json or {}
        if operation.id == but or command.get("words_removed"):
            continue
        written = json.dumps(command)
        if ids.isdisjoint(operation.result_record_ids or ()) and not any(
            one in written for one in ids
        ):
            continue
        led_here.add(operation.id)
        _set(operation, _NO_KEY)
        operation.encrypted_command_payload = operation.encryption_nonce = None
        operation.normalized_command_json = {
            "operation": operation.operation_kind,
            "words_removed": True,
        }
        operation.error_detail = None
    for candidate in session.scalars(
        select(MemoryCandidate).where(
            MemoryCandidate.owner_id == owner_id,
            MemoryCandidate.state.not_in(("validated", "needs_review")),
            MemoryCandidate.applied_operation_id.in_(led_here)
            | MemoryCandidate.display_text.in_(said),
        )
    ):
        _set(candidate, NO_WORDS)
        candidate.target_hints_json, candidate.source_spans_json = {}, []
        candidate.predecessor_evidence_json = candidate.grounding_evidence_json = {}
    session.execute(
        update(MemorySource)
        .where(MemorySource.owner_id == owner_id, MemorySource.memory_id.in_(ids))
        .values(
            redacted_excerpt=None,
            encrypted_excerpt=None,
            excerpt_encryption_algorithm=None,
            excerpt_key_version=None,
            excerpt_nonce=None,
            excerpt_aad=None,
        )
    )
    session.flush()


def sweep(engine: Engine) -> None:
    """Once in each run of Neo, in the background: the words that were left before."""

    with Session(engine) as session:
        for owner_id in session.scalars(select(MemoryOwnerBinding.owner_id)).all():
            place = (str(engine.url), owner_id)
            if place in _swept:
                continue
            records = MemoryRecord.owner_id == owner_id
            gone = session.scalars(
                select(MemoryRecord).where(
                    records, MemoryRecord.status == MemoryLifecycleState.FORGOTTEN.value
                )
            ).all()
            # What took the place of these was erased for good, so nothing leads to them.
            replaced = select(MemoryRelation.to_memory_id).where(
                MemoryRelation.owner_id == owner_id,
                MemoryRelation.relation_type.in_(_TOOK_ITS_PLACE),
            )
            gone += session.scalars(
                select(MemoryRecord).where(
                    records,
                    MemoryRecord.status == MemoryLifecycleState.SUPERSEDED.value,
                    MemoryRecord.id.not_in(replaced),
                )
            ).all()
            if gone:
                said = {record.display_text for record in gone}
                remove_words(session, owner_id, {record.id for record in gone}, said=said)
                for record in gone:
                    _set(record, NO_WORDS)
                session.commit()
            _swept.add(place)
            _LOG.info("memory_leftovers_swept count=%s", len(gone))
