"""Reading a message for memories with the online model that has just answered it.

For the person who has no model on this computer. The model gets the message it has seen
already and Neo's own instruction, never another memory, and only when it was the one asked:
a message to Claude Code is not shown to whatever else the person has connected. The request
goes the same way as every other (``provider_runtime``), so its limits, its record and the
check on what leaves (``outbound.for_remote``) all apply, and what comes back passes the same
grounding and policy as a local model's answer.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from typing import Any

import requests

from app.services.agent_core.types import EXTERNAL_EXECUTORS
from app.services.memory.extraction import (
    ExtractionModelError,
    ExtractionModelTimeout,
    ExtractionProviderKind,
    ProviderResponseMetadata,
    TwoStageExtraction,
)
from app.services.memory.settings import MemorySettings

_LOG = logging.getLogger("neo.memory.extraction")
_MAX_OUTPUT_TOKENS = 1024
_TIMEOUT_SECONDS = 60
#: Whether the model for memories is there is asked again after this long.
_LOOK_AGAIN_SECONDS = 60.0
_ready: dict[tuple[str, str], tuple[float, bool]] = {}
#: The online model that the message being read was said to (``factory.who_was_asked``).
said_to: ContextVar[str | None] = ContextVar("memory_said_to", default=None)


class SaidToAnother(Exception):
    """The chat was set to another online model while the message waited to be read. That one
    is not shown it: the message waits for the model it was said to."""


def _only_who_was_asked(chosen: dict[str, Any]) -> None:
    who = said_to.get()
    if who is not None and who != f"{chosen.get('provider_id')}/{chosen.get('model_id')}":
        raise SaidToAnother


def online_reader(route: str | None, settings: MemorySettings) -> ChatModelExtraction | None:
    """The online model behind ``route``, if it is needed: nothing here can do the reading."""

    # A coding app reads for itself or not at all.
    if not route or route in EXTERNAL_EXECUTORS or local_model_ready(settings):
        return None
    from app.services.llm import get_llm_client
    from app.services.llm_registry.engines import runs_on_this_machine
    from app.services.provider_runtime.router import select

    try:
        chosen = select("chat", route)
        if runs_on_this_machine(chosen["provider_record"], chosen["model_record"]):
            return None
        name = str(chosen["model_record"]["model_name"])
    except Exception:  # noqa: BLE001 - nothing usable is connected
        return None
    _only_who_was_asked(chosen)
    return ChatModelExtraction(
        name,
        get_llm_client(
            num_predict=_MAX_OUTPUT_TOKENS, timeout=_TIMEOUT_SECONDS, route_name=route,
            disable_thinking=True,
        ),
        still=lambda: _only_who_was_asked(select("chat", route)),
    )


def local_model_ready(settings: MemorySettings) -> bool:
    """Whether Ollama runs and has the model that memories are read with."""

    if settings.extraction_provider != "ollama":
        return True  # a server of their own: it is named in the settings
    root = settings.extraction_endpoint.split("/api/")[0].rstrip("/")
    key = (root, settings.extraction_model)
    looked, ready = _ready.get(key, (float("-inf"), False))
    if time.monotonic() - looked > _LOOK_AGAIN_SECONDS:
        try:
            listed = requests.get(f"{root}/api/tags", timeout=2).json().get("models") or []
            names = {str(model.get("name") or "") for model in listed}
            ready = bool(names & {key[1], f"{key[1]}:latest"})
        except (requests.RequestException, ValueError, AttributeError):
            ready = False
        _ready[key] = (time.monotonic(), ready)
    return ready


class ChatModelExtraction(TwoStageExtraction):
    provider_kind = ExtractionProviderKind.CHAT_MODEL
    envelope_shape = "chat_model_two_stage_v1"
    #: Whether a new fact repeats a saved one is asked of a model on this computer only: it
    #: would have to be shown the saved one. Without it the rules decide.
    compare = None

    def __init__(
        self, model: str, client: Any, still: Callable[[], None] = lambda: None
    ) -> None:
        self.model, self._client, self.call_count = model, client, 0
        self._still = still

    def _chat_json(
        self, *, system: str, user: str, schema: dict[str, Any], forbidden_texts: Sequence[str]
    ) -> dict[str, Any]:
        from app.services.llm import LLMMessage

        self._still()
        self.call_count += 1
        shape = f"Answer only with JSON of this shape: {json.dumps(schema, ensure_ascii=False)}"
        try:
            answer = self._client.chat_with_metadata(
                [
                    LLMMessage(role="system", content=f"{system}\n\n{shape}"),
                    LLMMessage(role="user", content=user),
                ],
                0.0,
                _MAX_OUTPUT_TOKENS,
                json_schema=schema,
            )
        except Exception as exc:  # noqa: BLE001 - its text may quote the person, so only its kind
            code = getattr(exc, "category", None) or getattr(exc, "code", None) or "model_failed"
            raise self._failed(str(code)) from None
        parsed = json_object(getattr(answer, "content", "") or "")
        if parsed is None:
            raise self._failed("malformed_model_json")
        return parsed

    def _failed(self, code: str) -> ExtractionModelError:
        kind = ExtractionModelTimeout if "timeout" in code else ExtractionModelError
        return kind(
            "model_timeout" if kind is ExtractionModelTimeout else code,
            metadata=ProviderResponseMetadata(
                provider_kind=self.provider_kind.value, sanitized_failure_code=code
            ),
        )


def json_object(text: str) -> dict[str, Any] | None:
    """The JSON object in an answer, also when the model wrapped it in a code block."""

    start, end = text.find("{"), text.rfind("}")
    try:
        found = json.loads(text[start : end + 1]) if 0 <= start < end else None
    except ValueError:
        return None
    return found if isinstance(found, dict) else None
