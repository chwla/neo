"""The optional speed check: how fast a model runs on this computer, and where.

Nothing needs it and nothing starts it but the person. It loads the chosen model on each
setup this computer has (processor, GPU), reads about 512 tokens and writes 64, and keeps
the figures beside Neo's other measurements. Its one effect is on built-in Intel and AMD
graphics, which Neo leaves alone unless they prove at least 10% faster (``devices``).

A result belongs to the computer, the engine build and the model file it was measured
with. A change to any of them leaves it unused, and the status says it is out of date.

It runs as background work: a message sent meanwhile stops it, and it can be run again.
Neo's own preparations do not stop it: it lets one that is under way finish first.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from app.services.native_runtime import devices
from app.services.native_runtime.launch import HOST, LaunchConfig
from app.services.native_runtime.supervisor import EngineError, Instance, Supervisor, supervisor

_LOG = logging.getLogger("neo.native_runtime.calibration")

READ_TOKENS = 512
WRITE_TOKENS = 64
CONTEXT = 2048
#: A different device must be this much faster to be worth choosing.
MIN_GAIN = 1.10
REQUEST_TIMEOUT = 180.0
#: How long it waits for what the engine is already doing.
WAIT_SECONDS = 180.0
_WORDS = "river copper window orchard violin marble lantern harbour saddle pepper".split()


class CalibrationError(RuntimeError):
    """The message is for the person."""


def _machine_and_engine() -> str:
    from app.services import performance
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY

    gpus = ",".join(f"{gpu.backend}:{gpu.description}" for gpu in devices.found())
    return "|".join((performance._machine_fingerprint(), gpus,
                     performance._engine_version(NATIVE_ENGINE_KEY)))


def _sha256(model_id: str | None) -> str:
    from app.services.local_models import store

    try:
        entry = store.get(model_id) if model_id else None
    except store.StoreError:
        entry = None
    return str(((entry or {}).get("file") or {}).get("sha256") or "")


def results() -> list[dict[str, Any]]:
    """Every stored result, newest first, each with ``stale``."""

    from app.services import performance

    here = _machine_and_engine()
    stored = performance.calibrations()
    found = [
        {**{k: v for k, v in item.items() if k not in {"basis", "sha256"}},
         "stale": item.get("basis") != here or item.get("sha256") != _sha256(item.get("model"))}
        for item in stored
    ]
    return sorted(found, key=lambda item: item.get("at") or 0, reverse=True)


def preferred_device(model_id: str | None) -> str | None:
    """The device measured faster here: for this model, else for the last one checked."""

    current = [item for item in results() if not item["stale"]]
    own = [item for item in current if item.get("model") == model_id]
    return str((own or current)[0].get("device") or "") or None if own or current else None


def _ask(instance: Instance, words: int, write: int, cancel: Any) -> dict[str, Any]:
    from app.services.llm import _timing_metrics

    text = " ".join(_WORDS[(i * 7 + i // 10) % len(_WORDS)] for i in range(words))
    connection = http.client.HTTPConnection(HOST, instance.port, timeout=REQUEST_TIMEOUT)
    try:
        connection.connect()
        cancel.attach(connection.sock)
        connection.request(
            "POST", "/v1/chat/completions",
            body=json.dumps({
                "messages": [{"role": "user", "content": text}], "max_tokens": write,
                "temperature": 0, "ignore_eos": True, "cache_prompt": False, "stream": False,
            }).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {instance.key}"},
        )
        response = connection.getresponse()
        payload = json.loads(response.read(1_000_000) or b"{}")
        if response.status >= 400:
            raise OSError(f"status {response.status}")
        usage = payload.get("usage") or {}
        return {"completion_tokens": usage.get("completion_tokens"),
                "prompt_tokens": usage.get("prompt_tokens"),
                **_timing_metrics(payload.get("timings"))}
    finally:
        cancel.detach(connection.sock)
        connection.close()


def _measure(entry: dict[str, Any], device: str, cancel: Any) -> dict[str, Any]:
    """One setup's figures, on an engine of its own that is gone afterwards."""

    from app.services.local_models import store

    own = Supervisor()
    trained = int(entry.get("context_length") or CONTEXT)
    try:
        instance = own.begin(LaunchConfig(
            model=store.model_path(entry), ctx=min(CONTEXT, trained), cache_ram_mib=0,
            device=device, parts=store.part_paths(entry),
        ))
        while not instance.settled.wait(0.1):
            if cancel.cancelled:
                break
        cancel.raise_if_cancelled()
        if instance.error is not None:
            raise instance.error
        _ask(instance, 8, 4, cancel)  # the first request also prepares the GPU's programs
        usage = _ask(instance, READ_TOKENS, WRITE_TOKENS, cancel)
        read_ms, write_ms = usage.get("prefill_ms") or 0, usage.get("decode_ms") or 0
        if not read_ms or not write_ms:
            raise EngineError("no_timings", "The engine reported no timings.")
        return {
            "device": device,
            "load_seconds": instance.ready_seconds,
            "read_tokens_per_second": round(
                1000 * int(usage.get("prefill_tokens") or 0) / read_ms, 1),
            "write_tokens_per_second": round(
                1000 * int(usage.get("completion_tokens") or 0) / write_ms, 1),
            "seconds": round((read_ms + write_ms) / 1000, 3),
            "usage": usage,
        }
    except (EngineError, OSError, http.client.HTTPException, ValueError) as exc:
        cancel.raise_if_cancelled()
        _LOG.info("speed_check_setup_failed device=%s error=%s", device, exc)
        return {"device": device, "error": "This setup did not work here."}
    finally:
        own.stop_all("speed check finished")


def _clear_the_engine() -> None:
    """Unload idle models, so nothing else shares the memory and processor measured."""

    sup = supervisor()
    with sup.lock:
        idle = [i for i in sup.running() if Supervisor.idle(i)]
        if len(idle) != len(sup.running()):
            raise CalibrationError("A model is answering right now. Try again when it is done.")
        for instance in idle:
            instance.retiring = True
    for instance in idle:
        sup.stop(instance, reason="speed check")


def run(
    model_id: str, progress=None, abandoned: Callable[[], bool] | None = None
) -> dict[str, Any]:
    from app.services import performance
    from app.services.llm_registry.engines import NATIVE_ENGINE_KEY
    from app.services.local_models import store
    from app.services.provider_runtime import scheduler

    entry = store.get(model_id)
    if entry is None or entry.get("kind") == "embedding":
        raise CalibrationError("Choose a chat model from Neo's model store.")
    setups = ["cpu"] + (["gpu"] if devices.found() or devices.apple_silicon() else [])
    measured: list[dict[str, Any]] = []
    with scheduler.background(
        NATIVE_ENGINE_KEY, kind="speed_check", defer=True, wait_seconds=WAIT_SECONDS,
        should_abort=abandoned, priority=scheduler.PRIORITY_PREPARE_TURN,
    ) as token:
        if progress is not None:
            progress(token, "", 0, len(setups))
        _clear_the_engine()
        for index, device in enumerate(setups):
            if progress is not None:
                progress(token, device, index, len(setups))
            measured.append(_measure(entry, device, token))
        token.raise_if_cancelled()
    working = {item["device"]: item for item in measured if "error" not in item}
    if not working:
        raise CalibrationError("The speed check could not run this model on this computer.")
    cpu, gpu = working.get("cpu"), working.get("gpu")
    faster = gpu is not None and (cpu is None or cpu["seconds"] >= MIN_GAIN * gpu["seconds"])
    chosen = "gpu" if faster else "cpu" if cpu is not None else "gpu"
    usage = working[chosen]["usage"]
    result = {
        "model": model_id, "at": time.time(), "device": chosen,
        "setups": [{k: v for k, v in item.items() if k != "usage"} for item in measured],
    }
    performance.save_calibration(
        {**result, "basis": _machine_and_engine(), "sha256": _sha256(model_id)}
    )
    if devices.choose(model_id)[0] == chosen:
        performance.record_sample(NATIVE_ENGINE_KEY, model_id, usage)
    return result


class CalibrationJob:
    """One speed check at a time, in the background."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._token: Any = None
        self._state: dict[str, Any] = {"state": "idle"}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def start(self, model_id: str) -> dict[str, Any]:
        import contextvars

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("A speed check is already running.")
            self._token = None
            self._state = {"state": "running", "model": model_id, "setup": "", "done": 0,
                           "total": 0, "started_at": time.time()}
            context = contextvars.copy_context()
            self._thread = threading.Thread(
                target=lambda: context.run(self._run, model_id), daemon=True,
                name="native-speed-check",
            )
            self._thread.start()
            return dict(self._state)

    def cancel(self) -> bool:
        with self._lock:
            token = self._token
            running = self._thread is not None and self._thread.is_alive()
            if running:
                self._state["cancelling"] = True
        if token is not None:
            token.cancel()
        return running

    def _progress(self, token: Any, setup: str, done: int, total: int) -> None:
        with self._lock:
            self._token = token
            self._state.update(setup=setup, done=done, total=total)
            cancelling = bool(self._state.get("cancelling"))
        if cancelling:
            token.cancel()
            token.raise_if_cancelled()

    def _run(self, model_id: str) -> None:
        from app.services.provider_runtime.scheduler import Preempted

        try:
            result = run(
                model_id, self._progress, lambda: bool(self.snapshot().get("cancelling"))
            )
            outcome = {"state": "done", "result": result}
        except Preempted:
            asked = bool(self.snapshot().get("cancelling"))
            outcome = {"state": "cancelled"} if asked else {
                "state": "interrupted",
                "error": "Stopped because a model was needed for something else. Run it again "
                         "when nothing is waiting.",
            }
        except CalibrationError as exc:
            outcome = {"state": "failed", "error": str(exc)}
        except Exception:  # noqa: BLE001 - reported to the person, never raised into a thread
            _LOG.exception("speed_check_failed")
            outcome = {"state": "failed", "error": "The speed check failed. Try again."}
        with self._lock:
            self._state.pop("cancelling", None)
            self._state.update(outcome, finished_at=time.time())


CALIBRATION_JOB = CalibrationJob()
