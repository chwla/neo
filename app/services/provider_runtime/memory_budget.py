"""Context sizes a local engine can hold without pushing the machine into swap.

A local model's memory is its weights plus a key/value cache that grows with the
context size, plus Ollama's own prompt cache. On an 8-16 GB machine running a
browser beside it, the context size Neo asks for decides whether the machine
pages. This module works out a safe context size from what the operating system
says is available *now* (which already counts the browser, other models and every
background service), the model's real per-token cache cost, and a headroom, and
it keeps the chosen size stable: every change reloads the model and drops its
prompt cache, so growing happens once, when needed, and shrinking only under
sustained pressure.

Only engines on this machine are sized: for Ollama on another computer the
figures here describe the wrong machine, and nothing is limited.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import platform
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.services.provider_runtime.budget import CONTEXT_STEPS

_LOG = logging.getLogger("neo.provider_runtime.memory")
_GIB = 1024**3

#: Kept free for the operating system, the browser and everything else.
MIN_HEADROOM_GB = 1.5
HEADROOM_SHARE = 0.15
#: Room for Ollama's prompt cache to grow on a machine that has not capped it.
PROMPT_CACHE_RESERVE_GB = 0.5
#: Below this share of the headroom the machine is under real pressure.
CRITICAL_SHARE = 0.5
#: What a model needs beyond weights and key/value cache: compute buffers and runner.
COMPUTE_OVERHEAD_GB = 0.35
#: The first load asks for at least this much context when memory allows, so a
#: longer message later does not reload the model.
PREFERRED_FLOOR = 8192
MIN_CONTEXT = CONTEXT_STEPS[0]
#: Pressure must last this long before a loaded context is shrunk ...
SHRINK_AFTER_SECONDS = 30.0
#: ... and a shrink happens at most this often.
SHRINK_INTERVAL_SECONDS = 600.0
#: After the engine refused an allocation, nothing grows for this long.
ALLOCATION_BACKOFF_SECONDS = 1800.0

_MEMORY_TTL = 2.0
_lock = threading.Lock()
_memory: tuple[float, SystemMemory] | None = None
_model_facts: dict[tuple[str, str], tuple[float, dict]] = {}
_pressure_since: float | None = None
_last_shrink: float = 0.0
_allocation_failed_at: dict[tuple[str, str], float] = {}


@dataclass(frozen=True)
class SystemMemory:
    total_gb: float
    available_gb: float

    @property
    def headroom_gb(self) -> float:
        return max(MIN_HEADROOM_GB, HEADROOM_SHARE * self.total_gb)

    @property
    def critical(self) -> bool:
        return bool(self.total_gb) and self.available_gb < self.headroom_gb * CRITICAL_SHARE


def _read_memory() -> SystemMemory:
    from app.services.local_models import probe

    system = platform.system()
    total = available = 0.0
    if system == "Windows":
        kernel = probe._windows_memory_gb()
        if kernel:
            total, available = kernel
    elif system == "Darwin":
        try:
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / _GIB
        except (OSError, ValueError):
            total = 0.0
        available = probe._macos_available_gb(probe._Scan()) or 0.0
    else:
        meminfo = probe._parse_meminfo()
        total = meminfo.get("MemTotal", 0.0)
        available = meminfo.get("MemAvailable", meminfo.get("MemFree", 0.0))
        limit = probe._cgroup_memory_limit_gb()
        if limit is not None:
            used = probe._cgroup_memory_usage_gb()
            total = min(total, limit) if total else limit
            available = min(available, max(0.0, limit - (used or 0.0)))
    available = min(available, total or available)
    return SystemMemory(total_gb=float(total), available_gb=float(available))


def system_memory(*, fresh: bool = False) -> SystemMemory:
    """Total and currently available memory of this machine, cached for two seconds."""

    global _memory
    now = time.monotonic()
    with _lock:
        if not fresh and _memory is not None and now - _memory[0] < _MEMORY_TTL:
            return _memory[1]
    try:
        reading = _read_memory()
    except Exception:  # noqa: BLE001 - unknown memory means "do not limit"
        reading = SystemMemory(0.0, 0.0)
    with _lock:
        _memory = (now, reading)
    return reading


def is_local_engine(base_url: str | None) -> bool:
    """Whether an engine address is this machine (or the container host it runs on)."""

    host = (urlsplit(str(base_url or "")).hostname or "").strip("[]").lower()
    if not host:
        return False
    if host in {"localhost", "host.docker.internal", "host.containers.internal"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _facts(base_url: str, model: str) -> dict:
    """Weights size and key/value bytes per token, from Ollama's own model metadata."""

    import requests

    key = (base_url.rstrip("/"), model)
    now = time.monotonic()
    with _lock:
        hit = _model_facts.get(key)
        if hit is not None and now - hit[0] < 600:
            return hit[1]
    facts: dict = {}
    root = key[0]
    try:
        tags = requests.get(f"{root}/api/tags", timeout=2).json().get("models") or []
        for item in tags:
            if isinstance(item, dict) and model in (item.get("name"), item.get("model")):
                if isinstance(item.get("size"), int):
                    facts["weights_bytes"] = item["size"]
                break
        info = requests.post(f"{root}/api/show", json={"model": model}, timeout=3).json()
        model_info = info.get("model_info") or {}
        arch = str(model_info.get("general.architecture") or "")

        def field(name: str):
            value = model_info.get(f"{arch}.{name}")
            return value if isinstance(value, int) and value > 0 else None

        layers = field("block_count")
        heads_kv = field("attention.head_count_kv") or field("attention.head_count")
        key_length = field("attention.key_length")
        value_length = field("attention.value_length")
        if not key_length:
            embedding, heads = field("embedding_length"), field("attention.head_count")
            key_length = embedding // heads if embedding and heads else None
        value_length = value_length or key_length
        if layers and heads_kv and key_length:
            # f16 keys and values. A quantized cache needs less, so this errs safe.
            facts["kv_bytes_per_token"] = 2 * layers * heads_kv * (key_length + value_length)
    except Exception:  # noqa: BLE001 - unknown facts mean "do not limit"
        _LOG.debug("model_facts_unavailable model=%s", model, exc_info=True)
    with _lock:
        _model_facts[key] = (now, facts)
    return facts


def safe_context(base_url: str, model: str, *, loaded: dict | None = None) -> int | None:
    """The largest context step this model can take here without paging, or None.

    None means "no limit known": an engine elsewhere, or figures that could not be
    read. Counts the model's own resident memory as available when it is loaded,
    since asking for a size that is already held allocates nothing new.
    """

    if not is_local_engine(base_url):
        return None
    memory = system_memory()
    if memory.total_gb <= 0:
        return None
    facts = _facts(base_url, model)
    per_token = facts.get("kv_bytes_per_token")
    weights = facts.get("weights_bytes")
    if not per_token or not weights:
        return None
    resident = 0.0
    if loaded and isinstance(loaded.get("size"), int):
        resident = loaded["size"] / _GIB
    budget_gb = (
        memory.available_gb
        + resident
        - memory.headroom_gb
        - weights / _GIB
        - COMPUTE_OVERHEAD_GB
        - PROMPT_CACHE_RESERVE_GB
    )
    if budget_gb <= 0:
        return MIN_CONTEXT
    tokens = int(budget_gb * _GIB / per_token)
    fitting = [step for step in CONTEXT_STEPS if step <= tokens]
    return fitting[-1] if fitting else MIN_CONTEXT


def note_allocation_failure(base_url: str, model: str) -> None:
    with _lock:
        _allocation_failed_at[(base_url.rstrip("/"), model)] = time.monotonic()


def growth_allowed(base_url: str, model: str) -> bool:
    with _lock:
        failed = _allocation_failed_at.get((base_url.rstrip("/"), model))
    return failed is None or time.monotonic() - failed >= ALLOCATION_BACKOFF_SECONDS


def under_sustained_pressure() -> bool:
    """True once memory has stayed critical for ``SHRINK_AFTER_SECONDS``."""

    global _pressure_since
    memory = system_memory()
    now = time.monotonic()
    with _lock:
        if not memory.critical:
            _pressure_since = None
            return False
        if _pressure_since is None:
            _pressure_since = now
        return now - _pressure_since >= SHRINK_AFTER_SECONDS


def claim_shrink() -> bool:
    """Whether a shrink may happen now; records it when it may."""

    global _last_shrink
    now = time.monotonic()
    with _lock:
        if now - _last_shrink < SHRINK_INTERVAL_SECONDS:
            return False
        _last_shrink = now
        return True


def choose_context(
    base_url: str,
    model: str,
    *,
    needed: int,
    window: int,
    loaded: dict | None,
    placement: str,
) -> tuple[int, str]:
    """The context size to request on a local CPU engine, and why.

    Never below ``needed``: a smaller context silently drops the start of the
    prompt. Reuses the loaded size whenever it holds the request; otherwise
    loads once at a size that leaves room to grow, within what memory allows.
    """

    loaded_context = int(loaded["context_length"]) if loaded else 0
    if loaded_context >= needed:
        if (
            loaded_context > needed
            and under_sustained_pressure()
            and claim_shrink()
        ):
            return needed, "shrunk_under_pressure"
        return loaded_context, "reused_loaded"
    if placement != "cpu" or not growth_allowed(base_url, model):
        return needed, "needed"
    safe = safe_context(base_url, model, loaded=loaded)
    if safe is None:
        return needed, "needed"
    target = min(max(PREFERRED_FLOOR, needed), safe, window)
    return (target, "room_to_grow") if target > needed else (needed, "needed")


def reset() -> None:
    global _memory, _pressure_since, _last_shrink
    with _lock:
        _memory = None
        _model_facts.clear()
        _pressure_since = None
        _last_shrink = 0.0
        _allocation_failed_at.clear()
