"""An honest word when a small model has worked in the person's apps.

Tried on made-up apps and on a real Mac: a model of 3 billion parameters says "New note created"
over an empty note, one of 8 billion does the task. What a model is comes from what its server
or its own name says about its size. Where neither says anything, nothing is claimed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

#: Billions of parameters. Below it a finished task is worth a look by the person.
ENOUGH = 7.0
_SIZE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([MB])(?![a-z0-9])", re.I)


def billions(text: str) -> float | None:
    """``3.2B`` and ``137M``, or the size inside a name such as ``llama3.2:3b``."""

    sizes = [float(number) / (1000 if unit in "mM" else 1) for number, unit in _SIZE.findall(text)]
    return max(sizes) if sizes else None


def caution(model_name: str, models: Iterable[dict[str, Any]], tools: Iterable[str]) -> str:
    """What to add to the end of a task, or nothing."""

    if not model_name or not any(name.startswith("computer_") for name in tools):
        return ""
    row = next((row for row in models if row.get("model_name") == model_name), {})
    size = billions(str((row.get("metadata") or {}).get("parameter_size") or ""))
    size = size if size is not None else billions(model_name)
    if size is None or size >= ENOUGH:
        return ""
    return (
        f"Please check this in the app yourself. {model_name} is a small AI model, and small "
        "ones often say something is done when it is not. A larger model does this better."
    )
