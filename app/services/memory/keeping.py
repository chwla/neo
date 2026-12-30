"""Taking memories out of Neo as a file, and in again from a file or a list.

The file is the person's own copy: plain JSON they can read, with everything Neo needs to put
each memory back where it was. What comes in is only text until it has passed the same checks
as a memory typed on the Memory page.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.models.memory import (
    MemoryCandidate,
    MemoryOperation,
    MemoryOutbox,
    MemoryOutboxDelivery,
    MemoryRecord,
    MemoryRelation,
    MemorySource,
    MemoryTombstone,
    MemoryUsageEvent,
)
from app.services.memory import shelf
from app.services.memory.contracts import (
    ActorKind,
    MemoryOperationKind,
    MemoryOutcome,
    Sensitivity,
    SourceKind,
)
from app.services.memory.indexes import SqliteMemoryFtsIndex, SqliteMemoryVectorIndex
from app.services.memory.taxonomy import Cardinality, MemoryType
from app.services.memory.versions import CONTRACT_VERSION, POLICY_VERSION, TAXONOMY_VERSION

FORMAT = "neo-memory"
_LOG = logging.getLogger("neo.memory.keeping")
#: One request; the Memory page sends a longer file in parts.
MOST_AT_ONCE = 200
#: As long as a memory can be. A longer one is refused with the others, never cut.
MAX_TEXT = 4_000
#: "- ", "3. ", "[2026-04-01] - " at the start of a line that was copied from somewhere.
_MARKS = re.compile(r"^(?:[-*•–]\s+|\d{1,4}[.)]\s+)?(?:\[[\d\-/.: ]{4,20}\]\s*[-–:]?\s*)?")


@dataclass(frozen=True)
class Written:
    """One memory as it stands in a file."""

    text: str
    value: Any = None
    kind: MemoryType = MemoryType.KNOWLEDGE
    domain: str = "global"
    slot: str | None = None
    cardinality: Cardinality = Cardinality.ADDITIVE
    category: str = ""
    #: The name of the project it counts in, if it does not count everywhere.
    project: str = ""
    pinned: bool = False
    here_only: bool = False
    until: datetime | None = None


def written_down(
    memories: Iterable[Mapping[str, Any]], categories: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    names = {one["key"]: one["name"] for one in categories}
    return {
        "format": FORMAT,
        "version": 1,
        "written": datetime.now(UTC).isoformat(timespec="seconds"),
        "memories": [
            {
                "text": item["display_text"],
                "category": names.get(item["category"], ""),
                "pinned": item["pinned"],
                "here_only": item["here_only"],
                "until": item["until"].isoformat() if item["until"] else None,
                "project": item["scope"].get("project_name"),
                "since": item["created_at"].isoformat() if item["created_at"] else None,
                "kind": item["memory_type"],
                "domain": item["domain"],
                "slot": item["slot"],
                "cardinality": item["cardinality"],
                "value": item["canonical_value"],
            }
            for item in memories
        ],
    }


def read(memories: Sequence[Mapping[str, Any]], text: str) -> Iterator[Written]:
    """The memories in a file Neo wrote, then those in pasted text, one a line."""

    for item in memories:
        said = " ".join(str(item.get("text") or "").split())
        if said:
            yield _placed(said, item)
    lines = (_MARKS.sub("", line.strip()).strip() for line in text.splitlines())
    said_once = dict.fromkeys(line for line in lines if line and line[0] != "#")
    for line in list(said_once)[:MOST_AT_ONCE]:
        yield Written(line)


#: Spaces, and the marks that only divide or quote. The minus of a number is none of them.
_BETWEEN_WORDS = re.compile(
    r"(?:[\s_.,;:!?\"'()\[\]\u2018-\u201f\u2013\u2014\u2026\u00ab\u00bb]|-(?!\d)|(?<=\w)-)+"
)


def same(text: str) -> str:
    """Two memories that say the same thing in the same words. "C++" and "C#" are two."""

    return _BETWEEN_WORDS.sub(" ", text).strip().casefold()


def _placed(said: str, item: Mapping[str, Any]) -> Written:
    """``item`` as far as it makes sense; a hand-written file may have the text alone."""

    until = _date(item.get("until"))
    about = {
        "category": " ".join(str(item.get("category") or "").split()),
        "project": str(item.get("project") or "").strip(),
        "pinned": item.get("pinned") is True,
        "here_only": item.get("here_only") is True,
        "until": until,
    }
    try:
        kind = MemoryType(item.get("kind"))
        cardinality = Cardinality(item.get("cardinality"))
        slot, value = item.get("slot"), item.get("value")
        size = len(json.dumps(value, ensure_ascii=False))
        if isinstance(slot, str) and value is not None and size <= 3 * MAX_TEXT:
            domain = str(item.get("domain") or "global")
            return Written(said, value, kind, domain, slot, cardinality, **about)
    except (TypeError, ValueError):
        pass
    return Written(said, **about)


def _date(value: Any) -> datetime | None:
    try:
        found = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def out_of_the_index(engine: Engine, owner_id: str, memory_id: str) -> None:
    """Take a forgotten memory's words out of what recall searches, now and not at the next
    round of the queue, which would do it too."""

    for index in (SqliteMemoryFtsIndex(engine), SqliteMemoryVectorIndex(engine)):
        try:
            index.delete(owner_id, memory_id)
        except Exception:
            _LOG.warning("memory_index_kept_a_forgotten_one", exc_info=True)


def forget_everything(db: Session, owner_id: str) -> int:
    """Remove every memory of one owner with all that led to it, in one step; how many went.

    What stays is that it happened, without a word of what was there: what the person said
    before it is not learned again from a message that was still waiting to be read.
    """

    count = db.scalar(
        select(func.count(MemoryRecord.id)).where(
            MemoryRecord.owner_id == owner_id, MemoryRecord.status == "active"
        )
    )
    for table in (
        MemoryOutboxDelivery, MemoryOutbox, MemoryUsageEvent, MemoryRelation, MemorySource,
        MemoryCandidate, MemoryTombstone, MemoryRecord, MemoryOperation,
    ):  # fmt: skip
        db.execute(delete(table).where(table.owner_id == owner_id))
    marker = str(uuid4())
    db.add(
        MemoryOperation(
            id=marker,
            owner_id=owner_id,
            idempotency_key=f"forget-everything:{marker}",
            operation_kind=MemoryOperationKind.ERASE_PERMANENTLY.value,
            actor_kind=ActorKind.USER.value,
            actor_id="memories-ui",
            source_kind=SourceKind.MANUAL_UI.value,
            sensitivity=Sensitivity.NORMAL.value,
            normalized_command_json={"operation": "forget_everything"},
            request_hash=f"erased:{marker}",
            status="committed",
            outcome=MemoryOutcome.ERASED_PERMANENTLY.value,
            result_record_ids=[],
            contract_version=CONTRACT_VERSION,
            policy_version=POLICY_VERSION,
            taxonomy_version=TAXONOMY_VERSION,
            schema_version=1,
            committed_at=datetime.now(UTC),
        )
    )
    shelf.tidy(db)
    db.commit()
    engine = db.get_bind()
    for index in (SqliteMemoryFtsIndex(engine), SqliteMemoryVectorIndex(engine)):
        index.clear_owner(owner_id)
    return int(count or 0)
