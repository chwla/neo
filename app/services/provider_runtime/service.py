"""Bounded runtime owning all provider request audit and resilience behavior."""
# ruff: noqa: E501

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import requests

from app.core.config import get_settings
from app.services.llm import (
    GenerationCancelled,
    LLMMessage,
    forget_loaded_models,
    ollama_loaded_model,
    ollama_loaded_model_names,
)
from app.services.llm_registry.engines import (
    engine_key,
    engine_traits,
    fallback_allowed,
    loaded_model_names,
    needs_permission,
    runs_on_this_machine,
)
from app.services.llm_registry.providers import build_client
from app.services.memory.outbound import for_remote
from app.services.provider_runtime import memory_budget, pace, scheduler, store
from app.services.provider_runtime.budget import (
    DEFAULT_CONTEXT_WINDOW,
    context_check,
    estimate_tokens,
    fit_context,
    picture_tokens,
    tool_tokens,
)
from app.services.provider_runtime.errors import (
    IncompleteResponse,
    OutOfMemoryError,
    safe_error,
    user_message,
)
from app.services.provider_runtime.health import check
from app.services.provider_runtime.rate_limits import decision, local_guard
from app.services.provider_runtime.redaction import safe_stream_text, safe_value
from app.services.provider_runtime.retries import MAX_RETRIES, backoff_ms, retryable
from app.services.provider_runtime.router import select
from app.services.provider_runtime.streaming import cancel, clear, notify, start
from app.services.provider_runtime.types import RuntimeResult
from app.services.provider_runtime.usage import summary

#: Provider failures are recorded here in full. Everything the caller sees instead
#: carries only the one safe sentence from ``user_message``.
_LOG = logging.getLogger("neo.provider_runtime")
#: A provider record with no timeout of its own, as the registry's schema default has it.
DEFAULT_CALL_TIMEOUT = 60


_ACCEPTED: dict[Any, frozenset[str] | None] = {}


def _accepts(method: Any) -> frozenset[str] | None:
    """Keyword names a client's chat method takes; None when it takes any (``**kwargs``)."""
    key = getattr(method, "__func__", method)
    if key not in _ACCEPTED:
        try:
            parameters = inspect.signature(method).parameters.values()
        except (TypeError, ValueError):
            _ACCEPTED[key] = frozenset()
        else:
            if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters):
                _ACCEPTED[key] = None
            else:
                _ACCEPTED[key] = frozenset(p.name for p in parameters)
    return _ACCEPTED[key]


def _stream_options(client, max_tokens, metadata, cancelled) -> dict[str, Any]:
    """A streamed call's options; Stop is passed on to clients that can act on it at once.

    Without it the stream is checked for Stop only when the model sends something, and a
    local engine reading a long prompt sends nothing until it has read all of it.
    """
    kwargs: dict[str, Any] = {"num_predict": max_tokens, **_sampling(metadata)}
    accepted = _accepts(client.chat_stream)
    if cancelled is not None and (accepted is None or "should_stop" in accepted):
        kwargs["should_stop"] = cancelled.is_set
    return kwargs


def _chat(client, messages, max_tokens, tools, metadata, json_schema, should_stop):
    """One non-streamed call, passing structured output and cancellation where supported."""
    kwargs: dict[str, Any] = {"num_predict": max_tokens, "tools": tools, **_sampling(metadata)}
    accepted = _accepts(client.chat_with_metadata)
    for name, value in (("json_schema", json_schema), ("should_stop", should_stop)):
        if value is not None and (accepted is None or name in accepted):
            kwargs[name] = value
    return client.chat_with_metadata(messages, **kwargs)


def _sampling(metadata: dict[str, Any]) -> dict[str, float]:
    """Sampling options a caller asked for, passed to the provider client.

    Callers put ``temperature`` in the request metadata; without this the provider client
    fell back to its own default and a caller asking for near-deterministic output never got it.
    """
    value = metadata.get("temperature")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return {}
    return {"temperature": min(2.0, max(0.0, float(value)))}


#: What a request's reader is told of an answer while it is being written.
_STREAMED = ("partial_response", "thinking")
#: Usage fields a provider may report for one request.
_USAGE_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "load_ms",
    "prefill_ms",
    "decode_ms",
    "cached_tokens",
    "prefill_tokens",
)


def _result_usage(result: Any) -> dict[str, Any]:
    return {
        key: getattr(result, key, None)
        for key in _USAGE_KEYS
        if getattr(result, key, None) is not None
    }


_FALLBACK_WITHHELD = (
    " Its fallback is a hosted model, and Neo sends nothing there until you allow it in "
    "Settings, under AI and privacy."
)


#: Smallest output limit worth sending; below this a request is refused instead.
def _prompt_basis(messages: list[LLMMessage]) -> str | None:
    """Which built-in prompt a request carries, e.g. ``builtin:route_decision``.

    Recorded on the request row so the request log can tell the router, the query
    planner and the other built-in helpers apart. Only the basis of a public
    built-in label is kept, never any message text.
    """

    for message in messages:
        if getattr(message, "role", None) != "system":
            continue
        basis = getattr(getattr(message, "source_label", None), "basis", None)
        return basis if isinstance(basis, str) and basis.startswith("builtin:") else None
    return None


_MIN_FITTED_OUTPUT = 256


def _fit_output_to_window(prompt_tokens: int, max_tokens: int | None, window: int) -> int | None:
    """``max_tokens`` lowered so prompt plus output fits ``window``, when it can.

    The prompt estimate is padded by 10% because it counts characters, not the
    model's tokens. A prompt too large to leave a useful output is left alone,
    and the context check refuses it as before.
    """

    if not max_tokens or not window:
        return max_tokens
    padded_prompt = int(prompt_tokens * 1.1) + 64
    if padded_prompt + max_tokens <= window:
        return max_tokens
    room = window - padded_prompt
    if room < _MIN_FITTED_OUTPUT:
        return max_tokens
    return room


def _reuse_loaded_context(provider: dict, model: dict, needed: int) -> int:
    """Keep the context size the model is already loaded with, when it is larger.

    A local runtime reloads the model whenever the requested context size
    changes. Requests of different sizes -- a small helper call, then a long
    answer -- therefore reloaded the model back and forth within one turn, 2-3 s
    each time. Asking for the size that is already loaded never allocates new
    memory (it is held either way) and avoids the reload. Growing is still
    allowed: a request that needs more than is loaded gets what it needs.

    Only an engine whose requests carry their own context size reports it here,
    and only when the setting allows it. Anything unknown falls back to the size
    the request needs.
    """

    if not engine_traits(provider).load_per_request:
        return needed
    if str(getattr(get_settings(), "ollama_context_reuse", "on")).lower() == "off":
        return needed
    base_url = provider.get("base_url")
    if not base_url:
        return needed
    loaded = ollama_loaded_model(str(base_url), str(model.get("model_name") or ""))
    if loaded is None:
        return needed
    window = model.get("context_window")
    loaded_context = int(loaded["context_length"])
    if loaded_context <= needed:
        return needed
    if isinstance(window, int) and window > 0 and loaded_context > window:
        return needed
    return loaded_context


def needed_context(
    provider: dict,
    model: dict,
    prompt_tokens: int,
    output_tokens: int,
    messages: list | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> int:
    """The context a request needs on an engine.

    Rounded up to a coarse step for engines that reload when the size changes. Neo's own
    engine sizes instances itself (``residency``) and is told the real need: a doubled
    context is memory held for nothing. The margin covers the estimate, which counts
    characters; pictures and tools come on top.

    Tools count on Ollama too: a long run left them out by thousands of tokens, and a long
    reply was cut off. On the processor the agent has already fitted its step, tools
    included, to what memory holds, so they never ask for more than that.
    """

    window = int(model.get("context_window") or DEFAULT_CONTEXT_WINDOW)
    if engine_traits(provider).managed:
        text = int(prompt_tokens * 1.1) + 64 + output_tokens
        beside = picture_tokens(messages or []) + tool_tokens(messages or [], tools)
        return min(window, text + beside)
    needed = fit_context(prompt_tokens + output_tokens, window)
    beside = tool_tokens(messages or [], tools) if engine_traits(provider).load_per_request else 0
    whole = fit_context(prompt_tokens + output_tokens + beside, window)
    if whole > needed and not _memory_holds(provider, model, whole):
        return needed
    return whole


def _memory_holds(provider: dict, model: dict, context: int) -> bool:
    """Whether a model Ollama runs on the processor has memory for this context. Elsewhere
    Ollama decides what fits, as it does for every request."""

    from app.services import performance

    base_url, name = str(provider.get("base_url") or ""), str(model.get("model_name") or "")
    try:
        if performance.placement(base_url, name) != "cpu":
            return True
        loaded = ollama_loaded_model(base_url, name)
        safe = memory_budget.safe_context(base_url, name, loaded=loaded)
    except Exception:  # noqa: BLE001 - unknown is treated as no room for more
        _LOG.debug("context_budget_unavailable", exc_info=True)
        return False
    return safe is not None and context <= safe


def _request_context(provider: dict, model: dict, needed: int) -> tuple[int, str]:
    """The context size to request, and why.

    A local model running on the CPU is sized against this machine's memory
    (``memory_budget``): it reuses what is loaded, loads once with room to grow
    when memory allows, and shrinks only under sustained pressure. Every other
    engine keeps the loaded size when it is larger, as before.
    """

    base_url = str(provider.get("base_url") or "")
    name = str(model.get("model_name") or "")
    if (
        engine_traits(provider).load_per_request
        and base_url
        and name
        and str(getattr(get_settings(), "ollama_context_reuse", "on")).lower() != "off"
    ):
        try:
            from app.services import performance

            if performance.placement(base_url, name) == "cpu":
                return memory_budget.choose_context(
                    base_url,
                    name,
                    needed=needed,
                    window=int(model.get("context_window") or DEFAULT_CONTEXT_WINDOW),
                    loaded=ollama_loaded_model(base_url, name),
                    placement="cpu",
                )
        except Exception:  # noqa: BLE001 - sizing falls back to the plain rule
            _LOG.debug("context_budget_unavailable", exc_info=True)
    return _reuse_loaded_context(provider, model, needed), "reuse_or_needed"


def _num_batch_for(provider: dict, model: dict) -> int | None:
    if not engine_traits(provider).load_per_request:
        return None
    try:
        from app.services.performance import pinned_num_batch

        return pinned_num_batch(provider.get("base_url"), model.get("model_name"))
    except Exception:  # noqa: BLE001
        return None


def _observe(provider: dict, model: dict, usage: dict | None) -> None:
    """Feed a completed request's own timings to the performance tier."""

    if not engine_traits(provider).local or not usage:
        return
    from app.services.performance import record_sample

    record_sample(str(provider.get("base_url") or ""), str(model.get("model_name") or ""), usage)


def _allocation_failure(exc: BaseException) -> bool:
    """Whether the engine refused to load because memory ran out."""

    text = str(exc).lower()
    return "memory" in text and any(
        phrase in text
        for phrase in ("requires more system memory", "out of memory", "unable to allocate",
                       "failed to allocate", "insufficient memory", "cannot allocate")
    )


def _timing_metadata(usage: dict | None, latency_ms: int | None) -> dict[str, int]:
    """Where a request's wall time went, from the provider's own timings.

    ``other_ms`` is the time the provider did not account for: waiting in its
    queue behind another request, plus transport. It is how background work
    holding up a foreground request shows up in the request log.
    """

    if not usage or latency_ms is None:
        return {}
    accounted = sum(int(usage.get(key) or 0) for key in ("load_ms", "prefill_ms", "decode_ms"))
    return {"other_ms": max(0, int(latency_ms) - accounted)} if accounted else {}


@contextmanager
def _local_place(route: dict) -> Iterator[str | None]:
    """A place among the requests to an engine on this computer; yields why not, or None."""

    if not runs_on_this_machine(route["provider_record"], route["model_record"]):
        yield None
        return
    engine = scheduler.engine_key(engine_key(route["provider_record"]))
    with local_guard.request(engine, route["route_name"]) as refused:
        yield refused


class ProviderRuntimeService:
    def __init__(self, *, initialize: bool = True, disable_thinking: bool = False) -> None:
        if initialize:
            store.initialize_provider_runtime_tables()
        #: Ask the routed model not to reason before answering. Set for a
        #: low-effort turn; ignored by any model that cannot be told.
        self.disable_thinking = disable_thinking

    def status(self) -> dict:
        return {
            "routes": [
                self._route_status(name)
                for name in (
                    "chat",
                    "coding_agent",
                    "research",
                    "agent",
                    "summarization",
                    "embedding",
                )
            ],
            "usage": summary(),
            "rate_limits": store.list_rates(),
        }

    def _route_status(self, name: str) -> dict:
        try:
            route = select("chat", name)
            return {
                key: route[key]
                for key in ("route_name", "provider", "model", "fallback_chain", "reason")
            }
        except Exception as exc:
            category, message, _ = safe_error(exc)
            return {
                "route_name": name,
                "status": "misconfigured",
                "error_category": category,
                "error_message": message,
            }

    def health_check(self, **kwargs) -> dict:
        return check(**kwargs)

    def health(self) -> list[dict]:
        return store.list_health()

    def request(self, request_id: str) -> dict | None:
        """The request as its caller sees it: with the answer so far, which its row does
        not hold."""
        request = store.get_request(request_id)
        for key in _STREAMED:
            said = store.live.get((request_id, key))
            if request is not None and said:
                request["metadata"] = {**(request.get("metadata") or {}), key: said}
        return request

    def release(self, request_id: str) -> None:
        """Its reader has the whole answer; nothing keeps it any longer."""
        for key in _STREAMED:
            store.live.forget((request_id, key))

    def requests(self, limit: int = 100) -> list[dict]:
        return store.list_requests(limit)

    def rate_limits(self) -> list[dict]:
        return store.list_rates()

    def usage(self) -> dict:
        return summary()

    def complete(
        self,
        *,
        request_type: str,
        route_name: str | None,
        messages: list[LLMMessage],
        max_tokens: int | None,
        metadata: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        timeout: int | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
        turn_stopped: Callable[[], bool] | None = None,
    ) -> RuntimeResult:
        return self._run(
            request_type,
            route_name,
            messages,
            max_tokens,
            metadata or {},
            stream=False,
            tools=tools,
            timeout=timeout,
            json_schema=json_schema,
            should_stop=should_stop,
            turn_stopped=turn_stopped,
        )

    def _run(
        self,
        request_type,
        route_name,
        messages,
        max_tokens,
        metadata,
        stream: bool,
        existing_id: str | None = None,
        cancelled=None,
        tools: list[dict[str, Any]] | None = None,
        timeout: int | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
        turn_stopped: Callable[[], bool] | None = None,
    ) -> RuntimeResult:
        route = select(request_type, route_name)
        provider_record = route["provider_record"]
        # Every call made through the runtime is one somebody is waiting for:
        # while it runs, background work on the same local engine yields to it.
        with _local_place(route) as refused, scheduler.foreground(
            engine_key(provider_record) if refused is None else None, messages
        ):
            return self._run_route(
                route,
                request_type,
                messages,
                max_tokens,
                metadata,
                stream,
                existing_id=existing_id,
                cancelled=cancelled,
                tools=tools,
                timeout=timeout,
                json_schema=json_schema,
                should_stop=should_stop,
                turn_stopped=turn_stopped,
                refused=refused,
            )

    @staticmethod
    def _hosted_limit(provider, model, route_name: str, estimates: dict) -> dict | None:
        """The rate limit that stops this request, or None. Hosted providers only."""

        if runs_on_this_machine(provider, model):
            return None
        tokens = estimates["total_tokens_estimate"]
        limit = decision(store.rate_records(route_name), route_name, tokens)
        if limit["allowed"]:
            return None
        # Nothing was sent, so its tokens do not count for this minute.
        store.record_rate(route_name, provider["provider_type"], model["model_name"], 0, True)
        return limit

    def _run_route(
        self,
        route,
        request_type,
        messages,
        max_tokens,
        metadata,
        stream: bool,
        *,
        existing_id: str | None = None,
        cancelled=None,
        tools: list[dict[str, Any]] | None = None,
        timeout: int | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
        turn_stopped: Callable[[], bool] | None = None,
        refused: str | None = None,
    ) -> RuntimeResult:
        estimates = estimate_tokens(messages, max_tokens)
        # An output limit is a ceiling. When the prompt fits but prompt plus limit
        # would not, lower the limit to what the model's window can hold instead
        # of refusing the request -- that is what lets the same budgets work on a
        # model with a small context window.
        fitted = _fit_output_to_window(
            estimates["prompt_tokens_estimate"],
            max_tokens,
            route["model_record"].get("context_window") or DEFAULT_CONTEXT_WINDOW,
        )
        if fitted != max_tokens:
            max_tokens = fitted
            estimates = estimate_tokens(messages, max_tokens)
        budget = context_check(estimates, route["model_record"].get("context_window"), max_tokens)
        safe_metadata, redaction = safe_value(
            {
                **metadata,
                "budget": budget,
                "message_count": len(messages),
                "prompt": _prompt_basis(messages),
                "structured": json_schema is not None,
            }
        )
        request = (
            store.get_request(existing_id)
            if existing_id
            else store.create_request(
                {
                    "route_name": route["route_name"],
                    "provider_name": route["provider"],
                    "model_name": route["model"],
                    "request_type": request_type,
                    "streaming": stream,
                    **estimates,
                    "fallback_chain": route["fallback_chain"],
                    "metadata": safe_metadata,
                    "redaction_summary": redaction,
                }
            )
        )
        if budget["exceeds"]:
            return self._finish(
                request["id"],
                "blocked",
                route,
                "context_too_large",
                (
                    f"This is more than {route['model']} can read at once. {budget['suggestion']}"
                ),
                0,
                [],
                redaction,
            )
        if refused is not None:
            _LOG.warning("local_request_refused request=%s reason=%s", request["id"], refused)
            return self._finish(
                request["id"],
                "blocked",
                route,
                "rate_limited",
                f"Neo stopped this request: {refused}. Try again in a minute.",
                0,
                [],
                redaction,
            )
        limit = self._hosted_limit(
            route["provider_record"], route["model_record"], route["route_name"], estimates
        )
        if limit is not None:
            return self._finish(
                request["id"],
                "blocked",
                route,
                "daily_limit" if limit["window"] == "day" else "rate_limited",
                (
                    "Neo sent as many requests to this AI today as it may. Try again tomorrow."
                    if limit["window"] == "day" else
                    "Neo sent this AI as much as it may in one minute. Try again in "
                    f"{limit['reset_estimate_seconds']} seconds."
                ),
                0,
                [],
                redaction,
            )
        stops = [
            stop
            for stop in (
                should_stop, turn_stopped, cancelled.is_set if cancelled is not None else None
            )
            if stop is not None
        ]

        def stopped() -> bool:
            return any(stop() for stop in stops)

        def finish_cancelled(partial: str | None = None) -> RuntimeResult:
            # The caller stopped it on purpose; nothing failed and nothing is retried.
            _LOG.info("provider_request_cancelled request=%s", request["id"])
            if partial and served.get("elsewhere"):
                count_hosted(served)  # it was asked, and it wrote this much
            return self._finish(
                request["id"], "cancelled", served, None, None, attempts, fallback_chain,
                redaction, partial=partial,
            )

        def count_hosted(by: dict[str, Any]) -> None:
            store.record_rate(
                route["route_name"], by["provider"], by["model"],
                estimates["total_tokens_estimate"], False,
            )

        attempts, fallback_chain, started = 0, [], time.perf_counter()
        served = route  # the one that is asked now, which a fallback changes
        fallback_withheld = False
        targets = [(route["provider_record"], route["model_record"], False)]
        raw = route["route_record"]
        if raw.get("fallback_provider_id") and raw.get("fallback_model_id"):
            from app.services.llm_registry.service import LLMRegistryService

            registry = LLMRegistryService(initialize=False)
            provider, model = (
                registry.get_provider(raw["fallback_provider_id"]),
                registry.get_model(raw["fallback_model_id"]),
            )
            if provider and model and fallback_allowed(
                raw, (route["provider_record"], route["model_record"]), (provider, model)
            ):
                targets.append((provider, model, True))
            elif provider and model:
                fallback_withheld = True
        for provider, model, fallback in targets:
            if stopped():
                # Cancelled: never start a model on a request no one wants.
                return finish_cancelled()
            if fallback and self._hosted_limit(
                provider, model, route["route_name"], estimates
            ) is not None:
                # A hosted fallback keeps its own limits behind a model on this computer.
                fallback_chain.append(f"{provider['id']}:rate_limited")
                break
            # Stopping reaches into the call itself on an engine that runs here. A hosted
            # provider is sent exactly what it was sent before: only what its caller asked.
            call_stop = stopped if stops and engine_traits(provider).local else should_stop
            served = {
                **route, "provider": provider["provider_type"], "model": model["model_name"]
            }
            if fallback and needs_permission(targets[0][:2], (provider, model)):
                # Said under the answer: it did not come from where this feature usually asks.
                served["cloud"] = (
                    f"{model.get('display_name') or model['model_name']} ({provider['name']})"
                )
            # Memory sent to a model elsewhere is checked once more: no sensitive memory and
            # nothing holding a password, code or standing permission leaves this computer.
            sent = messages
            if not runs_on_this_machine(provider, model):
                sent, served["elsewhere"] = for_remote(messages), True
            # What has already reached the person in this attempt; read in the handler below.
            partial = ""
            num_ctx = needed_ctx = 0
            try:
                # The fallback model has its own window, so size the request against the
                # model actually about to serve it rather than reusing the primary's.
                needed_ctx = needed_context(
                    provider, model, budget["prompt_tokens"], budget["output_tokens"],
                    messages, tools,
                )
                num_ctx, context_reason = _request_context(provider, model, needed_ctx)
                safe_metadata = {
                    **safe_metadata,
                    "num_ctx": num_ctx,
                    "num_ctx_reason": context_reason,
                    "num_batch": _num_batch_for(provider, model),
                }
                store.update_request(request["id"], metadata=safe_metadata)
                # The provider's limit, or the caller's when it asked for longer -- or, on a
                # machine measured to run this model slowly, as long as this request needs.
                # Retries below reuse it: a call that ran out of time is never retried with less.
                call_timeout = pace.call_timeout(
                    max(int(provider.get("timeout_seconds") or 0), int(timeout or 0))
                    or DEFAULT_CALL_TIMEOUT,
                    pace.measured(model.get("model_name"), route["route_name"]),
                    prompt_tokens=estimates["prompt_tokens_estimate"],
                    max_output_tokens=max_tokens,
                )
                client = build_client(
                    provider,
                    model,
                    timeout=call_timeout,
                    num_predict=max_tokens,
                    num_ctx=num_ctx,
                    disable_thinking=self.disable_thinking,
                )
                tool_calls: list[dict[str, Any]] = []
                if stream:
                    thinking = ""
                    finished = False
                    stream_usage: dict[str, int | None] = {}
                    finish_reason: str | None = None
                    # Who answers is written down before the first word. An answer that Neo ends
                    # early and keeps would else be said to come from the model that failed.
                    store.update_request(
                        request["id"], status="streaming", provider_name=served["provider"],
                        model_name=served["model"], fallback_chain=fallback_chain,
                        metadata={
                            **safe_metadata,
                            **{key: served[key] for key in ("cloud", "elsewhere") if key in served},
                        },
                    )
                    for event in client.chat_stream(
                        sent, **_stream_options(client, max_tokens, metadata, cancelled)
                    ):
                        if cancelled and cancelled.is_set():
                            return finish_cancelled(partial)
                        if event.get("type") == "chunk":
                            partial += event.get("content", "")
                            self._partial(request["id"], partial)
                        elif event.get("type") == "thinking":
                            thinking += event.get("content", "")
                            self._thinking(request["id"], thinking)
                        elif event.get("type") == "done":
                            finished = True
                            finish_reason = event.get("finish_reason")
                            stream_usage = {
                                key: event.get(key)
                                for key in _USAGE_KEYS
                                if event.get(key) is not None
                            }
                    if not finished:
                        # A provider ends every reply with a final frame; a stream that
                        # simply stops was cut off, and must not be stored as complete.
                        raise IncompleteResponse("the model's stream ended before its final frame")
                    result_content, usage = (
                        partial,
                        stream_usage or {"total_tokens": estimates["total_tokens_estimate"]},
                    )
                else:
                    result = _chat(
                        client, sent, max_tokens, tools, metadata, json_schema, call_stop
                    )
                    result_content = result.content
                    tool_calls = result.tool_calls
                    thinking = result.thinking or ""
                    usage = _result_usage(result)
                    finish_reason = result.finish_reason
                _observe(provider, model, usage)
                if served.get("elsewhere"):
                    count_hosted(served)
                return self._finish(
                    request["id"],
                    "completed",
                    served,
                    None,
                    None,
                    attempts,
                    fallback_chain,
                    redaction,
                    content=result_content,
                    tool_calls=tool_calls,
                    usage=usage,
                    latency=int((time.perf_counter() - started) * 1000),
                    thinking=thinking,
                    finish_reason=finish_reason,
                )
            except Exception as exc:
                if isinstance(exc, GenerationCancelled):
                    return finish_cancelled(partial)
                category, detail, error_redaction = safe_error(exc)
                redaction = error_redaction
                _LOG.warning(
                    "provider_request_failed request=%s route=%s provider=%s model=%s category=%s",
                    request["id"],
                    route["route_name"],
                    provider["provider_type"],
                    model["model_name"],
                    category,
                    exc_info=exc,
                )
                fallback_chain.append(f"{provider['id']}:{category}")
                if stream and partial:
                    # Part of the reply has already reached the person. A retry or a
                    # fallback model would answer again from the start, and text they have
                    # read cannot be taken back, so the request fails with what arrived
                    # kept and they can ask again.
                    category = "incomplete_response"
                    if served.get("elsewhere"):
                        count_hosted(served)
                    return self._finish(
                        request["id"],
                        "failed",
                        served,
                        category,
                        user_message(category, served.get("provider")),
                        attempts,
                        fallback_chain,
                        redaction,
                        latency=int((time.perf_counter() - started) * 1000),
                        partial=partial,
                        detail=detail,
                    )
                failure = exc
                explained = str(exc) if isinstance(exc, OutOfMemoryError) else ""
                # The engine could not allocate the context it was asked for. When
                # that was more than the request needs (room to grow), retry once at
                # what it needs; either way nothing grows for a while.
                memory_retry = False
                if engine_traits(provider).load_per_request and _allocation_failure(exc):
                    memory_budget.note_allocation_failure(
                        str(provider.get("base_url") or ""), str(model.get("model_name") or "")
                    )
                    if num_ctx > needed_ctx > 0:
                        num_ctx, memory_retry = needed_ctx, True
                while (memory_retry or retryable(failure)) and attempts < MAX_RETRIES:
                    if stopped():
                        return finish_cancelled()
                    if not memory_retry:
                        time.sleep(backoff_ms(attempts) / 1000)
                    memory_retry = False
                    attempts += 1
                    try:
                        client = build_client(
                            provider,
                            model,
                            timeout=call_timeout,
                            num_predict=max_tokens,
                            num_ctx=num_ctx,
                            disable_thinking=self.disable_thinking,
                        )
                        result = _chat(
                            client, sent, max_tokens, tools, metadata, json_schema, call_stop
                        )
                        _observe(provider, model, _result_usage(result))
                        if served.get("elsewhere"):
                            count_hosted(served)
                        return self._finish(
                            request["id"],
                            "completed",
                            served,
                            None,
                            None,
                            attempts,
                            fallback_chain,
                            redaction,
                            content=result.content,
                            tool_calls=result.tool_calls,
                            usage=_result_usage(result),
                            latency=int((time.perf_counter() - started) * 1000),
                            thinking=result.thinking,
                            finish_reason=result.finish_reason,
                            # A streaming caller reads the reply from here; without it the
                            # retried answer never reached the chat.
                            partial=safe_stream_text(result.content) if stream else None,
                        )
                    except GenerationCancelled:
                        return finish_cancelled()
                    except Exception as retry_exc:
                        category, detail, redaction = safe_error(retry_exc)
                        failure = retry_exc
                        if isinstance(retry_exc, OutOfMemoryError):
                            explained = str(retry_exc)
                        _LOG.warning(
                            "provider_retry_failed request=%s route=%s category=%s",
                            request["id"],
                            route["route_name"],
                            category,
                            exc_info=retry_exc,
                        )
                if category in {"auth_or_config", "model_missing"}:
                    break
        # ``message`` is what the caller is allowed to render, so it is derived from the
        # category rather than from the provider's own text. The provider's text stays in
        # ``detail``, which reaches the logs and the audit row's metadata and stops there.
        return self._finish(
            request["id"],
            "failed",
            route,
            category,
            (
                (explained if category == "out_of_memory" else "")
                or user_message(
                    category, route.get("provider"), route["provider_record"].get("base_url")
                )
                or ""
            )
            + (_FALLBACK_WITHHELD if fallback_withheld else ""),
            attempts,
            fallback_chain,
            redaction,
            latency=int((time.perf_counter() - started) * 1000),
            detail=detail,
        )

    def _partial(self, request_id: str, partial: str) -> None:
        store.live.note((request_id, "partial_response"), safe_stream_text(partial))
        notify(request_id)

    def _thinking(self, request_id: str, thinking: str) -> None:
        store.live.note((request_id, "thinking"), safe_stream_text(thinking))
        notify(request_id)

    def _finish(
        self,
        request_id,
        status,
        route,
        category,
        message,
        retries,
        fallback,
        redaction,
        content="",
        tool_calls=None,
        usage=None,
        latency=None,
        partial=None,
        thinking=None,
        finish_reason=None,
        detail=None,
    ) -> RuntimeResult:
        # The request that just ended may have loaded or resized a model, so the
        # next request must look again rather than trust what was cached before.
        forget_loaded_models()
        metadata = (store.get_request(request_id) or {}).get("metadata") or {}
        if partial is not None:
            store.live.note((request_id, "partial_response"), partial)
        if detail:
            # The provider's own words, kept for whoever debugs the failure. ``message``
            # is the only field a caller may show, so this never travels with it.
            metadata["error_detail"] = detail
        if thinking:
            store.live.note((request_id, "thinking"), safe_stream_text(thinking))
        if finish_reason:
            metadata["finish_reason"] = finish_reason
        if route.get("cloud"):
            metadata["cloud"] = route["cloud"]
        if route.get("elsewhere"):
            metadata["elsewhere"] = True
        metadata.update(_timing_metadata(usage, latency))
        store.update_request(
            request_id,
            status=status,
            provider_name=route.get("provider"),
            model_name=route.get("model"),
            retry_count=retries,
            fallback_chain=fallback,
            latency_ms=latency,
            error_category=category,
            error_message=message,
            redaction_summary=redaction,
            provider_usage=usage or {},
            metadata=metadata,
            completed_at=store.now(),
        )
        notify(request_id)
        return RuntimeResult(
            request_id=request_id,
            tool_calls=list(tool_calls or []),
            status=status,
            route={
                key: value
                for key, value in route.items()
                if key not in {"provider_record", "model_record", "route_record"}
            },
            content=content or message or "",
            usage=usage or {},
            latency_ms=latency,
            retry_count=retries,
            fallback_chain=fallback,
            redaction_summary=redaction,
            finish_reason=finish_reason,
            error_category=category,
            error_detail=detail or "",
        )

    def warm(
        self, route_name: str = "chat", *, prefix: str | None = None,
        reasoning: bool = False,
    ) -> dict[str, Any]:
        """Load the routed chat model before the first message needs it.

        Local Ollama only. An optional public prefix prepares the selected
        model's prompt cache, including when its weights are already loaded.
        Legacy load-only calls remain conservative about other loaded models.
        Foreground streams take priority. Context sizing and keep-alive match
        ordinary turns; no answer settings or conversation content are changed.
        """

        settings = get_settings()
        if not getattr(settings, "chat_model_warmup", True):
            return {"status": "disabled"}
        try:
            route = select("chat", route_name)
        except Exception:
            return {"status": "no_route"}
        provider, model = route["provider_record"], route["model_record"]
        base_url = str(provider.get("base_url") or "").rstrip("/")
        name = str(model.get("model_name") or "")
        traits = engine_traits(provider)
        if not traits.primes or not base_url or not name:
            return {"status": "not_local"}
        loaded = (
            loaded_model_names(provider) if traits.managed else ollama_loaded_model_names(base_url)
        )
        if loaded is None:
            return {"status": "unreachable"}
        if name in loaded and not prefix:
            return {"status": "already_loaded"}
        ignored = {name}
        try:
            ignored.add(str(select("chat", "embedding")["model"]))
        except Exception:
            pass
        others = [item for item in loaded if item not in ignored]
        if others and not prefix:
            return {"status": "skipped", "reason": "another model is loaded", "loaded": others}
        # Preparation is only speculative. Never put it behind an active answer
        # in the provider's queue, or run it alongside that answer on the CPU.
        from app.services.provider_runtime.streaming import all_live

        if all_live():
            return {"status": "busy"}
        # An ordinary turn: a prompt of roughly a thousand tokens plus the answer limit.
        num_ctx = fit_context(
            1200 + settings.chat_num_predict
            + (settings.chat_thinking_headroom_tokens if reasoning else 0),
            model.get("context_window") or DEFAULT_CONTEXT_WINDOW,
        )
        started = time.perf_counter()
        try:
            if prefix:
                num_ctx = _reuse_loaded_context(provider, model, num_ctx)
                client = build_client(
                    provider, model, num_predict=1, num_ctx=num_ctx, disable_thinking=True,
                )
                # One discarded token forces evaluation of the public system
                # prefix. Empty requests only load weights and leave the first
                # actual message paying the entire prompt-evaluation cost.
                client.chat_with_metadata(
                    [LLMMessage(role="system", content=prefix)],
                    temperature=0.0, num_predict=1,
                )
            elif traits.managed:
                # Starting the instance is loading the weights; there is no prompt yet.
                build_client(provider, model, num_predict=1, num_ctx=num_ctx).load()
            else:
                requests.post(
                    f"{base_url}/api/chat",
                    json={
                        "model": name,
                        "messages": [],
                        "keep_alive": settings.ollama_keep_alive,
                        "options": {"num_ctx": num_ctx},
                    },
                    timeout=provider.get("timeout_seconds") or 120,
                ).raise_for_status()
        except Exception as exc:
            return {"status": "failed", "error": type(exc).__name__}
        finally:
            forget_loaded_models()
        return {
            "status": "warmed",
            "model": name,
            "num_ctx": num_ctx,
            "prefix_prepared": bool(prefix),
            "ms": int((time.perf_counter() - started) * 1000),
        }

    def start_stream(self, **kwargs) -> dict:
        route = select(kwargs["request_type"], kwargs.get("route_name"))
        estimates = estimate_tokens(kwargs["messages"], kwargs.get("max_tokens"))
        request = store.create_request(
            {
                "route_name": route["route_name"],
                "provider_name": route["provider"],
                "model_name": route["model"],
                "request_type": kwargs["request_type"],
                "streaming": True,
                **estimates,
                "fallback_chain": route["fallback_chain"],
                "metadata": kwargs.get("metadata") or {},
            }
        )
        start(
            request["id"],
            lambda cancelled: (
                self._run(**kwargs, stream=True, existing_id=request["id"], cancelled=cancelled),
                clear(request["id"]),
            ),
        )
        return request

    def cancel_stream(self, request_id: str) -> dict | None:
        cancel(request_id)
        result = store.update_request(request_id, status="cancelled", completed_at=store.now())
        notify(request_id)
        return result
