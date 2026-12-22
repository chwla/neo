from typing import Any

from app.services.evaluation import redaction
from app.services.memory import copies

__all__ = ["redact"]


def redact(value: Any) -> Any:
    """Known key shapes and paths, then any credential said in words (``memory.copies``)."""

    return copies.data(redaction.redact(value))
