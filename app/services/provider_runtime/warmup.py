"""Prepare the prompts the next message will send, while nobody is waiting.

On a CPU a local model reads a prompt at a few dozen tokens a second, so most of
a reply's wait is reading the system prompt and the conversation. That reading
can be done ahead of time: Ollama keeps what it has read and reuses it for any
later prompt that starts the same way. This worker reads, during idle time, the
exact start of the prompts the next message will send:

1. the open chat's system prompt and history window (``chat``), then
2. the router's prompt (``router``), and
3. the search planner's prompt when search is on (``planner``).

Rules it keeps:

* Event driven only -- page load, opening a chat, the tab becoming visible, the
  composer being focused, a reply finishing. Never a timer, never a keep-alive
  ping, so a model nobody uses still unloads on Ollama's own schedule.
* One worker per process, and one plan per profile: a newer plan replaces a
  queued older one, so several tabs and repeated events collapse into one.
* A prompt already read since the model last loaded is not read again.
* It never starts while a foreground call runs on the engine, and a foreground
  call cancels it unless it is reading exactly the start of that call's own
  prompt (``scheduler``).
* It never reloads or enlarges a loaded model, and never loads one when that
  would push another out of memory. It uses the same context size and batch as
  real requests, so what it prepares is what they need.
  Both are decided once the work is admitted, never before a wait: the
  foreground call it waited for may have loaded the model differently.
* A model whose placement (CPU, GPU or both) is not known yet is first loaded
  without a prompt, because the placement decides the batch every request
  sends; reading a prompt before knowing it would be thrown away by the reload.
* Skipped under memory pressure.
* Private text (history, rules) is only sent to an engine on this machine; any
  other engine gets the public prompts only.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.services.llm import (
    LLMMessage,
    forget_loaded_models,
    ollama_loaded_model,
    ollama_loaded_model_names,
)
from app.services.provider_runtime import memory_budget, scheduler
from app.services.provider_runtime.budget import estimate_tokens

_LOG = logging.getLogger("neo.provider_runtime.warmup")


@dataclass(frozen=True)
class WarmItem:
    purpose: str
    messages: tuple[LLMMessage, ...]
    #: Output allowance the real request reserves, so the context matches it.
    output_tokens: int = 0
    #: Whether the messages carry anything about the user.
    private: bool = False
    #: Whether they are only Neo's own instructions: no conversation, and no rule or
    #: preference the user wrote. Neo's engine may keep these for its next launch.
    general: bool = False
    #: Whether the real request lets the model reason (it changes the template).
    reasoning: bool = False
    priority: int = scheduler.PRIORITY_PREPARE_TURN


@dataclass
class _Plan:
    key: str
    route_name: str
    items: tuple[WarmItem, ...]
    context: contextvars.Context
    generation: int
    submitted: float = field(default_factory=time.monotonic)


_condition = threading.Condition()
_plans: dict[str, _Plan] = {}
_latest: dict[str, int] = {}
_generation = 0
_thread: threading.Thread | None = None
_closed = False
#: Whether the worker holds a plan, including while it waits to be admitted.
_busy = False
#: (engine, model) -> {item digest: load marker it was read under}
_primed: dict[tuple[str, str], dict[str, Any]] = {}
#: (engine, model) pairs this process has loaded once to learn their placement.
_placement_probed: set[tuple[str, str]] = set()
#: (profile key, outcome), newest last.
_history: deque[tuple[str, dict[str, Any]]] = deque(maxlen=50)


def submit(items: list[WarmItem] | tuple[WarmItem, ...], *, route_name: str = "chat") -> str:
    """Queue a preparation plan for this profile; returns ``queued`` or ``disabled``."""

    global _generation, _thread
    settings = get_settings()
    if not getattr(settings, "chat_model_warmup", True) or not items:
        return "disabled"
    key = f"{settings.database_url}|{route_name}"
    with _condition:
        if _closed:
            return "disabled"
        _generation += 1
        _latest[key] = _generation
        _plans[key] = _Plan(
            key=key,
            route_name=route_name,
            items=tuple(items),
            context=contextvars.copy_context(),
            generation=_generation,
        )
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_work, name="neo-warmup", daemon=True)
            _thread.start()
        _condition.notify_all()
    return "queued"


def _superseded(plan: _Plan) -> bool:
    with _condition:
        return _closed or _latest.get(plan.key) != plan.generation


def _work() -> None:
    global _busy
    while True:
        with _condition:
            while not _plans and not _closed:
                _condition.wait()
            if _closed:
                return
            plan = min(_plans.values(), key=lambda item: item.submitted)
            _plans.pop(plan.key, None)
            _busy = True
        try:
            plan.context.run(_run_plan, plan)
        except Exception:  # noqa: BLE001 - preparation is best effort
            _LOG.debug("warmup_plan_failed", exc_info=True)
        finally:
            with _condition:
                _busy = False


def _digest(item: WarmItem, model: str, num_ctx: int, num_batch: int | None) -> str:
    material = json.dumps(
        {
            "model": model,
            "num_ctx": num_ctx,
            "num_batch": num_batch,
            "reasoning": item.reasoning,
            "messages": [(m.role, m.content) for m in item.messages],
        },
        sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _note(outcome: dict[str, Any]) -> None:
    outcome["at"] = time.time()
    # Plans run in their profile's context, so this names the profile the plan was for.
    _history.append((get_settings().database_url, outcome))
    _LOG.info("chat_model_warmup %s", {k: v for k, v in outcome.items() if k != "at"})


def _run_plan(plan: _Plan) -> None:
    from app.services import performance
    from app.services.llm_registry.engines import engine_traits
    from app.services.llm_registry.providers import build_client
    from app.services.provider_runtime.router import select
    from app.services.provider_runtime.service import _request_context, needed_context

    try:
        route = select("chat", plan.route_name)
    except Exception:  # noqa: BLE001
        _note({"status": "no_route"})
        return
    provider, model = route["provider_record"], route["model_record"]
    base_url = str(provider.get("base_url") or "").rstrip("/")
    name = str(model.get("model_name") or "")
    if not engine_traits(provider).primes or not base_url or not name:
        _note({"status": "not_local"})
        return
    managed = engine_traits(provider).managed
    local = managed or memory_budget.is_local_engine(base_url)
    for item in plan.items:
        if _superseded(plan):
            _note({"status": "superseded", "purpose": item.purpose})
            return
        if item.private and not local:
            _note({"status": "skipped_private", "purpose": item.purpose})
            continue
        if local and memory_budget.system_memory().critical:
            _note({"status": "memory_pressure", "purpose": item.purpose})
            return
        estimate = estimate_tokens(list(item.messages), item.output_tokens or 1)
        needed = needed_context(
            provider, model, estimate["prompt_tokens_estimate"], item.output_tokens or 0,
            list(item.messages),
        )
        if not _learn_placement(plan, item, provider, model, needed):
            return
        started = time.perf_counter()
        usage: dict[str, Any] | None = None
        try:
            with scheduler.background(
                base_url,
                kind=f"warmup:{item.purpose}",
                defer=True,
                preemptible=engine_traits(provider).preemptible,
                prefix=list(item.messages),
                priority=item.priority,
                should_abort=lambda: _superseded(plan),
            ) as token:
                # Decided only now: the foreground call this waited for may have
                # loaded the model at another size, and preparing at the size it
                # had before would reload it and throw that call's work away.
                forget_loaded_models(base_url)
                num_ctx, _reason = _request_context(provider, model, needed)
                num_batch = performance.pinned_num_batch(base_url, name)
                digest = _digest(item, name, num_ctx, num_batch)
                loaded = _loaded(provider, model, base_url, name)
                marker = (
                    performance.load_marker(base_url, name),
                    (loaded or {}).get("context_length"),
                )
                unwanted = None if managed else _would_disturb(base_url, name, loaded, num_ctx)
                if loaded is not None and _primed.get((base_url, name), {}).get(digest) == marker:
                    _note({"status": "already_prepared", "purpose": item.purpose})
                elif unwanted:
                    _note({"status": "skipped", "reason": unwanted, "purpose": item.purpose})
                    return
                else:
                    client = build_client(
                        provider,
                        model,
                        num_predict=1,
                        num_ctx=num_ctx,
                        disable_thinking=not item.reasoning,
                    )
                    prime = getattr(client, "prime", None)
                    if not callable(prime):
                        _note({"status": "unsupported", "purpose": item.purpose})
                        return
                    # Neo's own engine can keep a new chat's start for its next launch.
                    kept = {"keep": True} if managed and item.general else {}
                    usage = prime(list(item.messages), cancel=token, **kept)
        except scheduler.Preempted:
            _note({"status": "preempted", "purpose": item.purpose})
            return
        except Exception as exc:  # noqa: BLE001
            _note({"status": "failed", "purpose": item.purpose, "error": type(exc).__name__})
            return
        finally:
            forget_loaded_models(base_url)
        if usage is None:
            continue
        performance.record_sample(base_url, name, usage)
        loaded = _loaded(provider, model, base_url, name)
        marker = (performance.load_marker(base_url, name), (loaded or {}).get("context_length"))
        _primed.setdefault((base_url, name), {})[digest] = marker
        _note(
            {
                "status": "warmed",
                "purpose": item.purpose,
                "model": name,
                "num_ctx": num_ctx,
                "num_batch": num_batch,
                "prompt_tokens": usage.get("prompt_tokens"),
                "prefill_ms": usage.get("prefill_ms"),
                "load_ms": usage.get("load_ms"),
                "ms": int((time.perf_counter() - started) * 1000),
            }
        )
    if managed:
        _warm_embeddings()


def _warm_embeddings() -> None:
    """Load the embedding model on Neo's engine, in free memory and while nobody waits.

    Every message searches memory first, and gives up on searching by meaning after a few
    seconds: on a slow computer that is less than starting this model takes.
    """

    from app.services.embeddings import route_embedder
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY, engine_traits
    from app.services.native_runtime import residency

    settings = get_settings()
    if not settings.memory_enabled or not settings.memory_semantic_recall_enabled:
        return
    try:
        embedder = route_embedder(recorded=False)
        if (
            embedder is None
            or not engine_traits(embedder.provider_name).managed
            or embedder.model_name in residency.loaded_names()
        ):
            return
        with scheduler.background(
            NATIVE_ENGINE_KEY, kind="warmup:embeddings", defer=True, wait_seconds=60
        ):
            embedder.embed("ready")
        _note({"status": "warmed", "purpose": "embeddings", "model": embedder.model_name})
    except Exception as exc:  # noqa: BLE001 - the first search loads it instead
        _note({"status": "failed", "purpose": "embeddings", "error": type(exc).__name__})


def _would_disturb(base_url: str, name: str, loaded: dict | None, num_ctx: int) -> str | None:
    """Why preparing this prompt would cost somebody a reload, or None.

    The message itself loads or enlarges the model if it needs to; doing it ahead of time
    throws away what is loaded for a message that may never be sent. Neo's own engine
    decides this itself (``residency``).
    """

    if loaded is not None:
        return "would_reload" if int(loaded.get("context_length") or 0) < num_ctx else None
    others = [item for item in ollama_loaded_model_names(base_url) or [] if item != name]
    if not others:
        return None
    safe = memory_budget.safe_context(base_url, name)
    return "would_unload_another_model" if safe is not None and safe < num_ctx else None


def _loaded(provider: dict, model: dict, base_url: str, name: str) -> dict | None:
    """The model's loaded instance, from whichever engine serves it."""

    from app.services.llm_registry.engines import engine_traits, loaded_state

    if engine_traits(provider).managed:
        return loaded_state(provider, model)
    return ollama_loaded_model(base_url, name)


def _learn_placement(plan: _Plan, item: WarmItem, provider: dict, model: dict, needed: int) -> bool:
    """Load a model once, without a prompt, when where it runs is not known yet.

    Where Ollama places a model -- CPU, GPU or both -- decides the batch every
    request to it sends (``performance.pinned_num_batch``), and a different batch
    reloads the model. Until the model has loaded once on this machine that is
    unknown, so a prompt read now would be read with the default batch and thrown
    away when the next request, sent with the pinned one, reloads it. A load with
    no prompt costs only the load, which on a GPU machine the first prompt would
    have paid anyway. Tried once per model per process; returns False when the
    plan must stop (superseded or preempted).
    """

    from app.services import performance
    from app.services.llm_registry.engines import engine_traits
    from app.services.llm_registry.providers import build_client
    from app.services.provider_runtime.service import _request_context

    if engine_traits(provider).managed:
        return True  # Neo decides where its own engine runs; nothing to learn by loading
    base_url = str(provider.get("base_url") or "").rstrip("/")
    name = str(model.get("model_name") or "")
    key = (base_url, name)
    if key in _placement_probed:
        return True
    forget_loaded_models(base_url)
    if performance.placement(base_url, name) != "unknown":
        return True
    started = time.perf_counter()
    try:
        with scheduler.background(
            base_url,
            kind="warmup:load",
            defer=True,
            # A load cannot be stopped part way, and the foreground call that
            # would cancel it needs the model loaded too.
            preemptible=False,
            priority=item.priority,
            should_abort=lambda: _superseded(plan),
        ) as token:
            forget_loaded_models(base_url)
            if performance.placement(base_url, name) != "unknown":
                return True
            num_ctx, _reason = _request_context(provider, model, needed)
            client = build_client(
                provider, model, num_predict=1, num_ctx=num_ctx, disable_thinking=not item.reasoning
            )
            prime = getattr(client, "prime", None)
            if not callable(prime):
                return True
            # Marked once a load is actually attempted -- not when a newer plan
            # replaced this one first -- so an engine that never reports where a
            # model runs is not loaded again for every plan.
            _placement_probed.add(key)
            # Ollama loads a model and evaluates nothing for an empty message list.
            usage = prime([], cancel=token)
    except scheduler.Preempted:
        _note({"status": "preempted", "purpose": "load"})
        return False
    except Exception as exc:  # noqa: BLE001 - the prompts themselves may still be prepared
        _note({"status": "failed", "purpose": "load", "error": type(exc).__name__})
        return True
    finally:
        forget_loaded_models(base_url)
    performance.record_sample(base_url, name, usage)
    _note(
        {
            "status": "loaded",
            "purpose": "load",
            "model": name,
            "placement": performance.placement(base_url, name),
            "load_ms": usage.get("load_ms"),
            "ms": int((time.perf_counter() - started) * 1000),
        }
    )
    return True


def recent() -> list[dict[str, Any]]:
    """The last outcomes for every profile, newest last (tests)."""

    return [outcome for _key, outcome in _history]


def recent_for_profile() -> list[dict[str, Any]]:
    """The last outcomes of the current profile's plans, newest last (diagnostics)."""

    key = get_settings().database_url
    return [dict(outcome) for owner, outcome in _history if owner == key]


def idle(timeout: float = 30.0) -> bool:
    """Tests: wait until no plan is queued or running."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _condition:
            queued = bool(_plans) or _busy
        if not queued and not scheduler.running():
            return True
        time.sleep(0.05)
    return False


def shutdown() -> None:
    global _closed
    with _condition:
        _closed = True
        _plans.clear()
        _condition.notify_all()


def reset() -> None:
    global _closed, _thread, _busy
    with _condition:
        _busy = False
        _plans.clear()
        _latest.clear()
        _primed.clear()
        _placement_probed.clear()
        _history.clear()
        _closed = False
