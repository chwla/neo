"""Reads attached documents in the background, one at a time, and keeps what they say.

A text layer takes a moment; a long scan takes a second or so a page. The upload never waits for
that: the file is there at once and says how far its reading is. Reading that Neo's end broke
off is taken up again when somebody asks about the file.
"""

from __future__ import annotations

import contextvars
import logging
import threading
from collections import deque
from pathlib import Path

from app.core.config import active_profile_storage_dir
from app.services.documents import formats, ocr
from app.services.files import store
from app.services.files.safety import is_image

_LOG = logging.getLogger("neo.documents")

#: ``metadata["reading"]``: not begun or not finished, done, or not possible.
WAITING, READ, FAILED = "waiting", "read", "failed"

_LOCK = threading.Condition()
_QUEUE: deque[tuple[tuple[str, str], contextvars.Context]] = deque()
_NOW: dict[tuple[str, str], tuple[int, int]] = {}
_STOP: set[tuple[str, str]] = set()
_worker: threading.Thread | None = None


def _key(file_id: str) -> tuple[str, str]:
    return active_profile_storage_dir.get() or "", file_id


def kind_of(item: dict) -> str | None:
    """What a stored file is read as; None for plain text, which is read on the spot."""

    extension = str(item.get("extension") or "").lower()
    if extension in formats.KINDS:
        return extension
    return "picture" if is_image(str(item.get("filename") or "")) else None


def state(item: dict) -> str | None:
    return (item.get("metadata") or {}).get("reading")


def start(item: dict) -> None:
    """Have a file read, unless it was or is about to be."""

    global _worker

    if kind_of(item) is None or state(item) in (READ, FAILED):
        return
    key = _key(item["id"])
    with _LOCK:
        if key in _NOW:
            return
        _NOW[key] = (0, 0)
        _QUEUE.append((key, contextvars.copy_context()))
        if _worker is None:
            _worker = threading.Thread(target=_work, name="neo-documents", daemon=True)
            _worker.start()


def progress(file_id: str) -> tuple[int, int] | None:
    """How many pages of how many are read, while it is being read."""

    with _LOCK:
        return _NOW.get(_key(file_id))


def stop(file_id: str) -> None:
    """The file is gone; what is being read of it is no longer needed."""

    with _LOCK:
        if (key := _key(file_id)) in _NOW:
            _STOP.add(key)


def wait(file_id: str, seconds: float) -> bool:
    """Whether it is no longer being read, at the latest after ``seconds``."""

    key = _key(file_id)
    with _LOCK:
        return _LOCK.wait_for(lambda: key not in _NOW, seconds)


def _work() -> None:
    global _worker

    while True:
        with _LOCK:
            if not _QUEUE:
                _worker = None
                return
            key, context = _QUEUE.popleft()
        try:
            context.run(_read, key)
        except Exception:  # noqa: BLE001 - the next file is read all the same
            _LOG.exception("document_reading_failed")
        finally:
            with _LOCK:
                _NOW.pop(key, None)
                _STOP.discard(key)
                _LOCK.notify_all()


def _read(key: tuple[str, str]) -> None:
    item = store.get_file(key[1], include_deleted=True)
    if item is None or state(item) in (READ, FAILED):
        return

    def said(done: int, total: int) -> None:
        with _LOCK:
            _NOW[key] = (done, total)

    def gone() -> bool:
        with _LOCK:
            return key in _STOP

    try:
        text, about = _text_of(item, said, gone)
    except formats.Unreadable as exc:
        text, about = None, {"reading": FAILED, "problem": str(exc)}
    except Exception:  # noqa: BLE001 - a file that breaks its reader is told as one
        _LOG.warning("document_unreadable", exc_info=True)
        text, about = None, {"reading": FAILED, "problem": "The file could not be read."}
    if gone():
        return
    now = store.get_file(key[1], include_deleted=True)
    if now is None:
        return
    metadata = {**(now.get("metadata") or {}), **about}
    # Reading it changes nothing about when the person changed it.
    store.update_file(key[1], {"extracted_text": text, "metadata_json": metadata,
                               "updated_at": now["updated_at"]})


def _text_of(item: dict, said, gone) -> tuple[str | None, dict]:
    from app.core.config import get_settings

    path = Path(item["storage_path"])
    kind = kind_of(item)
    if kind == "picture":
        if not ocr.available():
            return None, {"reading": READ, "text_found": False}
        text = ocr.picture(path, gone).strip()
        return text or None, {"reading": READ, "text_found": bool(text), "from_picture": True}

    found = formats.read(str(kind), path.read_bytes(), said)
    unread = 0
    if found.scanned:
        if ocr.available():
            unread = _read_scans(path, found, said, gone)
        else:
            unread = len(found.scanned)
    text = found.text()
    if not text.strip():
        if found.scanned:
            raise formats.Unreadable(
                "It is a scan, and this computer has nothing that reads text in pictures."
                if not ocr.available() else "No text could be read in it."
            )
        raise formats.Unreadable("There is no text in it.")
    limit = get_settings().workspace_extracted_text_max_chars
    return text[:limit], {
        "reading": READ,
        "preview_supported": True,
        "pages": found.total,
        "part": formats.KINDS[found.kind],
        "extracted_chars": min(len(text), limit),
        "truncated": len(text) > limit or found.cut,
        **({"from_picture": True} if len(found.scanned) * 2 > found.total else {}),
        **({"pages_not_read": unread} if unread else {}),
    }


def _read_scans(path: Path, found: formats.Read, said, gone) -> int:
    """Fill in the pages that are pictures. Returns how many stayed without text."""

    parts, empty = dict(enumerate(found.parts)), 0
    done = 0
    try:
        for number, text in zip(found.scanned, ocr.pages(path, found.scanned, gone), strict=False):
            done += 1
            said(done, len(found.scanned))
            empty += not text.strip()
            parts[number] = (parts[number][0], text.strip())
    except ocr.CannotRead:
        pass
    found.parts = [parts[at] for at in sorted(parts)]
    return len(found.scanned) - done + empty
