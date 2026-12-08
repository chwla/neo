"""The memory manager: which models are in memory, how big, and who waits for whom.

One model file never runs twice. Requests for a model share its instance; several models
stay loaded together only while they fit. Everything is decided under one lock, and
everything slow (waiting for requests to finish, stopping, loading) happens on the launch
thread of the instance that needs it, so a request only ever waits for its own model.

**Context.** An instance is as large as its requests need plus a quarter, so a growing
conversation reloads its model a few times, not every turn. A request that needs more
starts a larger instance: the old one finishes what it is answering, is stopped, and only
then is the new one loaded. One left much larger than its recent use is let go early.

**Room.** What is free now (the operating system's figure, so a browser or Ollama
counts), less a headroom, decides what fits. When a model does not, in this order: idle
models are unloaded (those only background work used, then the longest unused), the new
model is made as small as its request allows, it waits for models still answering, it
gives up the room that keeps a conversation from being read again (``SIZES``), and
finally it may dip into the headroom. Past that the person gets an honest error. The
model they chose is never swapped for another.

**Embedding models** are loaded beside the others when there is room, and never make
another model leave.

**Background work** (preparing a prompt, say) uses what is loaded. It may load its model
when nothing has to make room for it, and never reloads, enlarges or evicts anything. A
load it started is abandoned if someone waiting needs something else.

**When memory runs out anyway,** the model moves down a ladder for half an hour: the
smallest size its request allows, then the processor instead of the GPU, then a
half-precision context where that has been verified for the model, then the error.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.native_runtime import devices, procinfo
from app.services.native_runtime.launch import CHECKPOINTS, LaunchConfig
from app.services.native_runtime.supervisor import (
    EngineError,
    Instance,
    Supervisor,
    keep_alive_seconds,
    ran_out_of_memory,
    supervisor,
)

_LOG = logging.getLogger("neo.native_runtime.memory")
_MIB = 1024**2
_GIB = 1024**3

#: The usual smallest context, so short and ordinary turns share one instance ...
MIN_CONTEXT = 8192
#: ... and the smallest when memory is short.
TIGHT_CONTEXT = 4096
#: Room to grow beyond what a request needs, and the steps sizes come in.
GROWTH = 1.25
CONTEXT_STEP = 1024

BATCH = 512
#: Prompt cache. Each turn sends short prompts of its own (routing, search planning) before
#: the conversation's, and the engine sets the conversation aside here meanwhile. One that
#: does not fit is dropped and read again in full, every turn (measured on b12977), so there
#: is always room for a full context plus those prompts ...
CACHE_HELPER_TOKENS = 2048
#: ... and for a few other chats up to (tokens, MiB, share of total memory) on Light and Full.
CACHE_LIGHT = (8192, 1024, 0.10)
CACHE_FULL = (12288, 4096, 0.15)
#: A model with sliding or recurrent layers saves its whole state with every prompt, and
#: ``CHECKPOINTS`` copies of it. With room for this many prompts the conversation is never
#: read again, web turns (routing, search planning, the conversation) included ...
CACHED_PROMPTS = 3
#: ... with this many nor is the routing prompt, which is worth it where a state is small ...
CACHED_PROMPTS_SMALL_STATE = 4
SMALL_STATE_BYTES = 64 * _MIB
#: ... and with this many an ordinary turn reads nothing again, which is what is kept when
#: memory is short. All measured on b12977, with seven models from 0.8B to 26B.
CACHED_PROMPTS_SNUG = 2
#: The last resort: only the short prompts are kept, and a conversation is read again.
LEAST_CACHE_MIB = 128
#: Ways to launch, in the order they are tried when memory is short: as usual; with the
#: usual context and a cache for what the request needs now; with the smallest context it
#: allows; and without room to set a conversation aside.
SIZES = ("normal", "snug", "tight", "least")
#: For a model whose context cost is unknown.
UNKNOWN_KV_PER_TOKEN = 100 * 1024
#: Compute buffers and the engine itself.
OVERHEAD_BYTES = int(0.35 * _GIB)
#: How far into the headroom a request someone is waiting for may go: the share of total
#: memory beyond what is free. The system compresses or swaps other programs' idle memory.
STRETCH_SHARE = 0.15

#: An instance left larger than it is used for, whose model was switched away from, or that
#: only background work has used, is let go after this long idle instead of
#: ``native_keep_alive``.
SPARE_IDLE_SECONDS = 300.0
OVERSIZED = 1.5
RECENT_SECONDS = 900.0
#: Under memory pressure an instance idle this long may be unloaded at once.
PRESSURE_IDLE_SECONDS = 60.0

#: How long a model stays on a lower rung after memory ran out.
LADDER_SECONDS = 1800.0
RUNGS = ("normal", "tight", "cpu", "half_precision")
#: Crashes with no sign of their cause count as memory trouble when they repeat.
CRASH_WINDOW_SECONDS = 600.0
_MAX_ROUNDS = 12
_POLL = 0.05

#: model id -> (rung, until)
_ladder: dict[str, tuple[int, float]] = {}
_crashes: dict[str, list[float]] = {}
_events: deque[dict[str, Any]] = deque(maxlen=50)
#: When someone last chose where models run. What was loaded before moves once it is idle.
_moved_at = 0.0
_guard = threading.Lock()


class Interrupted(RuntimeError):
    """The caller stopped waiting: Stop was pressed, or foreground work needed the engine."""


@dataclass(frozen=True)
class Request:
    entry: dict[str, Any]
    model: Path
    projector: Path | None
    needed: int
    embeddings: bool
    background: bool
    parts: tuple[Path, ...] = ()

    @property
    def model_id(self) -> str:
        return str(self.entry["id"])

    @property
    def trained(self) -> int:
        return int(self.entry.get("context_length") or 0)

    @property
    def weights(self) -> int:
        projector = self.entry.get("mmproj") if self.projector is not None else None
        parts = (self.entry["file"], *(self.entry.get("parts") or []))
        return sum(int(part["size"]) for part in parts) + int((projector or {}).get("size") or 0)

    @property
    def kv_per_token(self) -> int:
        known = self.entry.get("kv_bytes_per_token")
        return int(UNKNOWN_KV_PER_TOKEN if known is None else known)

    @property
    def state(self) -> int:
        """What its sliding and recurrent layers take, whatever the conversation's length."""

        return int(self.entry.get("state_bytes") or 0)

    @property
    def saved_state(self) -> int:
        """The part of ``state`` that is copied into the prompt cache."""

        return int(self.entry.get("saved_state_bytes") or 0)

    def same_model(self, instance: Instance) -> bool:
        config = instance.config
        return (config.model, config.mmproj, config.embeddings) == (
            self.model, self.projector, self.embeddings
        )

    def satisfied_by(self, instance: Instance) -> bool:
        return instance.config.ctx >= self.needed or instance.config.ctx >= self.trained > 0


def _note(event: str, model: str, reason: str = "", **details: Any) -> None:
    record = {"at": time.time(), "event": event, "model": model, "reason": reason, **details}
    _events.append(record)
    _LOG.info("native_memory %s", {k: v for k, v in record.items() if k != "at"})


def events() -> list[dict[str, Any]]:
    """What the memory manager did lately and why, newest last."""

    return [dict(item) for item in list(_events)]


# --------------------------------------------------------------------------- sizes


def rung(model_id: str) -> int:
    with _guard:
        level, until = _ladder.get(model_id, (0, 0.0))
        if level and time.monotonic() >= until:
            _ladder.pop(model_id, None)
            return 0
        return level


def placement(model_id: str | None = None) -> str:
    """Where the built-in engine runs a model here: ``gpu`` or ``cpu``."""

    if model_id and rung(model_id) >= RUNGS.index("cpu"):
        return "cpu"
    return devices.choose(model_id)[0]


def _light(model_id: str) -> bool:
    from app.services import performance
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY

    try:
        return performance.inference_tier(NATIVE_ENGINE_KEY, model_id, "native") == "light"
    except Exception:  # noqa: BLE001 - an unknown tier means the conservative one
        return True


def _batch(model_id: str, light: bool) -> int:
    # The engine stops a cancelled prompt read only between batches, so a batch larger
    # than the 512-token micro-batch the GPU computes in only makes a pre-empted
    # background read hold the engine longer. Measured on an M5 (neo-tests evidence
    # native-p3-checkpoint): no slower to read prompts of 1k-8k tokens than 2048, and the
    # longest wait behind a pre-empted read fell from 2.4 s to 1.8 s.
    if not light:
        return BATCH
    # The same pinned prompt batch the low-end work chose for Ollama on this machine
    # (measured, or 128 on a CPU): a small batch is what keeps Stop quick.
    from app.services import performance
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY

    try:
        pinned = performance.pinned_num_batch(NATIVE_ENGINE_KEY, model_id, "native")
    except Exception:  # noqa: BLE001
        pinned = None
    return int(pinned or BATCH)


def context_size(needed: int, trained: int, *, tight: bool) -> int:
    """The context to launch with: what is needed, with room to grow unless ``tight``."""

    wanted = max(needed, TIGHT_CONTEXT) if tight else max(int(needed * GROWTH), MIN_CONTEXT)
    size = -(-wanted // CONTEXT_STEP) * CONTEXT_STEP
    return min(size, trained) if trained else size


def prompt_cache_mib(
    ctx: int, kv_per_token: int, total_gb: float, *, light: bool, saved_state: int = 0
) -> int:
    tokens, most, share = CACHE_LIGHT if light else CACHE_FULL
    others = min(tokens * kv_per_token // _MIB, most)
    if total_gb:
        others = min(others, int(total_gb * 1024 * share))
    small = saved_state <= SMALL_STATE_BYTES
    prompts = CACHED_PROMPTS_SMALL_STATE if small else CACHED_PROMPTS
    conversation = (
        (ctx + CACHE_HELPER_TOKENS) * kv_per_token + _saved(prompts, saved_state)
    ) // _MIB
    return int(max(LEAST_CACHE_MIB, others, conversation))


def _saved(prompts: int, saved_state: int) -> int:
    return prompts * (1 + CHECKPOINTS) * saved_state


def plan(request: Request, total_gb: float, size: str = "normal") -> LaunchConfig:
    """The launch settings for a request, on the rung its model is on."""

    level = rung(request.model_id)
    if level >= RUNGS.index("tight"):
        size = "least"
    if request.embeddings:
        # Read in one piece, so the batch is as large as the context.
        ctx = min(request.needed, request.trained) if request.trained else request.needed
        return LaunchConfig(
            model=request.model, ctx=ctx, batch=ctx, ubatch=ctx, cache_ram_mib=0, embeddings=True,
            device=placement(request.model_id), parts=request.parts,
        )
    light = _light(request.model_id)
    ctx = context_size(request.needed, request.trained, tight=size in {"tight", "least"})
    batch = _batch(request.model_id, light)
    cache = prompt_cache_mib(
        ctx, request.kv_per_token, total_gb, light=light, saved_state=request.saved_state
    )
    if size == "least":
        cache = LEAST_CACHE_MIB
    elif size != "normal":
        now = (
            max(request.needed, TIGHT_CONTEXT) * request.kv_per_token
            + _saved(CACHED_PROMPTS_SNUG, request.saved_state)
        ) // _MIB
        cache = min(cache, max(LEAST_CACHE_MIB, now))
    half = level >= RUNGS.index("half_precision")
    device = placement(request.model_id)
    # Measured on an M5 with a 3B Q4_K_M model: the engine's copy of the weights for the
    # processor takes 1.9 GB and halves the time to read a short prompt (a long one takes
    # a fifth longer). Other processors have not been measured and always keep it.
    repack = not (device == "cpu" and size == "least" and devices.apple_silicon())
    return LaunchConfig(
        model=request.model, ctx=ctx, batch=batch, ubatch=min(batch, 512), cache_ram_mib=cache,
        mmproj=request.projector,
        device=device, kv_type="q8_0" if half else "f16", repack=repack, parts=request.parts,
    )


def footprint(request: Request, config: LaunchConfig) -> int:
    """The computer's memory an instance is expected to take, in bytes."""

    weights = request.weights
    context = request.kv_per_token * config.ctx + request.state
    if config.kv_type == "q8_0":
        context = context * 17 // 32
    if config.device == "gpu" and not devices.unified_memory():
        # The card holds the model and its context; the engine fits what it can there
        # itself (``--fit``) and leaves the rest here.
        weights, context = weights // 4, context // 4
    return weights + context + config.cache_ram_mib * _MIB + OVERHEAD_BYTES


def expected(model: dict[str, Any], total_gb: float) -> int:
    """The memory, in bytes, a catalogue model takes for ordinary use: a conversation of
    the usual length, and room to set it aside."""

    from app.services.local_models import sizing

    native = model["native"]
    known = native.get("engine") or {}
    entry = {
        "id": model["id"], "file": {"size": sum(int(f["size"]) for f in native["files"])},
        "context_length": model.get("context_length"),
        "kv_bytes_per_token": known.get("kv_bytes_per_token") or sizing.kv_bytes_per_token(model),
        "state_bytes": known.get("state_bytes"),
        "saved_state_bytes": known.get("saved_state_bytes"),
    }
    request = Request(entry=entry, model=Path(), projector=None, needed=MIN_CONTEXT // 2,
                      embeddings=False, background=False)
    return footprint(request, plan(request, total_gb))


def _held(instance: Instance) -> int:
    """What stopping an instance gives back to the system's "available" figure."""

    reading = instance.memory
    if not reading:
        return instance.estimate
    # Linux already counts mapped weights as available; macOS and Windows do not while
    # a process is using them.
    if sys.platform.startswith("linux"):
        return int(reading["private"])
    return max(int(reading["resident"]), int(reading["private"]) + _locked_weights(instance))


def _locked_weights(instance: Instance) -> int:
    """macOS: the weights of a model on the GPU that are locked in memory.

    Once memory runs short macOS stops counting them as the engine's own, though they are
    still there: measured with a 17 GB model, 4.7 GB "resident" and 20 GB freed by stopping
    it. Only the whole computer's locked memory tells, so it is compared with what it was
    before the launch.
    """

    if instance.locked_before is None or instance.config.device != "gpu":
        return 0
    locked = procinfo.locked_memory()
    if locked is None:
        return 0
    try:
        weights = sum(path.stat().st_size for path in instance.config.readable_files())
    except OSError:
        return 0
    return max(0, min(weights, locked - instance.locked_before))


# --------------------------------------------------------------------------- deciding


@dataclass(frozen=True)
class _Room:
    """What the memory figures allow, read once per decision."""

    total: int
    free: int
    headroom: int

    def comfortable(self, size: int, given_back: int) -> bool:
        return not self.total or size <= self.free + given_back - self.headroom

    def possible(self, size: int, given_back: int) -> bool:
        stretch = int(self.total * STRETCH_SHARE)
        return not self.total or size <= self.free + given_back + stretch


def _room(sup: Supervisor) -> _Room:
    from app.services.provider_runtime.memory_budget import system_memory

    reading = system_memory(fresh=True)
    # A launch under way has not taken its memory yet, but it will.
    coming = sum(i.estimate for i in sup.running() if not i.settled.is_set())
    return _Room(
        total=int(reading.total_gb * _GIB),
        free=int(reading.available_gb * _GIB) - coming,
        headroom=int(reading.headroom_gb * _GIB),
    )


def _make_room(
    request: Request, sup: Supervisor, replaced: list[Instance]
) -> tuple[LaunchConfig, int, list[Instance]]:
    """Launch settings that fit, their size, and the other models that make way for them."""

    room = _room(sup)
    total_gb = room.total / _GIB
    normal, snug, tight, least = (plan(request, total_gb, size) for size in SIZES)
    given = sum(_held(i) for i in replaced)
    others = [i for i in sup.running() if i not in replaced and not i.retiring]
    if request.background:
        size = footprint(request, normal)
        if any(not i.settled.is_set() for i in others) or not room.comfortable(size, given):
            raise Interrupted("no free memory for background work")
        return normal, size, []

    if request.embeddings:
        # Memory and search work without it, by matching words; a conversation whose model
        # was unloaded for it would be read again.
        size = footprint(request, normal)
        if not room.possible(size, given):
            raise Interrupted("no free memory for the embedding model")
        return normal, size, []

    # Those already on their way out, then those only background work used, then the
    # longest unused.
    idle = [i for i in sup.running() if i.retiring and i not in replaced]
    idle += sorted((i for i in others if Supervisor.idle(i)),
                   key=lambda i: (not i.background, i.last_used))
    busy = [i for i in others if i not in idle]
    for config, queue in (
        (normal, idle), (snug, idle), (tight, idle), (tight, idle + busy), (least, idle + busy),
    ):
        size = footprint(request, config)
        for count in range(len(queue) + 1):
            victims = queue[:count]
            if room.comfortable(size, given + sum(_held(i) for i in victims)):
                return config, size, victims
    everything = idle + busy
    given += sum(_held(i) for i in everything)
    for config in (tight, least):
        size = footprint(request, config)
        if room.possible(size, given):
            return config, size, everything
    raise EngineError(
        "memory",
        f"This model needs about {size / _GIB:.1f} GB of free memory and "
        f"{max(0, room.free + given) / _GIB:.1f} GB is free. "
        "Close some apps, or choose a smaller model.",
    )


def _make_way(sup: Supervisor, instance: Instance, leaving: list[tuple[Instance, str]]) -> None:
    """On the new instance's launch thread: let those leaving finish, then stop them."""

    for other, reason in leaving:
        while not instance.abort_reason:
            with sup.lock:
                done = other.settled.is_set() and (
                    not other.alive or not (other.waiting or other.active)
                )
            if done:
                break
            time.sleep(_POLL)
        if instance.abort_reason:
            return
        sup.stop(other, reason=reason)


def _choose(request: Request, sup: Supervisor) -> Instance:
    """The instance that will serve a request, started if need be (lock held)."""

    mine = [i for i in sup.running() if request.same_model(i) and not i.retiring]
    mine.sort(key=lambda i: (i.state == "ready", i.config.ctx), reverse=True)
    for instance in mine:
        if request.satisfied_by(instance):
            return instance
    if request.background and mine:
        raise Interrupted("background work never reloads a model")
    if not request.background and not request.embeddings:
        for instance in sup.running():
            if instance.background and not instance.settled.is_set() and not instance.retiring:
                # Half loaded for background work, and not what is needed now.
                instance.abort_reason = "someone is waiting for another model"
                if instance not in mine:
                    mine.append(instance)
    config, size, victims = _make_room(request, sup, mine)
    leaving = [(i, "replaced") for i in mine]
    leaving += [(i, f"made room for {request.model_id}") for i in victims]
    evicted = [i for i in victims if not i.retiring]
    for instance, _reason in leaving:
        instance.retiring = True
    for instance in evicted:
        _note("evict", instance.config.model.name, f"made room for {request.model_id}",
              bytes=_held(instance))
    started = sup.begin(
        config, background=request.background, estimate=size,
        before=lambda new: _make_way(sup, new, leaving),
    )
    grown = any(request.same_model(i) for i in mine)
    _note("grow" if grown else "load", request.model_id,
          "background" if request.background else "request",
          ctx=config.ctx, needed=request.needed, cache_mib=config.cache_ram_mib,
          device=config.device, rung=RUNGS[rung(request.model_id)], bytes=size)
    return started


def acquire(
    entry: dict[str, Any],
    needed: int,
    *,
    embeddings: bool = False,
    background: bool = False,
    should_stop: Callable[[], bool] | None = None,
) -> Instance:
    """A ready instance for ``entry``, counted as in use until ``release``.

    Raises ``Interrupted`` when ``should_stop`` says so, or when this is background work
    that would have to reload, enlarge or evict a model.
    """

    from app.services.local_models import store

    trained = int(entry.get("context_length") or 0)
    request = Request(
        entry=entry, model=store.model_path(entry),
        projector=None if embeddings else store.projector_path(entry),
        needed=min(int(needed or 0), trained) if trained else int(needed or 0),
        embeddings=embeddings, background=background, parts=store.part_paths(entry),
    )
    sup = supervisor()
    for _round in range(_MAX_ROUNDS):
        with sup.lock:
            instance = _choose(request, sup)
            instance.waiting += 1
        stopped = False
        while not instance.settled.wait(_POLL) and not stopped:
            stopped = should_stop is not None and should_stop()
        stopped = stopped or (should_stop is not None and should_stop())
        with sup.lock:  # one step, so the instance cannot be stopped in between
            instance.waiting -= 1
            ready = instance.error is None and instance.state == "ready" and instance.alive
            if ready and not stopped:
                sup.take(instance)
                instance.background = instance.background and request.background
                instance.needs.append((time.monotonic(), request.needed))
                return instance
        if stopped:
            raise Interrupted("the caller stopped waiting")
        error = instance.error
        if error is None or instance.abort_reason:
            continue  # it stopped, or made way for something else, before it could serve
        if not _step_down(request, instance, error):
            raise error
    raise EngineError("busy", "The built-in engine kept restarting; try again.")


def release(instance: Instance) -> None:
    supervisor().release(instance)


@contextmanager
def hold(entry: dict[str, Any], needed: int, **kwargs: Any) -> Iterator[Instance]:
    instance = acquire(entry, needed, **kwargs)
    try:
        yield instance
    finally:
        release(instance)


# --------------------------------------------------------------------------- recovery


def _next_rung(request_entry: dict[str, Any], level: int) -> int | None:
    """The rung below ``level`` that can help this model, or None at the bottom."""

    for candidate in range(level + 1, len(RUNGS)):
        name = RUNGS[candidate]
        if name == "cpu" and devices.choose(str(request_entry["id"]))[0] == "cpu":
            continue
        if name == "half_precision" and not (request_entry.get("verified") or {}).get("kv_q8_0"):
            continue
        return candidate
    return None


def _lower(entry: dict[str, Any], why: str) -> bool:
    model_id = str(entry["id"])
    level = _next_rung(entry, rung(model_id))
    if level is None:
        return False
    with _guard:
        _ladder[model_id] = (level, time.monotonic() + LADDER_SECONDS)
    _note("step_down", model_id, why, rung=RUNGS[level])
    return True


def _step_down(request: Request, instance: Instance, error: EngineError) -> bool:
    """After a failed launch: whether to try again with less."""

    if error.category not in {"memory", "load_failed"}:
        return False
    with supervisor().lock:
        if instance.failure_noted:
            return True  # another request waiting for the same launch already did
        instance.failure_noted = True
    _note("load_failed", request.model_id, error.category, ctx=instance.config.ctx,
          device=instance.config.device)
    if _lower(request.entry, "memory ran out" if error.category == "memory" else "load failed"):
        return True
    if error.category == "memory":
        raise EngineError(
            "memory",
            "There is not enough free memory to run this model. Close some apps, or choose "
            "a smaller model.",
            error.detail,
        )
    with _guard:
        _ladder.pop(request.model_id, None)  # not a matter of size: start afresh next time
    return False


def note_crash(entry: dict[str, Any], instance: Instance) -> None:
    """An engine ended while it was answering; decide what its next launch should change."""

    if not instance.exited_event.wait(1.0) or instance.abort_reason:
        return
    with supervisor().lock:
        if instance.failure_noted:
            return
        instance.failure_noted = True
    model_id, now = str(entry["id"]), time.monotonic()
    memory = ran_out_of_memory(instance)
    with _guard:
        recent = [at for at in _crashes.get(model_id, []) if now - at < CRASH_WINDOW_SECONDS]
        _crashes[model_id] = [*recent, now]
    _note("crash", model_id, "memory" if memory else "unknown", exit_code=instance.exit_code,
          ctx=instance.config.ctx)
    if memory or recent:
        _lower(entry, "memory ran out" if memory else "the engine kept crashing")


# --------------------------------------------------------------------------- letting go


def _idle_limit(sup: Supervisor, instance: Instance) -> float | None:
    """How long an idle instance may stay loaded; None for as long as it likes."""

    if instance.started_at < _moved_at and instance.config.device != devices.choose()[0]:
        return 0.0
    keep = keep_alive_seconds()
    if keep is None:
        return None
    # Counted back from its last use: a long conversation someone returns to after a break
    # is still the size it needs.
    recent = [need for at, need in instance.needs if instance.last_used - at < RECENT_SECONDS]
    oversized = (
        instance.config.ctx > MIN_CONTEXT
        and instance.config.ctx > OVERSIZED * max([TIGHT_CONTEXT, *recent])
    )
    switched = not instance.config.embeddings and any(
        other.last_used > instance.last_used
        for other in sup.running()
        if other is not instance and not other.background and not other.config.embeddings
    )
    spare = oversized or switched or instance.background
    return min(keep, SPARE_IDLE_SECONDS) if spare else keep


def device_changed() -> None:
    """Someone chose where models run: let go of what is loaded elsewhere, once it is idle."""

    global _moved_at
    _moved_at = time.time()
    sup = _current()
    if sup is not None:
        trim(sup)


def trim(sup: Supervisor, now: float | None = None) -> list[str]:
    """Unload what has been idle too long, and under memory pressure what is idle at all."""

    from app.services.provider_runtime import memory_budget

    now = time.monotonic() if now is None else now
    stopped = sup.stop_idle(now, limit_for=lambda i: _idle_limit(sup, i))
    if not stopped and memory_budget.under_sustained_pressure():
        with sup.lock:
            idle = sorted(
                (i for i in sup.running()
                 if Supervisor.idle(i) and now - i.last_used >= PRESSURE_IDLE_SECONDS),
                key=lambda i: (not i.background, i.last_used),
            )[:1]
            for instance in idle:
                instance.retiring = True
        for instance in idle:
            _note("evict", instance.config.model.name, "the computer is short of memory",
                  bytes=_held(instance))
            sup.stop(instance, reason="memory pressure")
        stopped = [i.id for i in idle]
    return stopped


# --------------------------------------------------------------------------- reporting


def _current() -> Supervisor | None:
    from app.services.native_runtime import supervisor as supervisor_module

    return supervisor_module._SUPERVISOR


def loaded(model_id: str) -> dict[str, Any] | None:
    """``{"context_length", "size", "size_vram"}`` for a running model, like Ollama's."""

    from app.services.local_models import store

    current = _current()
    entry = store.get(model_id)
    if current is None or entry is None:
        return None
    model = store.model_path(entry)
    for instance in current.running():
        if instance.config.model == model and instance.state == "ready" and not instance.retiring:
            size = store.weights_bytes(entry)
            return {"context_length": instance.config.ctx, "size": size,
                    "size_vram": size if instance.config.device == "gpu" else 0}
    return None


def held_bytes() -> dict[str, int]:
    """What each running instance takes of the computer's memory, by its id."""

    current = _current()
    return {i.id: _held(i) for i in current.running()} if current is not None else {}


def held_gb() -> float:
    """What stopping the models running now would give back."""

    current = _current()
    return sum(_held(i) for i in current.running()) / _GIB if current is not None else 0.0


def usable_context(model_id: str) -> int | None:
    """The longest context there is memory for now, counting what running models would free.

    For features that fill whatever window they are given (agent runs, research): beyond
    this a request would end in a memory error. None when the model or memory is unknown.
    """

    from app.services.local_models import store
    from app.services.provider_runtime.memory_budget import system_memory

    entry, reading = store.get(model_id), system_memory()
    if entry is None or not reading.total_gb:
        return None
    request = Request(entry=entry, model=store.model_path(entry),
                      projector=store.projector_path(entry), needed=0, embeddings=False,
                      background=False)
    room = int((reading.available_gb - reading.headroom_gb + held_gb()) * _GIB)
    fixed = footprint(request, plan(request, reading.total_gb, "tight")) - (
        request.kv_per_token * TIGHT_CONTEXT
    )
    # Twice: the conversation, and the copy the prompt cache sets aside (``plan``).
    tokens = (room - fixed) // (2 * request.kv_per_token) if request.kv_per_token else room
    tokens = max(TIGHT_CONTEXT, int((loaded(model_id) or {}).get("context_length") or 0), tokens)
    tokens = tokens // CONTEXT_STEP * CONTEXT_STEP
    return min(tokens, request.trained) if request.trained else tokens


def loaded_names() -> list[str]:
    from app.services.local_models import store

    current = _current()
    if current is None:
        return []
    paths = {store.model_path(entry): entry["id"] for entry in store.list_models()}
    return [paths[i.config.model] for i in current.running()
            if i.config.model in paths and not i.retiring]


def reset() -> None:
    """Tests only: forget the ladder, crashes and events."""

    with _guard:
        _ladder.clear()
        _crashes.clear()
    _events.clear()
