"""Which engine instance serves a model, and how it is launched (P3's simple policy).

Until the memory manager (P4) exists, the rule is deliberately plain:

* one model at a time: starting a model first stops any other that is idle;
* a running instance whose context is at least what the request needs is reused, so
  requests of different sizes never reload the model;
* a request needing more than the running instance has relaunches it larger only when
  it is idle; while it is busy the request uses it as it is, and the runtime's own
  prompt fitting and overflow handling apply;
* starting, stopping and relaunching are decided one request at a time, and a request
  is only ever given a ready instance;
* the context is the smallest step at or above the need (at least 8192), capped by the
  model's trained context, and stepped down while the estimate would not fit in memory.

Launch profiles follow the performance tier: Light pins a small prompt batch (Stop stays
quick on a CPU) and a 1 GiB prompt cache at most; Full reads prompts 512 tokens at a time
and keeps up to 4 GiB of prompt cache. Neither ever uses upstream's 8 GiB default.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any

from app.services.native_runtime.launch import LaunchConfig
from app.services.native_runtime.supervisor import Instance, supervisor

CONTEXT_STEPS = (4096, 8192, 16384, 32768, 65536, 131072)
MIN_CONTEXT = 8192
LIGHT_BATCH = 512
FULL_BATCH = 512
_GIB = 1024**3
#: Held while a request decides to start, stop or relaunch an instance (and while it does).
_DECIDING = threading.Lock()


def placement() -> str:
    """Where the built-in engine runs models here: ``gpu`` (Apple Silicon) or ``cpu``.

    Integrated GPUs elsewhere run on the CPU by default (plan §9.2); calibration (P4)
    may change that when it measures the GPU faster.
    """

    import platform

    if sys.platform == "darwin" and platform.machine().lower() in {"arm64", "aarch64"}:
        return "gpu"
    return "cpu"


def _tier(model_id: str) -> str:
    from app.services import performance
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY

    try:
        return performance.inference_tier(NATIVE_ENGINE_KEY, model_id, "native")
    except Exception:  # noqa: BLE001 - unknown tier means the conservative default
        return "light"


def _memory_gb() -> tuple[float, float, float]:
    from app.services.provider_runtime.memory_budget import system_memory

    reading = system_memory()
    return reading.total_gb, reading.available_gb, reading.headroom_gb


def plan_context(entry: dict[str, Any], needed: int, *, file_bytes: int) -> int:
    trained = int(entry.get("context_length") or 0) or None
    want = max(int(needed or 0), MIN_CONTEXT)
    ctx = next((step for step in CONTEXT_STEPS if step >= want), CONTEXT_STEPS[-1])
    if trained:
        ctx = min(ctx, trained)
    per_token = entry.get("kv_bytes_per_token")
    total_gb, available_gb, headroom_gb = _memory_gb()
    if per_token and total_gb:
        floor = max(int(needed or 0), CONTEXT_STEPS[0])

        def fits(size: int) -> bool:
            need_gb = (file_bytes + int(per_token) * size) / _GIB
            return need_gb <= max(0.0, available_gb - headroom_gb)

        while ctx > floor and not fits(ctx):
            smaller = [step for step in CONTEXT_STEPS if step < ctx]
            if not smaller:
                break
            ctx = max(smaller[-1], floor)
    return int(ctx)


def launch_config(entry: dict[str, Any], model: Path, projector: Path | None, ctx: int,
                  *, embeddings: bool) -> LaunchConfig:
    total_gb, _available, _headroom = _memory_gb()
    light = _tier(str(entry["id"])) == "light"
    share, cap = (0.10, 1024) if light else (0.15, 4096)
    cache = int(min(cap, total_gb * 1024 * share)) if total_gb else cap // 4
    if embeddings:
        cache = 0
    # The engine stops a cancelled prompt read only between batches, so a batch larger
    # than the 512-token micro-batch the GPU computes in only makes a pre-empted
    # background read hold the engine longer. Measured on an M5 (neo-tests evidence
    # native-p3-checkpoint): no slower to read prompts of 1k-8k tokens than 2048, and the
    # longest wait behind a pre-empted read fell from 2.4 s to 1.8 s.
    batch = FULL_BATCH
    if light:
        # The same pinned prompt batch the low-end work chose for Ollama on this machine
        # (measured, or 128 on a CPU): a small batch is what keeps Stop quick.
        from app.services import performance
        from app.services.llm_registry.engines import NATIVE_ENGINE_KEY

        try:
            pinned = performance.pinned_num_batch(NATIVE_ENGINE_KEY, str(entry["id"]), "native")
        except Exception:  # noqa: BLE001
            pinned = None
        batch = int(pinned or LIGHT_BATCH)
    return LaunchConfig(
        model=model, ctx=ctx, batch=batch, ubatch=min(batch, 512), cache_ram_mib=max(0, cache),
        mmproj=projector, embeddings=embeddings,
    )


def acquire(entry: dict[str, Any], needed: int, *, embeddings: bool = False) -> Instance:
    """A ready instance for ``entry`` with at least ``needed`` context where possible."""

    from app.services.local_models import store

    model = store.model_path(entry)
    projector = None if embeddings else store.projector_path(entry)
    sup = supervisor()
    ready = _reusable(sup, entry, model, projector, needed, embeddings, ready_only=True)
    if ready is not None:
        return ready
    # Decided one request at a time. Two requests deciding at once handed one of them an
    # instance that was still starting (its requests were refused: measured in the P3
    # checkpoint benchmark, a turn failed while a long message relaunched the model), or
    # launched a second copy of the model while the first was being replaced.
    with _DECIDING:
        found = _reusable(sup, entry, model, projector, needed, embeddings, ready_only=False)
        if found is not None:
            # Still starting: wait for it, and share its outcome.
            return found if found.state == "ready" else sup.ensure(found.config)
        for instance in sup.running():
            if instance.active == 0 and instance.config.embeddings == embeddings:
                sup.stop(instance, reason="replaced")
        ctx = plan_context(entry, needed, file_bytes=int(entry["file"]["size"]))
        return sup.ensure(launch_config(entry, model, projector, ctx, embeddings=embeddings))


def _reusable(sup, entry: dict[str, Any], model: Path, projector: Path | None, needed: int,
              embeddings: bool, *, ready_only: bool) -> Instance | None:
    """A running instance of this model that can serve the request as it is, if any."""

    mine = [i for i in sup.running() if i.config.model == model
            and i.config.embeddings == embeddings and i.config.mmproj == projector
            and (i.state == "ready" or not ready_only)]
    mine.sort(key=lambda i: i.config.ctx, reverse=True)
    for instance in mine:
        if instance.config.ctx >= needed or instance.config.ctx >= int(
            entry.get("context_length") or 0
        ) > 0:
            return instance
    # Grow later, when idle; never pull a model from under a request.
    return next((i for i in mine if i.active > 0), None)


def loaded(model_id: str) -> dict[str, Any] | None:
    """``{"context_length", "size", "size_vram"}`` for a running model, like Ollama's."""

    from app.services.local_models import store
    from app.services.native_runtime import supervisor as supervisor_module

    current = supervisor_module._SUPERVISOR
    entry = store.get(model_id)
    if current is None or entry is None:
        return None
    model = store.model_path(entry)
    for instance in current.running():
        if instance.config.model == model and instance.state == "ready":
            size = int(entry["file"]["size"])
            return {"context_length": instance.config.ctx, "size": size,
                    "size_vram": size if placement() == "gpu" else 0}
    return None


def loaded_names() -> list[str]:
    from app.services.local_models import store
    from app.services.native_runtime import supervisor as supervisor_module

    current = supervisor_module._SUPERVISOR
    if current is None:
        return []
    paths = {store.model_path(entry): entry["id"] for entry in store.list_models()}
    return [paths[i.config.model] for i in current.running() if i.config.model in paths]
