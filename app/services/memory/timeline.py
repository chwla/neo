"""What happened to someone's memories after they said something.

A message is searched for memories in the background, sometimes long after it was sent: the
computer was busy, or Neo was closed. By then the same thing may have been said differently,
edited or forgotten, and what was said last is what counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.memory import MemoryOperation, MemoryRecord, MemorySource, MemoryTombstone
from app.services.memory.contracts import MemoryOperationKind, SourceKind
from app.services.memory.taxonomy import MemoryType


def _second(value: datetime) -> datetime:
    """Messages are stored to the second, so that is how closely times can be compared."""

    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).replace(microsecond=0)


@dataclass(frozen=True)
class ChangesSince:
    #: Memories confirmed, edited or created by something later.
    newer: frozenset[UUID] = frozenset()
    #: Type and slot of what was forgotten or archived later.
    removed: tuple[tuple[str, str | None], ...] = ()
    #: Something was erased later. An erased memory leaves no trace of what it was.
    erased: bool = False

    def removed_like(self, memory_type: MemoryType, slot_key: str) -> bool:
        """Whether this may be something that was removed since: the same personal detail, or
        for anything else the same kind, as it can be said in many ways."""

        if self.erased:
            return True
        return any(
            kind == memory_type.value
            and (memory_type is not MemoryType.IDENTITY or slot == slot_key)
            for kind, slot in self.removed
        )


def changes_since(session: Session, owner_id: str, said_at: datetime) -> ChangesSince:
    said = _second(said_at)
    newer = {
        UUID(memory_id)
        for memory_id, observed in session.execute(
            select(MemorySource.memory_id, func.max(MemorySource.observed_at))
            # Also what a deleted conversation said: it was said, and the memory stayed.
            .where(MemorySource.owner_id == owner_id)
            .group_by(MemorySource.memory_id)
        )
        if _second(observed) > said
    }
    removed: list[tuple[str, str | None]] = [
        (kind, slot)
        for kind, slot, created in session.execute(
            select(
                MemoryTombstone.memory_type, MemoryTombstone.slot_key, MemoryTombstone.created_at
            ).where(MemoryTombstone.owner_id == owner_id)
        )
        if _second(created) > said
    ]
    erased = False
    operations = session.execute(
        select(
            MemoryOperation.operation_kind,
            MemoryOperation.source_kind,
            MemoryOperation.result_record_ids,
            MemoryOperation.committed_at,
        ).where(
            MemoryOperation.owner_id == owner_id,
            MemoryOperation.committed_at.is_not(None),
            MemoryOperation.committed_at >= said.replace(tzinfo=None),
        )
    )
    for kind, source, record_ids, committed in operations:
        if kind == MemoryOperationKind.ERASE_PERMANENTLY.value:
            # In the same second the order is not known, and nobody wants it back.
            erased = erased or _second(committed) >= said
            continue
        if _second(committed) <= said:
            continue
        if kind == MemoryOperationKind.ARCHIVE.value:
            removed.extend(
                tuple(row)
                for row in session.execute(
                    select(MemoryRecord.memory_type, MemoryRecord.slot_key).where(
                        MemoryRecord.owner_id == owner_id, MemoryRecord.id.in_(record_ids or ())
                    )
                )
            )
        elif source == SourceKind.MANUAL_UI.value:
            newer.update(UUID(item) for item in record_ids or ())  # added or edited by hand
    return ChangesSince(frozenset(newer), tuple(removed), erased)


def erased_since(session: Session, owner_id: str, said_at: datetime) -> bool:
    """Whether something was erased for good after this was said, or in the same second."""

    said = _second(said_at)
    return any(
        _second(committed) >= said
        for committed in session.scalars(
            select(MemoryOperation.committed_at).where(
                MemoryOperation.owner_id == owner_id,
                MemoryOperation.operation_kind == MemoryOperationKind.ERASE_PERMANENTLY.value,
                MemoryOperation.committed_at.is_not(None),
                MemoryOperation.committed_at >= said.replace(tzinfo=None),
            )
        )
    )
