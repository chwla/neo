from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import requests

from app.services.llm import (
    BaseLLMClient,
    LLMChatResult,
    LLMMessage,
    ProviderUsagePersistenceError,
    call_label,
)
from app.services.llm_registry.engines import engine_traits, fallback_allowed, needs_permission
from app.services.llm_registry.providers import build_client
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.usage import record_call, safe_error
from app.services.provider_runtime.scheduler import Preempted, current_token


class RoutedLLMClient(BaseLLMClient):
    def __init__(
        self,
        route_name: str,
        *,
        config_id: str | None = None,
        num_predict: int | None = None,
        timeout: int | None = None,
        disable_thinking: bool = False,
    ) -> None:
        self.route_name = route_name
        self.disable_thinking = disable_thinking
        self.service = LLMRegistryService()
        self.route = self.service.resolve(route_name, config_id)
        self.num_predict, self.timeout = num_predict, timeout
        model = self.service.get_model(self.route["model_id"])
        self.model = model["model_name"] if model else "unconfigured"
        self.last_metadata: dict[str, Any] = {}
        #: Set by a caller whose work can be stopped while nobody else needs the engine.
        self.should_stop: Any = None

    def _target(
        self, fallback: bool = False, messages: list[LLMMessage] | None = None,
        output_limit: int | None = None,
    ):
        prefix = "fallback_" if fallback else ""
        provider_id, model_id = (
            self.route.get(f"{prefix}provider_id"),
            self.route.get(f"{prefix}model_id"),
        )
        if not provider_id or not model_id:
            return None
        provider, model = self.service.get_provider(provider_id), self.service.get_model(model_id)
        if not provider or not model:
            raise LookupError("Configured LLM provider/model was not found.")
        try:
            client = build_client(
                provider, model, timeout=self.timeout, num_predict=self.num_predict,
                num_ctx=self._needed(provider, model, messages, output_limit),
                # Only where Neo owns the engine: elsewhere requests stay as they were.
                disable_thinking=self.disable_thinking and engine_traits(provider).managed,
            )
        except Exception as exc:
            self._record_call(
                route_name=self.route_name,
                provider_id=provider["id"],
                model_id=model["id"],
                status="failed",
                error=safe_error(exc, provider),
                fallback_used=fallback,
            )
            raise
        return provider, model, client

    @staticmethod
    def _needed(provider, model, messages, output_limit) -> int | None:
        """The context this request needs on Neo's own engine, which would otherwise make
        room for a long one: more than a model has when memory is short, so background
        work would never get its turn. Other engines are sent what they always were."""

        if not messages or not engine_traits(provider).managed:
            return None
        from app.services.provider_runtime.budget import estimate_tokens
        from app.services.provider_runtime.service import needed_context

        estimate = estimate_tokens(messages, output_limit)
        return needed_context(
            provider, model, estimate["prompt_tokens_estimate"],
            estimate["completion_tokens_estimate"], messages,
        )

    def _stopped(self, token) -> bool:
        return bool(token and token.cancelled) or bool(self.should_stop and self.should_stop())

    def _extras(self, provider, json_schema) -> dict[str, Any]:
        traits, token = engine_traits(provider), current_token.get()
        extras: dict[str, Any] = {"json_schema": json_schema} if traits.managed else {}
        if traits.local and (token is not None or self.should_stop):
            extras["should_stop"] = lambda: self._stopped(token)
        return extras

    def _fallback(self, primary, messages, output_limit):
        """The fallback target, unless using it would send this out without consent."""

        fallback = self._target(True, messages, output_limit)
        if fallback and not fallback_allowed(self.route, primary[:2], fallback[:2]):
            return None
        return fallback

    @staticmethod
    def _record_call(**kwargs) -> None:
        try:
            record_call(**kwargs)
        except Exception as exc:
            raise ProviderUsagePersistenceError(str(exc)) from exc

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        return isinstance(exc, (requests.RequestException, TimeoutError, ConnectionError))

    def is_available(self) -> bool:
        try:
            target = self._target()
            return bool(target and target[2].is_available())
        except Exception:
            return False

    def model_is_installed(self) -> bool:
        try:
            target = self._target()
            return bool(target and target[2].model_is_installed())
        except Exception:
            return False

    def chat_with_metadata(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMChatResult:
        """``json_schema`` holds the answer to a shape, on Neo's own engine only."""

        effective_temperature = self.route.get("temperature")
        temperature = effective_temperature if effective_temperature is not None else temperature
        output_limit = num_predict or self.route.get("max_output_tokens") or self.num_predict
        primary = self._target(messages=messages, output_limit=output_limit)
        if not primary:
            raise RuntimeError(f"LLM route '{self.route_name}' has no primary provider/model.")
        try:
            result = primary[2].chat_with_metadata(
                messages, temperature, output_limit, **self._extras(primary[0], json_schema)
            )
            return self._success(result, primary[0], primary[1], False, messages)
        except Exception as exc:
            if isinstance(exc, Preempted) or self._stopped(current_token.get()):
                # Background work that made way for someone: not the model's failure.
                raise Preempted("the model was needed for something else") from None
            self._record_call(
                route_name=self.route_name,
                provider_id=primary[0]["id"],
                model_id=primary[1]["id"],
                status="failed",
                error=safe_error(exc, primary[0]),
                fallback_used=False,
            )
            fallback = self._fallback(primary, messages, output_limit)
            if not fallback or not self._retryable(exc):
                raise
            try:
                result = fallback[2].chat_with_metadata(
                    messages, temperature, output_limit, **self._extras(fallback[0], json_schema)
                )
                result = self._success(result, fallback[0], fallback[1], True, messages)
                if needs_permission(primary[:2], fallback[:2]):
                    result.cloud = (
                        f"{fallback[1].get('display_name') or fallback[1]['model_name']} "
                        f"({fallback[0]['name']})"
                    )
                return result
            except Exception as fallback_exc:
                self._record_call(
                    route_name=self.route_name,
                    provider_id=fallback[0]["id"],
                    model_id=fallback[1]["id"],
                    status="failed",
                    error=safe_error(fallback_exc, fallback[0]),
                    fallback_used=True,
                )
                raise

    def _success(self, result, provider, model, fallback_used, messages):
        result = result.model_copy(
            update={
                "route_name": self.route_name,
                "provider_id": provider["id"],
                "model_id": model["id"],
                "fallback_used": fallback_used,
                "source_label": call_label(messages),
            }
        )
        self._record_call(
            route_name=self.route_name,
            provider_id=provider["id"],
            model_id=model["id"],
            status="success",
            result=result,
            fallback_used=fallback_used,
        )
        self.last_metadata = {
            "route_name": self.route_name,
            "provider_id": provider["id"],
            "model_id": model["id"],
            "fallback_used": fallback_used,
        }
        return result

    def chat_stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        effective_temperature = self.route.get("temperature")
        temperature = effective_temperature if effective_temperature is not None else temperature
        output_limit = num_predict or self.route.get("max_output_tokens") or self.num_predict
        yielded = False
        primary = self._target(messages=messages, output_limit=output_limit)
        if not primary:
            raise RuntimeError(f"LLM route '{self.route_name}' has no primary provider/model.")
        started = time.perf_counter()
        try:
            for event in primary[2].chat_stream(messages, temperature, output_limit):
                yielded = yielded or event.get("type") == "chunk"
                if event.get("type") == "done":
                    result = LLMChatResult(
                        content="",
                        source_label=call_label(messages),
                        **{
                            k: event.get(k)
                            for k in (
                                "prompt_tokens",
                                "completion_tokens",
                                "total_tokens",
                                "duration_ms",
                            )
                        },
                    )
                    self._record_call(
                        route_name=self.route_name,
                        provider_id=primary[0]["id"],
                        model_id=primary[1]["id"],
                        status="success",
                        result=result,
                    )
                    event.update(
                        route_name=self.route_name,
                        provider_id=primary[0]["id"],
                        model_id=primary[1]["id"],
                        fallback_used=False,
                    )
                yield event
            return
        except Exception as exc:
            self._record_call(
                route_name=self.route_name,
                provider_id=primary[0]["id"],
                model_id=primary[1]["id"],
                status="failed",
                latency_ms=int((time.perf_counter() - started) * 1000),
                error=safe_error(exc, primary[0]),
            )
            fallback = self._fallback(primary, messages, output_limit)
            if yielded or not fallback or not self._retryable(exc):
                raise
        fallback_started = time.perf_counter()
        try:
            for event in fallback[2].chat_stream(messages, temperature, output_limit):
                if event.get("type") == "done":
                    result = LLMChatResult(
                        content="",
                        source_label=call_label(messages),
                        **{
                            k: event.get(k)
                            for k in (
                                "prompt_tokens",
                                "completion_tokens",
                                "total_tokens",
                                "duration_ms",
                            )
                        },
                    )
                    self._record_call(
                        route_name=self.route_name,
                        provider_id=fallback[0]["id"],
                        model_id=fallback[1]["id"],
                        status="success",
                        result=result,
                        fallback_used=True,
                    )
                    event.update(
                        route_name=self.route_name,
                        provider_id=fallback[0]["id"],
                        model_id=fallback[1]["id"],
                        fallback_used=True,
                    )
                yield event
        except Exception as exc:
            self._record_call(
                route_name=self.route_name,
                provider_id=fallback[0]["id"],
                model_id=fallback[1]["id"],
                status="failed",
                latency_ms=int((time.perf_counter() - fallback_started) * 1000),
                error=safe_error(exc, fallback[0]),
                fallback_used=True,
            )
            raise


def get_routed_client(
    route_name: str = "chat",
    *,
    config_id: str | None = None,
    num_predict: int | None = None,
    timeout: int | None = None,
) -> RoutedLLMClient:
    return RoutedLLMClient(
        route_name, config_id=config_id, num_predict=num_predict, timeout=timeout
    )
