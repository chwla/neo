"""Memory extraction on Neo's built-in engine.

The same two questions and the same transport as on Ollama (``extraction``), asked of the
model that is already loaded for chat. Only ever a model on this machine: what is read is
what someone wrote in a conversation.

Post-turn extraction runs as background work (``scheduler``). It then uses what is loaded
or what fits in free memory, never reloads or unloads a model, and raises ``Preempted``
when it has to wait.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.core.config import Settings, get_settings
from app.services.llm_registry.engines import (
    NATIVE_ENGINE_KEY,
    engine_traits,
    runs_on_this_machine,
)
from app.services.memory.extraction import (
    ExtractionModelError,
    ExtractionModelTimeout,
    ExtractionProviderKind,
    ProviderResponseMetadata,
    TwoStageExtraction,
    _content_metadata,
    _JsonHttpExtractionProvider,
)
from app.services.memory.settings import MemorySettings

#: The routes whose model may read a conversation for what to remember, in order.
_ROUTES = ("chat", "agent", "research")
#: Room for the eight facts the first question allows; the answers are short.
_MAX_OUTPUT_TOKENS = 1024
#: Below this there is no room for an answer, and the model needs a larger context.
_MIN_OUTPUT_TOKENS = 256


def _named_in_settings(settings: Settings) -> bool:
    """Whether the settings name the server or the model that memories are extracted with."""

    return bool(
        settings.memory_extraction_provider != "ollama"
        or settings.memory_extraction_endpoint.strip()
        or settings.memory_extraction_model.strip()
    )


def native_extraction_model(
    settings: Settings, instead: Mapping[str, tuple[dict, dict]] | None = None
) -> str | None:
    """The model on the built-in engine that memories are extracted with, if it is one.

    The one someone chats with; with a hosted chat model, one on this machine that another
    feature uses. An extraction server or model named in the settings comes first.
    ``instead`` gives routes the provider and model of a choice that is not made yet.
    """

    if not settings.native_runtime_enabled or _named_in_settings(settings):
        return None
    from app.services.llm_registry.service import LLMRegistryService

    try:
        service = LLMRegistryService(initialize=False)
        for name in _ROUTES:
            route = service.get_route(name) or {}
            provider, model = (instead or {}).get(name) or (
                service.get_provider(route.get("provider_id") or ""),
                service.get_model(route.get("model_id") or ""),
            )
            if not provider or not model or not provider["enabled"] or not model["enabled"]:
                continue
            traits = engine_traits(provider)
            if traits.managed:
                return str(model["model_name"])
            if name == "chat" and traits.local:
                return None  # chats with Ollama: the memory settings decide, as before
    except Exception:  # noqa: BLE001 - no registry: the memory settings decide
        return None
    return None


def with_chat_model(
    memory: MemorySettings, instead: Mapping[str, tuple[dict, dict]] | None = None
) -> MemorySettings:
    """The memory settings, on the Ollama model someone chats with when Neo's own is not there.

    Memories are extracted with Neo's default model. When Ollama does not have it, the
    features nobody set follow the chat model (``LLMRegistryService.followers``), and the
    route for short background work says which that is. A model or a server named in the
    settings comes first.
    """

    settings = get_settings()
    if _named_in_settings(settings) or not engine_traits(memory.extraction_provider).local:
        return memory
    from app.services.llm_registry.service import LLMRegistryService

    try:
        service = LLMRegistryService(initialize=False)
        route = service.get_route("summarization") or {}
        chosen = (instead or {}).get("summarization")
        if chosen is None and (route.get("metadata") or {}).get("source") != "follows_chat":
            return memory
        provider, model = chosen or (
            service.get_provider(route["provider_id"]), service.get_model(route["model_id"])
        )
        traits = engine_traits(provider)
        if (
            traits.local and not traits.managed and provider["enabled"] and model["enabled"]
            and str(provider.get("base_url") or "").rstrip("/") == settings.ollama_url.rstrip("/")
            and runs_on_this_machine(provider, model)
        ):
            return replace(memory, extraction_model=str(model["model_name"]))
    except Exception:  # noqa: BLE001 - no registry: the memory settings decide
        return memory
    return memory


class NativeExtractionProvider(TwoStageExtraction, _JsonHttpExtractionProvider):
    provider_kind = ExtractionProviderKind.NATIVE
    envelope_shape = "native_two_stage_v1"

    def __init__(self, model: str, **options: Any) -> None:
        super().__init__(NATIVE_ENGINE_KEY, model=model, **options)

    def _failed(self, code: str) -> ExtractionModelError:
        kind = ExtractionModelTimeout if code == "model_timeout" else ExtractionModelError
        return kind(
            code,
            metadata=ProviderResponseMetadata(
                provider_kind=self.provider_kind.value, sanitized_failure_code=code
            ),
        )

    def _chat_json(
        self,
        *,
        system: str,
        user: str,
        schema: dict[str, Any],
        forbidden_texts: Sequence[str],
    ) -> dict[str, Any]:
        from app.services.local_models import store
        from app.services.native_runtime import residency
        from app.services.native_runtime.client import thinking_off
        from app.services.native_runtime.supervisor import EngineError
        from app.services.provider_runtime.scheduler import Preempted, current_token

        entry = store.get(self.model)
        if not get_settings().native_runtime_enabled or entry is None:
            raise self._failed("model_not_available")
        if not store.check_files(entry)[0]:
            raise self._failed("model_not_available")
        token = current_token.get()
        # Three bytes a token: a little over for English, and about right for scripts that
        # take a token per character.
        prompt = len(f"{system}{user}".encode()) // 3 + 64
        needed = prompt + _MAX_OUTPUT_TOKENS
        loaded = int((residency.loaded(self.model) or {}).get("context_length") or 0)
        if prompt + _MIN_OUTPUT_TOKENS <= loaded < needed:
            needed = loaded  # a shorter answer rather than a reload
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "temperature": 0,
            "cache_prompt": True,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "memory", "schema": schema},
            },
            **thinking_off(entry, needed - prompt, structured=True),
        }

        def ask() -> tuple[int, bytes] | None:
            """The engine's reply; None when the engine itself stopped running."""

            with residency.hold(
                entry,
                needed,
                background=token is not None,
                should_stop=lambda: token is not None and token.cancelled,
            ) as instance:
                self.endpoint = f"{instance.base_url}/chat/completions"
                self._bearer_token = instance.key
                try:
                    return self._post(payload, forbidden_texts=forbidden_texts)
                except ExtractionModelError:
                    residency.note_crash(entry, instance)
                    if instance.exited_event.is_set():
                        return None
                    raise

        try:
            # A crash loses nobody's memory: the question is asked once more.
            reply = ask() or ask()
        except residency.Interrupted as exc:
            raise Preempted(str(exc)) from None
        except EngineError as exc:
            raise self._failed(f"engine_{exc.category}") from None
        if reply is None:
            raise self._failed("engine_crashed")
        status, body = reply
        metadata = _content_metadata(
            self.provider_kind, body, http_status=status, response_envelope_shape="openai_chat_v1"
        )
        try:
            parsed = json.loads(json.loads(body)["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError):
            parsed = None
        if not isinstance(parsed, dict):
            raise ExtractionModelError("malformed_model_json", metadata=metadata)
        return parsed
