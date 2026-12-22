"""Memories kept before Neo refused credentials and standing permissions.

``inventory`` finds them and only reads: it reports ids, revisions and the kinds found, never
the text. ``quarantine`` archives each one through the ordinary memory adapter, which checks
the revision it was found at (compare-and-set), so a memory edited since the inventory is left
alone. Archived memories are never recalled, but they are kept, so ``restore`` can put every
one back. Each step is recorded in a journal that is written atomically before and after every
change, so an interrupted run resumes where it stopped and a replay changes nothing twice.
Erasing for good is a separate, explicit act by the person; nothing here erases.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from app.services.memory import credentials
from app.services.memory.contracts import MemoryOutcome, RestoreMode, TargetRevision

JOURNAL_VERSION = 1
#: The most memories the adapter lists in one call (it has no paging).
LISTED_AT_MOST = 1_000


@dataclass(frozen=True)
class Finding:
    memory_id: str
    revision: int
    categories: tuple[str, ...]


@dataclass(frozen=True)
class Inventory:
    findings: tuple[Finding, ...]
    scanned: int
    #: False when the store holds more active memories than one listing returns: the
    #: findings are then a lower bound, and the person is told so.
    complete: bool


def inventory(adapter: Any, context: Any) -> Inventory:
    """The active memories holding a credential or a standing permission. Reads only."""

    found = []
    snapshots = adapter.list_active_memories(context, limit=LISTED_AT_MOST)
    for snapshot in snapshots:
        kinds = credentials.material_flagged(
            snapshot.display_text, snapshot.canonical_value, keys=False, placeholder=False
        )
        if kinds:
            found.append(
                Finding(str(snapshot.memory_id), int(snapshot.revision), tuple(sorted(kinds)))
            )
    return Inventory(tuple(found), len(snapshots), len(snapshots) < LISTED_AT_MOST)


def _write(path: Path, journal: dict[str, Any]) -> None:
    """Replace the journal in one step: a reader sees the old one or the new one, never half."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(journal, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _read(path: Path) -> dict[str, Any]:
    journal = json.loads(path.read_text(encoding="utf-8"))
    if journal.get("version") != JOURNAL_VERSION or not isinstance(journal.get("items"), list):
        raise ValueError("quarantine_journal_unreadable")
    return journal


def quarantine(
    adapter: Any,
    context: Any,
    findings: Iterable[Finding],
    journal_path: Path,
    *,
    journal_id: str,
) -> dict[str, Any]:
    """Archive each finding at the revision it was found at, recording every step."""

    if journal_path.exists():
        journal = _read(journal_path)
        if journal["journal_id"] != journal_id:
            raise ValueError("quarantine_journal_belongs_to_another_run")
    else:
        journal = {
            "version": JOURNAL_VERSION,
            "journal_id": journal_id,
            "items": [
                {**asdict(item), "categories": list(item.categories), "state": "planned"}
                for item in findings
            ],
        }
        _write(journal_path, journal)
    for item in journal["items"]:
        if item["state"] != "planned":
            continue
        result = adapter.archive(
            context,
            TargetRevision(memory_id=UUID(item["memory_id"]), expected_revision=item["revision"]),
            idempotency_key=f"neo-quarantine:{journal_id}:{item['memory_id']}:{item['revision']}",
        )
        mutation = getattr(result, "mutation", None)
        if mutation is not None and mutation.outcome is MemoryOutcome.ARCHIVED:
            item["state"] = "archived"
            item["archived_revision"] = mutation.current_revision
        else:
            # Changed since the inventory, or refused: left exactly as it is.
            item["state"] = "left_unchanged"
            item["reason"] = str(
                getattr(mutation, "rejection_code", None)
                or getattr(mutation, "error_code", None)
                or getattr(result, "reason", None)
                or "not_archived"
            )
        _write(journal_path, journal)
    return journal


def restore(adapter: Any, context: Any, journal_path: Path) -> dict[str, Any]:
    """Put back every memory this journal archived."""

    journal = _read(journal_path)
    current = {
        str(snapshot.memory_id): snapshot
        for snapshot in adapter.list_active_memories(
            context, include_archived=True, limit=LISTED_AT_MOST
        )
    }
    for item in journal["items"]:
        if item["state"] != "archived":
            continue
        snapshot = current.get(item["memory_id"])
        status = str(getattr(snapshot, "status", ""))
        if snapshot is None or status.rsplit(".", 1)[-1].lower() != "archived":
            item["state"] = "restore_skipped"
            item["reason"] = "no_longer_archived"
            _write(journal_path, journal)
            continue
        result = adapter.restore(
            context,
            TargetRevision(
                memory_id=UUID(item["memory_id"]), expected_revision=int(snapshot.revision)
            ),
            idempotency_key=f"neo-quarantine-restore:{journal['journal_id']}:{item['memory_id']}",
            mode=RestoreMode.ARCHIVED_ONLY,
        )
        mutation = getattr(result, "mutation", None)
        if mutation is not None and mutation.outcome is MemoryOutcome.RESTORED:
            item["state"] = "restored"
        else:
            item["state"] = "restore_failed"
            item["reason"] = str(getattr(mutation, "rejection_code", None) or "not_restored")
        _write(journal_path, journal)
    return journal
