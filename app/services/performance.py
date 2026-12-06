"""How much a machine can afford: one Auto / Light / Full choice, and what Auto measured.

Light changes how Neo *uses* the machine, never what Neo can do. On Light, prompts are
evaluated in small batches so a foreground request never queues long behind background
work, and the rendering stays simple. On every tier, model work a person is not waiting
for (memory extraction, prompt preparation) yields to work they are waiting for.
Routing, recall, extraction, tools, verification, answer length and the model
itself are the same on both tiers.

Auto decides per engine and model, from the provider's own timings, never from a
synthetic benchmark:

* Prompt-evaluation speed is only trusted from a request that had to load the
  model first. Ollama reports the full prompt length even when most of it came
  from its prompt cache, so any other request overstates the speed -- the better
  the caching, the more it overstates it.
* Generation speed is never cached, so every request with enough output counts.
* A decision is sticky: Light needs a few slow samples, Full needs many fast ones,
  and after the first measured decision the tier changes at most once a day.
* Before anything is measured, a model running on the CPU starts as Light and
  anything else as Full, so a capable machine never sees a change it did not ask for.

Measurements are machine-level (a file beside the profiles), keyed by the machine,
the Ollama build and the model, so new hardware, an upgrade or another model starts
afresh. The choice itself is a per-profile preference, and a chosen Light or Full is
authoritative.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import statistics
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Literal

from app.core.config import get_base_settings, get_settings
from app.services.llm_registry.engines import engine_traits

_LOG = logging.getLogger("neo.performance")

Mode = Literal["auto", "light", "full"]
Tier = Literal["light", "full"]

MODE_KEY = "performance_mode"
MODES: tuple[str, ...] = ("auto", "light", "full")

#: Light when prompts are read slower than this (tokens/s, measured cold) ...
LIGHT_COLD_PREFILL_TPS = 150.0
#: ... or text is written slower than this (tokens/s).
LIGHT_DECODE_TPS = 10.0
#: Back to Full only when both are comfortably above the Light line: the gap is
#: the hysteresis that keeps a machine near the boundary from flapping.
FULL_COLD_PREFILL_TPS = 225.0
FULL_DECODE_TPS = 15.0
MIN_COLD_FOR_LIGHT = 3
MIN_DECODE_FOR_LIGHT = 5
MIN_SAMPLES_FOR_FULL = 10
#: After the first measured decision, the tier changes at most this often.
SWITCH_INTERVAL_SECONDS = 24 * 3600
COLD_WINDOW = 20
DECODE_WINDOW = 40
#: A request whose provider spent at least this long loading the model read its
#: whole prompt: the load started a new runner with an empty prompt cache.
COLD_LOAD_MS = 500
MIN_COLD_PROMPT_TOKENS = 64
MIN_DECODE_TOKENS = 16
#: Plausible bounds for a measured rate. Anything outside is a clock or
#: reporting fault, not a fact about the machine.
MIN_PLAUSIBLE_TPS = 0.5
MAX_PLAUSIBLE_TPS = 200_000.0

#: Ollama stops a cancelled request only between prompt batches, so a foreground
#: request can wait for one batch of background work. The batch is the largest of
#: these that this machine evaluates within ``BATCH_SECONDS``; evaluation speed was
#: measured identical at 128 and 512 on a CPU, so a smaller batch costs nothing.
BATCH_CHOICES: tuple[int, ...] = (512, 256, 128, 64)
BATCH_SECONDS = 3.0
#: Used for a CPU engine until its speed is measured.
DEFAULT_CPU_BATCH = 128

_STATE_FILE = "performance_state.json"
_MAX_ENTRIES = 24
_MODE_CACHE_SECONDS = 2.0

_lock = threading.RLock()
_state: dict[str, Any] | None = None
_mode_cache: dict[str, tuple[float, str]] = {}
_versions: dict[str, tuple[float, str]] = {}
_fingerprint: str | None = None


# --------------------------------------------------------------------------- choice


def performance_mode() -> str:
    """The profile's choice: ``auto`` (the default), ``light`` or ``full``.

    Read on every model request, so cached briefly and never raising.
    """

    try:
        key = str(get_settings().database_url)
    except Exception:  # noqa: BLE001 - settings unavailable means the default
        return "auto"
    now = time.monotonic()
    hit = _mode_cache.get(key)
    if hit is not None and now - hit[0] < _MODE_CACHE_SECONDS:
        return hit[1]
    value = "auto"
    try:
        from app.services.chat_prefs import _db_path, get_preference

        # Reading a preference must never create a database as a side effect.
        stored = get_preference(MODE_KEY) if os.path.exists(_db_path()) else None
        if stored in MODES:
            value = stored
        else:
            default = str(getattr(get_settings(), "performance_mode", "auto") or "auto")
            value = default if default in MODES else "auto"
    except Exception:  # noqa: BLE001
        value = "auto"
    _mode_cache[key] = (now, value)
    return value


def set_performance_mode(mode: str) -> str:
    if mode not in MODES:
        raise ValueError("unsupported_performance_mode")
    from app.services.chat_prefs import set_preference

    set_preference(MODE_KEY, mode)
    _mode_cache.clear()
    return mode


# --------------------------------------------------------------------------- state


def _state_path() -> Path | None:
    base = get_base_settings()
    root: Path | None = None
    if base.data_dir:
        root = Path(base.data_dir).expanduser()
    elif str(base.database_url).startswith("sqlite:///"):
        root = Path(str(base.database_url).removeprefix("sqlite:///")).expanduser().parent
    if root is None:
        return None
    try:
        root = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return root / _STATE_FILE


def _load() -> dict[str, Any]:
    global _state
    if _state is None:
        state: dict[str, Any] = {"entries": {}}
        path = _state_path()
        if path is not None and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("entries"), dict):
                    state = loaded
            except (OSError, ValueError):
                _LOG.warning("performance_state_unreadable; starting afresh")
        _state = state
    return _state


def _save() -> None:
    """Write the state atomically: a crash leaves the old file or the new one."""

    path = _state_path()
    if path is None or _state is None:
        return
    entries = _state.get("entries") or {}
    if len(entries) > _MAX_ENTRIES:
        newest = sorted(entries.items(), key=lambda item: item[1].get("seen", 0), reverse=True)
        _state["entries"] = dict(newest[:_MAX_ENTRIES])
    try:
        handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".perf-", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(_state, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        _LOG.debug("performance_state_write_failed", exc_info=True)


def reset_state(*, memory_only: bool = False) -> None:
    """Forget cached state; tests and an explicit reset use this."""

    global _state, _fingerprint
    with _lock:
        _state = None if memory_only else {"entries": {}}
        _fingerprint = None
        _mode_cache.clear()
        _versions.clear()
        if not memory_only:
            _save()


def _machine_fingerprint() -> str:
    global _fingerprint
    if _fingerprint is None:
        total = 0
        try:
            from app.services.provider_runtime.memory_budget import system_memory

            total = round(system_memory().total_gb)
        except Exception:  # noqa: BLE001
            total = 0
        _fingerprint = "|".join(
            (
                platform.system(),
                platform.machine(),
                (platform.processor() or "")[:80],
                str(os.cpu_count() or 0),
                f"{total}g",
            )
        )
    return _fingerprint


def _ollama_version(base_url: str) -> str:
    root = base_url.rstrip("/")
    now = time.monotonic()
    hit = _versions.get(root)
    if hit is not None and now - hit[0] < 600:
        return hit[1]
    version = ""
    try:
        import requests

        response = requests.get(f"{root}/api/version", timeout=1.0)
        response.raise_for_status()
        version = str(response.json().get("version") or "")
    except Exception:  # noqa: BLE001 - an unknown version is just part of the key
        version = hit[1] if hit else ""
    _versions[root] = (now, version)
    return version


def _engine_version(base_url: str) -> str:
    """Part of every key: a new engine build starts its measurements afresh."""

    from app.services.llm_registry.engines import is_native_key

    if is_native_key(base_url):
        try:
            from app.services.native_runtime.installer import read_current

            return str(read_current().get("install_id") or "")
        except Exception:  # noqa: BLE001
            return ""
    return _ollama_version(base_url)


def _model_identity(base_url: str, model: str) -> str:
    """The model in a key. For Neo's own engine also the file's content and where it runs:
    a replaced file, or the same one moved from the GPU to the processor, starts afresh."""

    from app.services.llm_registry.engines import is_native_key

    if not is_native_key(base_url):
        return model
    try:
        from app.services.local_models import store
        from app.services.native_runtime import residency

        sha256 = str(((store.get(model) or {}).get("file") or {}).get("sha256") or "")
        return f"{model}@{sha256[:12]}:{residency.placement(model)}"
    except Exception:  # noqa: BLE001 - an unknown file is just part of the key
        return model


def _key(base_url: str, model: str) -> str:
    return "|".join((
        _machine_fingerprint(), base_url.rstrip("/"), _model_identity(base_url, model),
        _engine_version(base_url),
    ))


def _entry(base_url: str, model: str) -> dict[str, Any]:
    state = _load()
    entries = state.setdefault("entries", {})
    key = _key(base_url, model)
    entry = entries.get(key)
    if entry is None:
        entry = {"cold": [], "decode": [], "loads": [], "tier": None, "since": None}
        entries[key] = entry
    return entry


# --------------------------------------------------------------------------- placement


def placement(base_url: str, model: str) -> str:
    """Where Ollama runs ``model``: ``cpu``, ``gpu``, ``hybrid`` or ``unknown``.

    Read from ``/api/ps`` while the model is loaded and remembered after, so a
    model that is not loaded right now is still known.
    """

    from app.services.llm import ollama_loaded_model
    from app.services.llm_registry.engines import is_native_key

    if is_native_key(base_url):
        # Neo chooses where its own engine runs; nothing needs to be observed.
        from app.services.native_runtime.residency import placement as native_placement

        return native_placement(model)
    loaded = ollama_loaded_model(base_url, model)
    kind: str | None = None
    if loaded is not None:
        size, vram = loaded.get("size"), loaded.get("size_vram")
        if isinstance(size, int) and size > 0 and isinstance(vram, int) and vram >= 0:
            kind = "cpu" if vram == 0 else "gpu" if vram >= 0.9 * size else "hybrid"
    with _lock:
        entry = _entry(base_url, model)
        if kind is not None:
            if entry.get("placement") != kind:
                entry["placement"] = kind
                _save()
            return kind
        return str(entry.get("placement") or "unknown")


# --------------------------------------------------------------------------- samples


def record_sample(base_url: str, model: str, usage: dict[str, Any] | None) -> None:
    """Learn from one completed Ollama request's own timings. Never raises."""

    if not usage or not base_url or not model:
        return
    try:
        _record(base_url, model, usage)
    except Exception:  # noqa: BLE001 - measuring must never fail a request
        _LOG.debug("performance_sample_failed", exc_info=True)


def _rate(tokens: Any, milliseconds: Any) -> float | None:
    if not isinstance(tokens, int) or tokens <= 0:
        return None
    if not isinstance(milliseconds, (int, float)) or milliseconds <= 0:
        return None
    rate = tokens / (milliseconds / 1000)
    return rate if MIN_PLAUSIBLE_TPS <= rate <= MAX_PLAUSIBLE_TPS else None


def _record(base_url: str, model: str, usage: dict[str, Any]) -> None:
    load_ms = usage.get("load_ms")
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    loaded = isinstance(load_ms, (int, float)) and load_ms >= COLD_LOAD_MS
    evaluated = usage.get("prefill_tokens")
    if isinstance(evaluated, int) and isinstance(usage.get("cached_tokens"), int):
        # The engine says how much of the prompt it evaluated and how much came from
        # its cache, so every request is a cold-rate sample, loaded or not.
        cold = (
            _rate(evaluated, usage.get("prefill_ms"))
            if evaluated >= MIN_COLD_PROMPT_TOKENS
            else None
        )
    else:
        cold = (
            _rate(prompt, usage.get("prefill_ms"))
            if loaded and isinstance(prompt, int) and prompt >= MIN_COLD_PROMPT_TOKENS
            else None
        )
    decode = (
        _rate(completion, usage.get("decode_ms"))
        if isinstance(completion, int) and completion >= MIN_DECODE_TOKENS
        else None
    )
    if not loaded and cold is None and decode is None:
        return
    with _lock:
        entry = _entry(base_url, model)
        if loaded:
            entry["loads"] = (entry.get("loads") or [])[-9:] + [int(load_ms)]
            entry["loaded_at"] = time.time()
        if cold is not None:
            entry["cold"] = (entry.get("cold") or [])[-(COLD_WINDOW - 1):] + [round(cold, 2)]
        if decode is not None:
            entry["decode"] = (entry.get("decode") or [])[-(DECODE_WINDOW - 1):] + [
                round(decode, 2)
            ]
        entry["seen"] = time.time()
        _classify(entry, time.time())
        _choose_batch(entry, time.time())
        _save()


def _median(values: list[float] | None) -> float | None:
    return statistics.median(values) if values else None


def _classify(entry: dict[str, Any], now: float) -> None:
    cold, decode = entry.get("cold") or [], entry.get("decode") or []
    cold_median, decode_median = _median(cold), _median(decode)
    slow = (
        len(cold) >= MIN_COLD_FOR_LIGHT and cold_median is not None
        and cold_median < LIGHT_COLD_PREFILL_TPS
    ) or (
        len(decode) >= MIN_DECODE_FOR_LIGHT and decode_median is not None
        and decode_median < LIGHT_DECODE_TPS
    )
    fast = (
        len(cold) >= MIN_SAMPLES_FOR_FULL and cold_median is not None
        and cold_median > FULL_COLD_PREFILL_TPS
        and len(decode) >= MIN_SAMPLES_FOR_FULL and decode_median is not None
        and decode_median > FULL_DECODE_TPS
    )
    current = entry.get("tier")
    since = entry.get("since")
    if current is not None and since is not None and now - float(since) < SWITCH_INTERVAL_SECONDS:
        return
    target = "light" if slow else "full" if fast else None
    if target is None or target == current:
        return
    entry["tier"], entry["since"] = target, now
    entry["reason"] = "measured_slow" if target == "light" else "measured_fast"
    _LOG.info("performance_tier_changed tier=%s reason=%s", target, entry["reason"])


def _choose_batch(entry: dict[str, Any], now: float) -> None:
    cold = entry.get("cold") or []
    if len(cold) < MIN_COLD_FOR_LIGHT:
        return
    rate = _median(cold) or 0.0
    choice = next(
        (size for size in BATCH_CHOICES if size / max(rate, 1e-6) <= BATCH_SECONDS),
        BATCH_CHOICES[-1],
    )
    current = entry.get("num_batch")
    if current == choice:
        return
    changed_at = entry.get("batch_since")
    # Changing the batch reloads the model, so it moves rarely.
    recent = changed_at is not None and now - changed_at < SWITCH_INTERVAL_SECONDS
    if current is not None and recent:
        return
    entry["num_batch"], entry["batch_since"] = choice, now


# --------------------------------------------------------------------------- decisions


def inference_tier(base_url: str | None, model: str | None, provider_type: str = "ollama") -> Tier:
    return describe(base_url, model, provider_type)["tier"]


def describe(base_url: str | None, model: str | None, provider_type: str = "ollama") -> dict:
    """The resolved inference tier and why, for a provider and model."""

    mode = performance_mode()
    if mode in ("light", "full"):
        return {"tier": mode, "reason": "chosen", "mode": mode}
    if not engine_traits(provider_type).local or not base_url or not model:
        return {"tier": "full", "reason": "remote_provider", "mode": mode}
    try:
        kind = placement(base_url, model)
        with _lock:
            entry = dict(_entry(base_url, model))
    except Exception:  # noqa: BLE001 - unknown means no change
        return {"tier": "full", "reason": "unknown", "mode": mode}
    tier = entry.get("tier")
    if tier in ("light", "full"):
        return {"tier": tier, "reason": entry.get("reason") or "measured", "mode": mode,
                "placement": kind}
    if kind in ("cpu", "hybrid"):
        return {"tier": "light", "reason": f"{kind}_engine", "mode": mode, "placement": kind}
    return {"tier": "full", "reason": f"{kind}_engine", "mode": mode, "placement": kind}


def pinned_num_batch(
    base_url: str | None, model: str | None, provider_type: str = "ollama"
) -> int | None:
    """The prompt batch to send on every request to this engine, or None for its default.

    Only a Light local engine is pinned. Every request to the model -- answers,
    helpers, extraction, preparation -- must send the same value, because a
    change reloads the model.
    """

    if not engine_traits(provider_type).local or not base_url or not model:
        return None
    try:
        tier = inference_tier(base_url, model, provider_type)
        kind = placement(base_url, model)
        with _lock:
            measured = _entry(base_url, model).get("num_batch")
    except Exception:  # noqa: BLE001
        return None
    return _batch_for(tier, kind, measured)


def _batch_for(tier: str, kind: str, measured: Any) -> int | None:
    """The one rule both batch lookups share, so they can never disagree."""

    if tier != "light":
        return None
    if isinstance(measured, int) and measured in BATCH_CHOICES:
        return measured
    return DEFAULT_CPU_BATCH if kind in ("cpu", "hybrid") else None


def known_num_batch(base_url: str | None, model: str | None) -> int | None:
    """``pinned_num_batch`` from what Neo already knows, without contacting the engine.

    For requests built away from the chat path (memory extraction), which must
    send the same batch as chat but must not add probes of their own. Chat has
    always reached the engine first, so what it learned is here; before that,
    nothing is pinned yet and the engine's default is what chat will send too.
    """

    if not base_url or not model:
        return None
    root = base_url.rstrip("/")
    hit = _versions.get(root)
    if hit is None:
        return None
    key = "|".join((_machine_fingerprint(), root, model, hit[1]))
    try:
        mode = performance_mode()
        with _lock:
            entry = dict((_load().get("entries") or {}).get(key) or {})
    except Exception:  # noqa: BLE001
        return None
    kind = str(entry.get("placement") or "unknown")
    if mode in ("light", "full"):
        tier = mode
    elif entry.get("tier") in ("light", "full"):
        tier = entry["tier"]
    else:
        tier = "light" if kind in ("cpu", "hybrid") else "full"
    return _batch_for(tier, kind, entry.get("num_batch"))


def defers_background(
    base_url: str | None, model: str | None, provider_type: str = "ollama"
) -> bool:
    """Whether background model work on this engine must wait for, and yield to, foreground work.

    On every tier: one local engine answers one request at a time however fast it is, so
    work nobody is waiting for would hold up an answer somebody is. Only an engine that
    cannot be interrupted, or one that is not on this machine, is left as it was.
    """

    traits = engine_traits(provider_type)
    return bool(traits.local and traits.preemptible and base_url and model)


def load_marker(base_url: str, model: str) -> float | None:
    """When this model was last seen loading; changes whenever it reloads."""

    with _lock:
        value = _entry(base_url, model).get("loaded_at")
    return float(value) if isinstance(value, (int, float)) else None


def route_tier(route_name: str | None) -> Tier:
    """The tier of whatever model a provider-runtime route resolves to now.

    Full when the route cannot be resolved: an unknown engine keeps today's
    behaviour rather than losing a step it may well afford.
    """

    try:
        from app.services.provider_runtime.router import select

        route = select(route_name or "chat", route_name or None)
    except Exception:  # noqa: BLE001
        return "full"
    provider = route.get("provider_record") or {}
    record = route.get("model_record") or {}
    return inference_tier(
        str(provider.get("base_url") or "") or None,
        str(record.get("model_name") or "") or None,
        str(provider.get("provider_type") or "ollama"),
    )


def calibrations() -> list[dict[str, Any]]:
    """Stored results of the optional speed check (``native_runtime.calibration``)."""

    with _lock:
        return [dict(item) for item in _load().get("calibrations") or [] if isinstance(item, dict)]


def save_calibration(result: dict[str, Any]) -> None:
    """Keep a speed check's result, replacing the model's earlier one."""

    with _lock:
        state = _load()
        kept = [item for item in state.get("calibrations") or []
                if isinstance(item, dict) and item.get("model") != result.get("model")]
        state["calibrations"] = [*kept[-(_MAX_ENTRIES - 1):], result]
        _save()


def cold_prefill_tps(base_url: str, model: str) -> float | None:
    with _lock:
        return _median(_entry(base_url, model).get("cold"))


def status(base_url: str | None, model: str | None, provider_type: str = "ollama") -> dict:
    """What Settings shows: the choice, the resolved tier and what it rests on."""

    described = describe(base_url, model, provider_type)
    summary: dict[str, Any] = {**described, "model": model or None}
    if engine_traits(provider_type).local and base_url and model:
        try:
            with _lock:
                entry = dict(_entry(base_url, model))
            summary.update(
                cold_samples=len(entry.get("cold") or []),
                decode_samples=len(entry.get("decode") or []),
                cold_prefill_tps=_median(entry.get("cold")),
                decode_tps=_median(entry.get("decode")),
                num_batch=pinned_num_batch(base_url, model, provider_type),
            )
        except Exception:  # noqa: BLE001
            pass
    return summary
