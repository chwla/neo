from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

from app.services.llm import BaseLLMClient, LLMChatResult, LLMMessage, call_label
from app.services.provider_runtime import streaming
from app.services.provider_runtime.errors import (
    ContextTooLargeError,
    ProviderFailure,
    user_message,
)
from app.services.provider_runtime.rate_limits import seconds_left
from app.services.provider_runtime.service import ProviderRuntimeService
from app.services.provider_runtime.streaming import wait_for_update


def _failure(
    message: str,
    category: str | None,
    fallback: str,
    *,
    detail: str = "",
    provider: str = "",
) -> Exception:
    """Turn a failed runtime request into an exception that is safe to surface.

    ``message`` is written by the runtime, never by the provider, so it can be shown as
    it stands. Carrying the runtime's category onto the exception is what lets the
    caller answer "Ollama is unavailable" rather than reporting an internal fault.
    """

    if category == "context_too_large":
        return ContextTooLargeError(message or fallback)
    return ProviderFailure(
        message or user_message(category, provider) or fallback,
        category=category or "provider_error",
        detail=detail,
        provider=provider,
    )


def _raise_if_stopped(scope: streaming.StopScope | None) -> None:
    if scope is not None and scope.stopped:
        raise streaming.StreamStopped("the caller stopped this model call")


class ProviderRuntimeClient(BaseLLMClient):
    def __init__(
        self,
        route_name: str = "chat",
        *,
        num_predict: int | None = None,
        timeout: int | None = None,
        disable_thinking: bool = False,
    ) -> None:
        self.route_name, self.num_predict, self.timeout = route_name, num_predict, timeout
        self.disable_thinking = disable_thinking
        #: How many times in a row a request waits for the next minute when an AI elsewhere was
        #: asked too much in this one. For tasks, which share that minute with the tasks beside
        #: them. A chat says so instead: somebody is waiting there.
        self.waits = 0
        self.on_wait: Any = None
        # Profile initialization owns schema creation. Model requests must not
        # run SQLite DDL in their hot path.
        self.runtime = ProviderRuntimeService(initialize=False, disable_thinking=disable_thinking)
        self.model = "runtime"
        self.last_metadata: dict[str, Any] = {}
        #: Every provider request this client made, in order. A chat turn reads
        #: these from all of its clients to count its model calls exactly.
        self.request_ids: list[str] = []
        #: Which of them a hosted fallback answered, and which model that was.
        self.cloud: dict[str, str] = {}
        #: The requests a model that does not run on this computer answered.
        self.elsewhere: set[str] = set()

    def derive(
        self,
        *,
        disable_thinking: bool | None = None,
        num_predict: int | None = None,
    ) -> ProviderRuntimeClient:
        """A sibling client on the same route with different generation settings.

        Used for the small structured calls a turn makes before it answers --
        routing, calendar extraction, query planning -- which must never spend
        their budget reasoning, whatever the answer itself is allowed to do.
        """

        return ProviderRuntimeClient(
            self.route_name,
            num_predict=num_predict if num_predict is not None else self.num_predict,
            timeout=self.timeout,
            disable_thinking=(
                self.disable_thinking if disable_thinking is None else disable_thinking
            ),
        )

    def is_available(self) -> bool:
        try:
            return self.runtime.health_check(route_name=self.route_name)["status"] == "healthy"
        except Exception:
            return False

    def model_is_installed(self) -> bool:
        return self.is_available()

    def supports_tools(self) -> bool:
        """Whether the routed model advertises native tool calling.

        ``supports_tools`` has been on the model record since the registry was
        added but was never read; it is the capability probe that decides between
        the native transport and the parsed-text fallback.
        """

        try:
            from app.services.llm_registry.providers import build_client
            from app.services.provider_runtime.router import select

            route = select("chat", self.route_name)
            if bool((route.get("model_record") or {}).get("supports_tools")):
                return True
            # The registry flag defaults to false and nothing populates it, so a
            # false there means "unknown", not "unsupported". Ask the provider
            # before downgrading a capable model to the text fallback.
            client = build_client(route["provider_record"], route["model_record"])
            probe = getattr(client, "supports_tools", None)
            return bool(probe()) if callable(probe) else False
        except Exception:
            return False

    def supports_vision(self) -> bool:
        """Whether the routed model can be shown images.

        Chat asks this before attaching gallery images; a model that cannot see gets
        their captions instead. Without it chat always took the caption path, even for
        a vision model. The registry flag is the user's own statement and wins; a
        false there means "unknown", so the provider is asked next where it can say
        (Ollama reports a model's capabilities). Anything that cannot answer is blind.
        """

        try:
            from app.services.llm_registry.providers import build_client
            from app.services.provider_runtime.router import select

            route = select("chat", self.route_name)
            if bool((route.get("model_record") or {}).get("supports_vision")):
                return True
            client = build_client(route["provider_record"], route["model_record"])
            probe = getattr(client, "supports_vision", None)
            return bool(probe()) if callable(probe) else False
        except Exception:
            return False

    def chat_with_metadata(self, *args: Any, **kwargs: Any) -> LLMChatResult:
        for waited in range(self.waits + 1):
            try:
                return self._ask(*args, **kwargs)
            except ProviderFailure as exc:
                if exc.category != "rate_limited" or waited == self.waits:
                    raise
            if self.on_wait is not None:
                self.on_wait()
            self._wait_for_the_next_minute()
        raise AssertionError("unreachable")

    @staticmethod
    def _wait_for_the_next_minute() -> None:
        scope = streaming.current_scope()
        until = time.monotonic() + seconds_left() + 1
        while time.monotonic() < until:
            _raise_if_stopped(scope)
            time.sleep(0.5)

    def _ask(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Any = None,
    ) -> LLMChatResult:
        # The turn this call is part of, if any. Stopping it ends the call at once on a
        # local engine, which would otherwise finish a helper's work (reading a long
        # message to route it, say) while the next message waited behind it.
        scope = streaming.current_scope()
        _raise_if_stopped(scope)
        result = self.runtime.complete(
            request_type="chat",
            route_name=self.route_name,
            messages=messages,
            max_tokens=num_predict or self.num_predict,
            metadata={"temperature": temperature},
            tools=tools,
            timeout=self.timeout,
            json_schema=json_schema,
            should_stop=should_stop,
            **({"turn_stopped": lambda: scope.stopped} if scope is not None else {}),
        )
        _raise_if_stopped(scope)
        if result.status != "completed":
            raise _failure(
                result.content,
                result.error_category,
                "Provider runtime request failed safely.",
                detail=result.error_detail,
                provider=str(result.route.get("provider") or ""),
            )
        self.request_ids.append(result.request_id)
        cloud = result.route.get("cloud")
        if cloud:
            self.cloud[result.request_id] = cloud
        if result.route.get("elsewhere"):
            self.elsewhere.add(result.request_id)
        request = self.runtime.request(result.request_id) or {}
        thinking = (request.get("metadata") or {}).get("thinking")
        self.runtime.release(result.request_id)
        self.last_metadata = {
            "provider_request_id": result.request_id,
            "route_name": result.route.get("route_name"),
            "provider_id": result.route.get("provider_id"),
            "model_id": result.route.get("model_id"),
            "fallback_used": len(result.fallback_chain) > 1,
            "finish_reason": result.finish_reason,
        }
        return LLMChatResult(
            content=result.content,
            source_label=call_label(messages),
            tool_calls=result.tool_calls,
            thinking=str(thinking) if thinking else None,
            prompt_tokens=result.usage.get("prompt_tokens"),
            completion_tokens=result.usage.get("completion_tokens"),
            total_tokens=result.usage.get("total_tokens"),
            duration_ms=result.latency_ms,
            route_name=self.last_metadata["route_name"],
            provider_id=self.last_metadata["provider_id"],
            model_id=self.last_metadata["model_id"],
            provider_name=result.route.get("provider"),
            model_name=result.route.get("model"),
            fallback_used=self.last_metadata["fallback_used"],
            cloud=cloud,
            provider_request_id=result.request_id,
            finish_reason=result.finish_reason,
            load_ms=result.usage.get("load_ms"),
            prefill_ms=result.usage.get("prefill_ms"),
            decode_ms=result.usage.get("decode_ms"),
        )

    def _note_who_answered(self, session: dict[str, Any]) -> None:
        """Also for a stream that was left: what it said may be kept, with who said it."""

        metadata = session.get("metadata") or {}
        self.last_metadata = {
            "provider_request_id": session.get("id"),
            "route_name": session.get("route_name") or self.route_name,
            "provider": session.get("provider_name"),
            "model": session.get("model_name"),
            "fallback_used": bool(session.get("fallback_chain")),
            "finish_reason": metadata.get("finish_reason"),
        }
        if cloud := metadata.get("cloud"):
            self.cloud[session["id"]] = cloud
        if metadata.get("elsewhere"):
            self.elsewhere.add(session["id"])

    def chat_stream(
        self, messages: list[LLMMessage], temperature: float = 0.4, num_predict: int | None = None
    ) -> Iterator[dict[str, Any]]:
        session = self.runtime.start_stream(
            request_type="chat",
            route_name=self.route_name,
            messages=messages,
            max_tokens=num_predict or self.num_predict,
            metadata={"temperature": temperature},
            timeout=self.timeout,
        )
        self.request_ids.append(session["id"])
        seen = 0
        seen_thinking = 0
        settled = False
        try:
            yield {"type": "start", "request_id": session["id"]}
            while session["status"] in {"running", "streaming"}:
                # CPU-only inference shares this machine with Neo. Polling and
                # reopening SQLite 50 times/second competes with prompt evaluation.
                wait_for_update(session["id"])
                session = self.runtime.request(session["id"]) or session
                partial = (session.get("metadata") or {}).get("partial_response", "")
                thinking = (session.get("metadata") or {}).get("thinking", "")
                if len(thinking) > seen_thinking:
                    yield {"type": "thinking", "content": thinking[seen_thinking:]}
                    seen_thinking = len(thinking)
                if len(partial) > seen:
                    yield {"type": "chunk", "content": partial[seen:]}
                    seen = len(partial)
            settled = True
        finally:
            if not settled:
                # The caller stopped reading before the model finished: the person
                # pressed Stop, or the turn was cancelled. Stop the model as well,
                # rather than let it keep generating a reply nobody will see.
                self.runtime.cancel_stream(session["id"])
                self._note_who_answered(session)
            self.runtime.release(session["id"])
        scope = streaming.current_scope()
        if session["status"] == "cancelled" and scope is not None and scope.stopped:
            raise streaming.StreamStopped("the caller stopped this model call")
        if session["status"] == "completed":
            usage = session.get("provider_usage") or {}
            self._note_who_answered(session)
            thinking = (session.get("metadata") or {}).get("thinking")
            yield {
                "type": "done",
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"),
                "duration_ms": session.get("latency_ms"),
                "thinking": str(thinking) if thinking else None,
                "load_ms": usage.get("load_ms"),
                "prefill_ms": usage.get("prefill_ms"),
                "decode_ms": usage.get("decode_ms"),
                **self.last_metadata,
            }
        else:
            raise _failure(
                str(session.get("error_message") or ""),
                session.get("error_category"),
                "Provider stream failed safely.",
                detail=str((session.get("metadata") or {}).get("error_detail") or ""),
                provider=str(session.get("provider_name") or ""),
            )
