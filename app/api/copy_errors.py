"""Turn a copy refusal into the same answer at every entry point."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException

from app.services.agent_core import copies
from app.services.agent_core.copy_files import CopyError


def refusal(exc: CopyError, *, review_chat: int | None = None) -> HTTPException:
    detail = {"code": exc.code, "message": str(exc), "files": exc.files}
    if isinstance(exc, copies.FolderChoice):
        detail["choices"] = ["copy", "same"]
    if exc.code == "copy_work":
        detail.update(exc.files[0])
    if exc.code == "changed" and review_chat is not None:
        detail["review"] = copies.review(review_chat)
    return HTTPException(400 if exc.code in {"copy", "too_big"} else 409, detail)


@contextmanager
def copy_errors(*, review_chat: int | None = None) -> Iterator[None]:
    try:
        yield
    except CopyError as exc:
        raise refusal(exc, review_chat=review_chat) from exc
    except sqlite3.Error as exc:
        raise HTTPException(409, "Neo could not save the changes. Check the disk space.") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, "Neo could not open the folder or its copy.") from exc
