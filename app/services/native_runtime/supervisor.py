"""Start, watch and stop the engine processes this Neo owns.

An instance is one ``llama-server`` serving one model with one configuration. Each
launch:

* re-checks every file of the engine against ``install.json`` and refuses a changed
  one (the developer override is reported as unverified instead);
* gets a fresh 256-bit key in an owner-only file under this Neo's data root, a free
  loopback port, a clean environment and its own temporary folder;
* runs confined by the platform sandbox where there is one (``sandbox.py``), and
  records the protection it really got: Seatbelt wraps the command, the lifeline applies
  Landlock and reports it, and on Windows the engine's token is lowered while it is
  still suspended and read back;
* is tied to Neo's life: on POSIX through the lifeline (``lifeline.py``), which stops
  the engine when Neo's end of a pipe closes, however Neo exits; on Windows through a
  job object the system closes with Neo.

A record of every launch (pid, start time, executable) is kept next to its key. At
startup ``reap_orphans`` stops only processes whose three values still match a record:
a pid the system has since given to another program is left alone.

The engine's own output stays in memory (the last lines, with the key redacted); it is
never written to disk.
"""

from __future__ import annotations

import contextlib
import contextvars
import http.client
import json
import logging
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.core.paths import IS_WINDOWS, fsync_file, install_root, remove_tree, rename_durably
from app.services.native_runtime import (
    integrity,
    procinfo,
    sandbox,
    saved_prompt,
    shader_cache,
)
from app.services.native_runtime.installer import active_runtime, clean_env
from app.services.native_runtime.launch import HOST, LaunchConfig, server_args
from app.services.native_runtime.paths import ensure_private_dir, instances_dir, native_home

_LOG = logging.getLogger(__name__)

LIFELINE = Path(__file__).with_name("lifeline.py")
RECORD = "instance.json"
KEY_FILE = "key"
#: The Landlock rules the lifeline applies, and its report of what it applied.
RULES_FILE = "confine.json"
SANDBOX_REPORT = "sandbox.json"
#: Ports never used, whatever the system offers: other services Neo knows about.
_RESERVED_PORTS = frozenset({8000, 8080, 6333, 11434})
_PORT_ATTEMPTS = 5
_GRACE_SECONDS = 5.0
#: Longest wait between readiness checks while the engine loads.
_READY_POLL_MAX = 0.1
_LOG_LINES = 200
#: The slowest disk the load timeout allows for (an old hard drive). The timeout only
#: ends a load that hangs, so it is generous.
_ASSUMED_BYTES_PER_SECOND = 40 * 1024 * 1024
_BASE_READY_SECONDS = 30.0
_IDLE_CHECK_SECONDS = 30.0
_BIND_FAILURE = re.compile(r"couldn't bind|address already in use", re.IGNORECASE)
#: What llama.cpp's backends print when memory runs out (CPU, Metal, Vulkan, CUDA).
_MEMORY_FAILURE = re.compile(
    r"out of memory|outof(?:device|host)memory|insufficient memory"
    r"|(?:failed|unable) to allocate|cannot allocate|not enough memory|bad_alloc",
    re.IGNORECASE,
)
#: Exits that mean the system ended the engine for using too much memory: SIGKILL (as the
#: lifeline reports it, and raw), and Windows' no-memory and commit-limit codes.
_MEMORY_EXITS = frozenset({137, -9, 0xC0000017, 0xC000012D})


class EngineError(RuntimeError):
    """The engine could not serve; ``category`` says why, ``detail`` is for logs."""

    def __init__(self, category: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.category = category
        self.detail = detail


def keep_alive_seconds(raw: str | None = None) -> float | None:
    """The time an idle model stays loaded, in seconds: ``None`` keeps it for good.

    Same forms as Ollama's ``keep_alive``: ``"30m"``, ``"1h"``, ``"90s"``, a bare
    number of seconds; a negative value means never stop, ``0`` stop once idle.
    """

    if raw is None:
        from app.services.local_models import preferences

        raw = preferences.engine_option("keep_alive")["value"]
    text = str(raw).strip().lower()
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(ms|s|m|h)?", text)
    if not match:
        return 30 * 60.0
    value = float(match.group(1))
    if value < 0:
        return None
    scale = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, None: 1}[match.group(2)]
    return value * scale


def _redact(line: str, key: str) -> str:
    return line.replace(key, "[key]") if key else line


@dataclass
class Instance:
    id: str
    config: LaunchConfig
    port: int
    key: str
    folder: Path
    server: Path
    protection: sandbox.Protection
    runtime_build: str | None
    verified: bool
    process: subprocess.Popen | None = None
    tree: object | None = None  # ProcessTree on Windows
    error: EngineError | None = None
    engine: procinfo.Identity | None = None
    state: str = "starting"  # starting | ready | stopping | stopped | failed
    started_at: float = field(default_factory=time.time)
    ready_seconds: float | None = None
    last_used: float = field(default_factory=time.monotonic)
    active: int = 0
    #: Whether a request has already reported this launch as its load time.
    load_reported: bool = False
    exit_code: int | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=_LOG_LINES))
    #: Set once the launch has finished, ready or failed: what concurrent callers wait on.
    settled: threading.Event = field(default_factory=threading.Event)
    exited_event: threading.Event = field(default_factory=threading.Event)
    #: Why this instance was told to stop; a launch still under way gives up.
    abort_reason: str | None = None
    #: Chosen to be replaced or evicted: serves what it already has, takes nothing new.
    retiring: bool = False
    #: Requests waiting for this launch to finish. They are served before it can go.
    waiting: int = 0
    #: Started for background work, and not yet used by anyone waiting for an answer.
    background: bool = False
    #: Expected memory in bytes, until it can be measured.
    estimate: int = 0
    #: Measured memory in bytes: ``{"resident", "private"}``.
    memory: dict | None = None
    #: macOS: what the computer kept locked in memory just before this launch.
    locked_before: int | None = None
    #: (when, context needed) of recent requests, to tell whether it is larger than used.
    needs: deque = field(default_factory=lambda: deque(maxlen=64))
    #: macOS: where the engine finds GPU programs compiled ahead of time (``shader_cache``).
    shader_env: dict = field(default_factory=dict)
    #: macOS: which of the build's folders of GPU programs this instance holds.
    shader_slot: int | None = None
    #: What this engine's saved start of a new chat holds (``saved_prompt``), if anything.
    saved_prompt: str | None = None
    #: Whether this launch has already saved one.
    prompt_kept: bool = False
    #: Whether this instance's failure has already moved its model down the ladder.
    failure_noted: bool = False
    #: POSIX: process group of the lifeline (its pid), which the engine it starts joins.
    lifeline_group: int | None = None

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.port}/v1"

    @property
    def alive(self) -> bool:
        return self.state in {"starting", "ready"} and not self.exited_event.is_set()

    def log_tail(self, lines: int = 20) -> str:
        return "\n".join(list(self.log)[-lines:])

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "model": self.config.model.name,
            "ctx": self.config.ctx,
            "device": self.config.device,
            "kv_type": self.config.kv_type,
            "batch": self.config.batch,
            "ubatch": self.config.ubatch,
            "cache_ram_mib": self.config.cache_ram_mib,
            "mmproj": self.config.mmproj.name if self.config.mmproj else None,
            "embeddings": self.config.embeddings,
            "state": self.state,
            "pid": self.engine.pid if self.engine else None,
            "runtime_build": self.runtime_build,
            "verified": self.verified,
            "ready_seconds": self.ready_seconds,
            "idle_seconds": round(time.monotonic() - self.last_used, 1) if self.active == 0 else 0,
            "active_requests": self.active,
            "waiting_requests": self.waiting,
            "retiring": self.retiring,
            "memory": self.memory,
            "exit_code": self.exit_code,
            "protection": self.protection.as_dict(),
        }


def _free_port(avoid: set[int]) -> int:
    for _ in range(50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((HOST, 0))
            port = probe.getsockname()[1]
        if port not in avoid:
            return port
    raise EngineError("start_failed", "No free local port was found for the engine.")


def _avoided_ports() -> set[int]:
    from app.services.isolation.network import sensitive_ports

    try:
        return set(_RESERVED_PORTS) | set(sensitive_ports())
    except Exception:  # noqa: BLE001 - settings unavailable must not block a launch
        return set(_RESERVED_PORTS)


def _write_key(path: Path, key: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, key.encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    if IS_WINDOWS:
        from app.core.paths import restrict_to_owner

        restrict_to_owner(path)


def _write_private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def _write_record(folder: Path, data: dict) -> None:
    temporary = folder / f".{RECORD}.{uuid.uuid4().hex}"
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if not IS_WINDOWS:
        os.chmod(temporary, 0o600)
    fsync_file(temporary)
    rename_durably(temporary, folder / RECORD, replace=True)


def _health(port: int, timeout: float = 2.0) -> int | None:
    """``/health``'s status code (503 while loading, 200 when ready), or None."""

    connection = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _kill_identity(record: dict, grace: float = _GRACE_SECONDS) -> bool:
    """Stop the process a record names, only while its identity still matches."""

    if not procinfo.matches(record):
        return False
    pid = int(record["pid"])
    if IS_WINDOWS:
        subprocess.run(  # noqa: S603 - fixed argv
            ["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False
        )
        return True
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not procinfo.matches(record):
            return True
        time.sleep(0.1)
    if procinfo.matches(record):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)
    return True


class Supervisor:
    def __init__(self) -> None:
        #: Guards every instance's bookkeeping; the memory manager decides under it.
        self.lock = threading.RLock()
        self._instances: dict[str, Instance] = {}
        self._idle_thread: threading.Thread | None = None
        self._closed = threading.Event()
        self._final = False

    # -- public -------------------------------------------------------------------

    def begin(
        self,
        config: LaunchConfig,
        *,
        before: Callable[[Instance], None] | None = None,
        background: bool = False,
        estimate: int = 0,
    ) -> Instance:
        """Start a launch on its own thread and return at once; ``settled`` says it ended.

        ``before`` runs first on that thread (making room). Nobody's request owns the
        launch, so stopping a request never throws away a model that is half loaded.
        """

        with self.lock:
            if self._final:
                raise EngineError("stopping", "Neo is shutting down.")
            instance = Instance(
                id=uuid.uuid4().hex[:12], config=config, port=0, key=secrets.token_urlsafe(32),
                folder=instances_dir(), server=Path(), protection=sandbox.protection(),
                runtime_build=None, verified=False, background=background, estimate=estimate,
            )
            instance.folder = instances_dir() / instance.id
            self._instances[instance.id] = instance
        context = contextvars.copy_context()
        threading.Thread(
            target=lambda: context.run(self._run_launch, instance, before),
            daemon=True, name=f"native-launch-{instance.id}",
        ).start()
        return instance

    def ensure(self, config: LaunchConfig) -> Instance:
        """A ready instance for exactly ``config``: the running one, or a new one."""

        while True:
            with self.lock:
                instance = next(
                    (i for i in self._instances.values()
                     if i.config == config and not i.retiring
                     and (i.alive or not i.settled.is_set())),
                    None,
                ) or self.begin(config)
            instance.settled.wait()
            if instance.error is not None:
                raise instance.error
            if instance.state == "ready" and instance.alive:
                instance.last_used = time.monotonic()
                return instance

    def _run_launch(
        self, instance: Instance, before: Callable[[Instance], None] | None
    ) -> None:
        try:
            if before is not None:
                before(instance)
            self._check_abort(instance)
            self._prepare(instance)
            self._launch(instance)
        except EngineError as exc:
            instance.error = exc
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting requests
            _LOG.exception("native_launch_failed id=%s", instance.id)
            instance.error = EngineError(
                "start_failed", "The engine could not be started.", repr(exc)
            )
        finally:
            with self.lock:
                if instance.error is not None:
                    instance.state = "stopped" if instance.abort_reason else "failed"
                if not instance.alive:
                    self._instances.pop(instance.id, None)
                instance.settled.set()

    @staticmethod
    def _check_abort(instance: Instance) -> None:
        if instance.abort_reason:
            raise EngineError("stopped", f"The launch was stopped: {instance.abort_reason}.")

    def take(self, instance: Instance) -> None:
        """Count a request in flight, so nothing stops the instance under it."""

        with self.lock:
            instance.active += 1
            instance.last_used = time.monotonic()

    def release(self, instance: Instance) -> None:
        with self.lock:
            instance.active = max(0, instance.active - 1)
            instance.last_used = time.monotonic()

    @contextlib.contextmanager
    def lease(self, instance: Instance) -> Iterator[Instance]:
        self.take(instance)
        try:
            yield instance
        finally:
            self.release(instance)

    def running(self) -> list[Instance]:
        with self.lock:
            return [i for i in self._instances.values() if i.alive]

    def stop(self, instance: Instance, reason: str = "requested") -> None:
        with self.lock:
            instance.retiring = True
            instance.abort_reason = instance.abort_reason or reason
            if instance.state in {"starting", "ready"}:
                instance.state = "stopping"
        _LOG.info("native_instance_stop id=%s reason=%s", instance.id, reason)
        self._terminate(instance)
        # A launch under way sees the reason and ends itself, process and files included.
        settled = instance.settled.wait(timeout=_GRACE_SECONDS + 5)
        if instance.process is not None:
            instance.exited_event.wait(timeout=_GRACE_SECONDS + 5)
        if settled:
            self._cleanup_files(instance)
        with self.lock:
            self._instances.pop(instance.id, None)

    def stop_all(self, reason: str = "shutdown", *, final: bool = False) -> None:
        """Stop every instance; ``final`` also refuses any launch after this."""

        with self.lock:
            self._final = self._final or final
        self._closed.set()
        with self.lock:
            instances = list(self._instances.values())
        threads = [threading.Thread(target=self.stop, args=(i, reason), daemon=True)
                   for i in instances]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=_GRACE_SECONDS + 10)

    def status(self) -> list[dict]:
        with self.lock:
            instances = list(self._instances.values())
        for instance in instances:
            self.measure(instance)
        with self.lock:
            return [i.as_dict() for i in instances]

    def measure(self, instance: Instance) -> dict | None:
        """Read the memory an instance holds now; keeps the last reading if it cannot."""

        if instance.engine is not None and instance.alive:
            reading = procinfo.memory(instance.engine.pid)
            if reading is not None:
                instance.memory = reading
        return instance.memory

    # -- launch -------------------------------------------------------------------

    def _prepare(self, instance: Instance) -> None:
        """Check the engine and the model files, and make the instance's folder."""

        runtime = active_runtime()
        if runtime is None:
            raise EngineError("not_installed", "The built-in engine is not installed yet.")
        if runtime.install_id and not runtime.verified:
            raise EngineError(
                "unverified",
                "The built-in engine's files changed since they were installed, so Neo will "
                "not run them. Reinstall the engine from Settings.",
                runtime.reason,
            )
        if not runtime.server.is_file():
            raise EngineError(
                "not_installed", "The built-in engine is missing.", str(runtime.server)
            )
        for path in instance.config.readable_files():
            if not path.is_file():
                raise EngineError("model_missing", f"The model file {path.name} is missing.")
        instance.server = runtime.server
        instance.runtime_build, instance.verified = runtime.build, runtime.verified
        # Also for a model on the processor: the engine starts Metal whatever it will use.
        # A folder no other running or starting engine holds: a second engine on the same
        # folder compiles everything again (``shader_cache``).
        with self.lock:
            held = {
                other.shader_slot for other in self._instances.values()
                if other is not instance and (other.alive or not other.settled.is_set())
            }
            # Held while it is filled, so a launch alongside picks the other one.
            instance.shader_slot = next(
                (slot for slot in range(shader_cache.SLOTS) if slot not in held), 0
            )
        env, used = shader_cache.ensure_with_slot(
            runtime.server, runtime.install_id, verified=runtime.verified,
            slot=instance.shader_slot,
        )
        with self.lock:
            # The folder it really uses (slot 0 when its own could not be filled), or none.
            instance.shader_env, instance.shader_slot = env, used
        ensure_private_dir(instances_dir())
        ensure_private_dir(instance.folder)
        ensure_private_dir(instance.folder / "tmp")
        if saved_prompt.enabled(instance.config):
            ensure_private_dir(saved_prompt.folder(instance))
        if IS_WINDOWS and sandbox.protection().sandbox == "low-integrity":
            try:
                # Its one writable folder: everything else stays above its level.
                integrity.label_low(instance.folder / "tmp")
                if saved_prompt.enabled(instance.config):
                    integrity.label_low(saved_prompt.folder(instance))
            except OSError as exc:
                _LOG.warning("native_low_label_failed error=%s", exc)

    def _launch(self, instance: Instance) -> None:
        server = instance.server
        key_file = instance.folder / KEY_FILE
        _write_key(key_file, instance.key)
        avoid = _avoided_ports()
        deadline_extra = sum(p.stat().st_size for p in instance.config.readable_files())
        ready_timeout = _BASE_READY_SECONDS + deadline_extra / _ASSUMED_BYTES_PER_SECOND
        last_error: EngineError | None = None
        for _attempt in range(_PORT_ATTEMPTS):
            instance.port = _free_port(avoid)
            avoid.add(instance.port)
            try:
                self._check_abort(instance)
                self._spawn(instance, server, key_file)
                self._check_abort(instance)
                self._wait_ready(instance, ready_timeout)
                self._ensure_idle_thread()
                return
            except EngineError as exc:
                last_error = exc
                if exc.category != "port_in_use":
                    break
                instance.exited_event.wait(timeout=_GRACE_SECONDS)
                instance.exited_event.clear()
                instance.log.clear()
                with self.lock:
                    if not instance.abort_reason:
                        instance.state = "starting"
        self._terminate(instance)
        if instance.process is not None:
            instance.exited_event.wait(timeout=_GRACE_SECONDS + 5)
        self._cleanup_files(instance)
        self._check_abort(instance)
        assert last_error is not None
        raise last_error

    def _spawn(self, instance: Instance, server: Path, key_file: Path) -> None:
        prompts = saved_prompt.folder(instance) if saved_prompt.enabled(instance.config) else None
        argv = [str(server), *server_args(
            instance.config, port=instance.port, key_file=key_file, prompts=prompts,
        )]
        confinement = sandbox.Confinement(
            readable_files=(*instance.config.readable_files(), key_file),
            runtime_dir=server.parent,
            writable_dir=instance.folder / "tmp",
            denied_trees=_denied_trees(),
            port=instance.port,
        )
        argv, instance.protection = sandbox.wrap(argv, confinement)
        env = {**clean_env(instance.folder / "tmp"), **instance.shader_env}
        cwd = str(instance.folder / "tmp")
        instance.locked_before = procinfo.locked_memory()
        started = time.monotonic()
        if IS_WINDOWS:
            engine_pid = self._spawn_windows(instance, argv, env, cwd)
            self._watch(instance, started)
        else:
            pid_file = instance.folder / "engine.pid"
            report_file = instance.folder / SANDBOX_REPORT
            for stale in (pid_file, report_file):
                with contextlib.suppress(FileNotFoundError):
                    stale.unlink()
            lifeline = [sys.executable, "-I", str(LIFELINE), "--pid-file", str(pid_file)]
            if instance.protection.sandbox == "landlock":
                rules_file = instance.folder / RULES_FILE
                _write_private(rules_file, json.dumps(sandbox.landlock_rules(confinement)))
                lifeline += ["--confine", str(rules_file), "--status-file", str(report_file)]
            instance.process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [*lifeline, "--", *argv],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, cwd=cwd, start_new_session=True, close_fds=True,
            )
            instance.lifeline_group = instance.process.pid
            self._watch(instance, started)
            engine_pid = self._read_pid(instance, pid_file)
            if instance.protection.sandbox == "landlock":
                report = None
                with contextlib.suppress(OSError, ValueError):
                    report = json.loads(report_file.read_text(encoding="utf-8"))
                instance.protection = sandbox.from_report(report)
        if instance.protection.level == "basic" and sandbox.protection().sandbox:
            _LOG.warning("native_sandbox_not_applied id=%s reason=%s", instance.id,
                         instance.protection.reason)
        engine = procinfo.identity(engine_pid)
        if engine is not None:
            # The start time survives sandbox-exec's exec; the executable becomes the server.
            engine = procinfo.Identity(engine.pid, engine.start, os.path.realpath(server))
        instance.engine = engine
        _write_record(instance.folder, {
            "id": instance.id,
            "engine": engine.as_dict() if engine else {"pid": engine_pid},
            "port": instance.port,
            "config": instance.config.key(),
            "created": time.time(),
        })
        instance.started_at = time.time()

    def _spawn_windows(self, instance: Instance, argv: list[str], env: dict, cwd: str) -> int:
        """Start the engine in its job object, at low integrity when that is expected.

        Its token is lowered while it is suspended, before any of its code runs. Should
        Windows refuse, it starts again with the baseline protections, and says why.
        """

        from app.core.processes import ProcessTree

        def start(before_resume=None) -> ProcessTree:
            return ProcessTree(
                argv, before_resume=before_resume, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )

        expected = instance.protection
        if expected.sandbox == "low-integrity":
            try:
                tree = start(integrity.lower)
                instance.protection = sandbox.windows_obtained(tree.process.pid)
            except OSError as exc:
                tree = start()
                instance.protection = sandbox.Protection(
                    "basic", None, reason=f"the engine could not be started at low integrity: {exc}"
                )
        else:
            tree = start()
        instance.tree = tree
        instance.process = tree.process
        return tree.process.pid

    def _watch(self, instance: Instance, started: float) -> None:
        threading.Thread(target=self._read_output, args=(instance,), daemon=True,
                         name=f"native-log-{instance.id}").start()
        threading.Thread(target=self._watch_exit, args=(instance, started), daemon=True,
                         name=f"native-exit-{instance.id}").start()

    def _confirm_identity(self, instance: Instance) -> None:
        """Record the executable the system now reports for the engine's pid.

        At spawn the record names the server it was told to run; once the engine
        answers, the process is certainly the engine (same pid and start time), and its
        reported executable is what a later ``reap_orphans`` will compare against.
        """

        if instance.engine is None:
            return
        observed = procinfo.identity(instance.engine.pid)
        if observed is None or observed.start != instance.engine.start:
            return
        if observed.exe != instance.engine.exe:
            instance.engine = observed
            record_path = instance.folder / RECORD
            with contextlib.suppress(OSError, ValueError):
                record = json.loads(record_path.read_text(encoding="utf-8"))
                record["engine"] = observed.as_dict()
                _write_record(instance.folder, record)

    def _read_pid(self, instance: Instance, pid_file: Path) -> int:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with contextlib.suppress(FileNotFoundError, ValueError):
                text = pid_file.read_text(encoding="ascii").strip()
                if text:
                    return int(text)
            if instance.exited_event.is_set():
                time.sleep(0.1)  # let the output reader catch up
                raise EngineError("start_failed", "The engine could not be started.",
                                  instance.log_tail())
            time.sleep(0.01)
        raise EngineError("start_failed", "The engine did not start in time.")

    def _read_output(self, instance: Instance) -> None:
        stream = instance.process.stdout if instance.process else None
        if stream is None:
            return
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                instance.log.append(_redact(line, instance.key))
        with contextlib.suppress(OSError):
            stream.close()

    def _watch_exit(self, instance: Instance, started: float) -> None:
        process = instance.process
        if process is None:
            return
        try:
            code = process.wait()
            instance.exit_code = code
            expected = instance.state in {"stopping", "stopped"}
            instance.state = "stopped" if expected else "failed"
            if not expected:
                _LOG.warning(
                    "native_instance_exit id=%s code=%s after=%.1fs", instance.id, code,
                    time.monotonic() - started,
                )
            # The lifeline passes every stop on to the engine, but killed outright (SIGKILL)
            # it cannot: the engine would run on with its model loaded, unknown to Neo,
            # holding its GPU programs. Stop it here, by an identity known for certain.
            self._stop_engine(instance)
            if instance.tree is not None:
                with contextlib.suppress(Exception):
                    instance.tree.close()
        finally:
            # Whatever went wrong above, nobody waiting on this instance may hang.
            instance.exited_event.set()
        # A crash after the launch settled leaves nobody else to tidy up; a failure
        # while loading is tidied (or retried) by the launch itself.
        if not expected and instance.settled.is_set():
            self._cleanup_files(instance)
            with self.lock:
                self._instances.pop(instance.id, None)

    def _wait_ready(self, instance: Instance, timeout: float) -> None:
        started = time.monotonic()
        delay = 0.05
        while True:
            if instance.exited_event.wait(timeout=delay):
                tail = instance.log_tail()
                if _BIND_FAILURE.search(tail):
                    raise EngineError("port_in_use", "The engine's port was taken.", tail)
                self._check_abort(instance)
                raise EngineError(
                    "memory" if ran_out_of_memory(instance) else "load_failed",
                    "The engine stopped while loading the model.",
                    tail,
                )
            self._check_abort(instance)
            status = _health(instance.port)
            if status == 200:
                self._confirm_identity(instance)
                saved_prompt.load(instance)
                instance.ready_seconds = round(time.monotonic() - started, 3)
                with self.lock:
                    self._check_abort(instance)
                    instance.state = "ready"
                    instance.last_used = time.monotonic()
                self.measure(instance)
                _LOG.info(
                    "native_instance_ready id=%s model=%s ctx=%s seconds=%.2f protection=%s",
                    instance.id, instance.config.model.name, instance.config.ctx,
                    instance.ready_seconds, instance.protection.level,
                )
                return
            if time.monotonic() - started > timeout:
                self._terminate(instance)
                instance.exited_event.wait(timeout=_GRACE_SECONDS + 5)
                raise EngineError(
                    "timeout",
                    "The engine took too long to load the model.",
                    instance.log_tail(),
                )
            # A check is one loopback request; polling more slowly only made a quick
            # load look slower (up to half a second late with a 0.5 s ceiling).
            delay = min(delay * 2, _READY_POLL_MAX)

    # -- stopping -----------------------------------------------------------------

    def _terminate(self, instance: Instance) -> None:
        process = instance.process
        if process is None or process.poll() is not None:
            return
        if IS_WINDOWS:
            with contextlib.suppress(Exception):
                instance.tree.kill()
            return
        # Closing Neo's end of the pipe is what the lifeline watches; SIGTERM says the same.
        with contextlib.suppress(OSError):
            if process.stdin:
                process.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=_GRACE_SECONDS + 2)
        except subprocess.TimeoutExpired:
            if instance.engine is not None:
                _kill_identity(instance.engine.as_dict(), grace=0)
            with contextlib.suppress(ProcessLookupError):
                process.kill()

    def _cleanup_files(self, instance: Instance) -> None:
        gone = self._stop_engine(instance)
        if gone is not True:
            # The folder holds the only record reap_orphans can stop the engine by later:
            # never removed while the engine may still run.
            self._keep_record(instance)
            _LOG.warning("native_instance_files_kept id=%s engine=%s", instance.id,
                         "running" if gone is False else "unknown")
            return
        remove_tree(instance.folder, ignore_errors=True)

    # -- engines that outlive their lifeline (POSIX) ------------------------------

    def _engine_identity(self, instance: Instance) -> tuple[str, dict | None]:
        """Who this instance's engine is: ``("known", record)``, ``("none", None)`` when no
        engine of it runs, or ``("unknown", None)`` when one may run but cannot be named.

        Until Neo has recorded the engine, the lifeline's pid file names it; the pid is
        trusted only while that process is in the lifeline's process group, which the
        engine joins and whose id is not reused while any member lives.
        """

        lifeline = instance.process
        group = instance.lifeline_group
        if instance.engine is not None:
            record = instance.engine.as_dict()
            if group is None or procinfo.matches(record):
                return "known", record
            # Same pid and start, another executable: it has exec'd since it was recorded
            # (sandbox-exec into the server, a wrapper script). Still ours while in the group.
            found = procinfo.identity(instance.engine.pid)
            if found is not None and found.start == instance.engine.start and _in_group(
                found.pid, group
            ):
                return "known", found.as_dict()
            return "known", record
        if lifeline is None or group is None:
            return "none", None
        try:
            pid = int((instance.folder / "engine.pid").read_text(encoding="ascii").strip())
        except FileNotFoundError:
            code = lifeline.poll()
            # The pid file is written the moment the engine exists, and a stop asked for
            # before then is carried out once it does (lifeline.py). So a lifeline that ended
            # by itself, or by SIGTERM or SIGINT, without one started no engine; only one
            # killed outright (or still running) may have.
            if code is not None and (code >= 0 or -code in {signal.SIGTERM, signal.SIGINT}):
                return "none", None
            return "unknown", None
        except (OSError, ValueError):
            return "unknown", None
        found = procinfo.identity(pid)
        if found is None or not _in_group(pid, group):
            return "none", None  # gone, or the pid now belongs to someone else
        return "known", found.as_dict()

    def _stop_engine(self, instance: Instance) -> bool | None:
        """Stop this instance's engine if it still runs: True once none runs, False when one
        still does, None when that cannot be told. Never signals an uncertain identity."""

        if IS_WINDOWS:
            return True  # the engine's job object ends with it
        try:
            state, record = self._engine_identity(instance)
            if state != "known":
                return None if state == "unknown" else True
            if not procinfo.matches(record):
                return True
            _LOG.warning("native_engine_outlived_lifeline id=%s pid=%s", instance.id,
                         record["pid"])
            _kill_identity(record)
            deadline = time.monotonic() + 2.0
            while procinfo.matches(record):
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.05)
            return True
        except Exception:  # noqa: BLE001 - reported; the record is kept instead
            _LOG.exception("native_engine_stop_failed id=%s", instance.id)
            return None

    def _keep_record(self, instance: Instance) -> None:
        """Make sure the folder's record names the engine as fully as is known."""

        with contextlib.suppress(Exception):
            state, record = self._engine_identity(instance)
            if state != "known" or not instance.folder.is_dir():
                return
            path = instance.folder / RECORD
            current: dict = {}
            with contextlib.suppress(OSError, ValueError):
                current = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(current, dict):
                current = {}
            if current.get("engine") != record:
                _write_record(instance.folder, {**current, "id": instance.id, "engine": record,
                                                "port": instance.port, "kept": time.time()})

    # -- idle stop ----------------------------------------------------------------

    def _ensure_idle_thread(self) -> None:
        with self.lock:
            if self._idle_thread is not None and self._idle_thread.is_alive():
                return
            self._closed.clear()
            self._idle_thread = threading.Thread(target=self._idle_loop, daemon=True,
                                                 name="native-idle-stop")
            self._idle_thread.start()

    def stop_idle(
        self,
        now: float | None = None,
        limit_for: Callable[[Instance], float | None] | None = None,
    ) -> list[str]:
        """Stop instances unused for longer than their limit; their ids.

        The limit is ``native_keep_alive`` unless ``limit_for`` gives another.
        """

        keep = keep_alive_seconds()
        now = time.monotonic() if now is None else now
        idle: list[Instance] = []
        with self.lock:
            for instance in self._instances.values():
                limit = limit_for(instance) if limit_for is not None else keep
                if limit is not None and self.idle(instance) and now - instance.last_used >= limit:
                    # Under the lock: from here on no request can be given this instance.
                    instance.retiring = True
                    idle.append(instance)
        for instance in idle:
            self.stop(instance, reason="idle")
        return [i.id for i in idle]

    @staticmethod
    def idle(instance: Instance) -> bool:
        return (
            instance.state == "ready" and instance.alive and not instance.retiring
            and instance.active == 0 and instance.waiting == 0
        )

    def _idle_loop(self) -> None:
        from app.services.native_runtime import residency

        while not self._closed.wait(_IDLE_CHECK_SECONDS):
            try:
                residency.trim(self)
            except Exception:  # noqa: BLE001 - the loop must survive one bad pass
                _LOG.exception("native_idle_stop_failed")
            with self.lock:
                if not self._instances:
                    self._idle_thread = None
                    return


def ran_out_of_memory(instance: Instance) -> bool:
    """Whether an engine that ended on its own ended for want of memory."""

    if instance.abort_reason:
        return False
    return instance.exit_code in _MEMORY_EXITS or bool(
        _MEMORY_FAILURE.search(instance.log_tail(_LOG_LINES))
    )


def _denied_trees() -> tuple[Path, ...]:
    from app.services.isolation.roots import data_root

    trees = [data_root(), install_root(), native_home()]
    return tuple(dict.fromkeys(trees))


def _in_group(pid: int, group: int) -> bool:
    try:
        return os.getpgid(pid) == group
    except OSError:
        return False


def _still_running(record: dict, seconds: float = 2.0) -> bool:
    deadline = time.monotonic() + seconds
    while procinfo.matches(record):
        if time.monotonic() > deadline:
            return True
        time.sleep(0.05)
    return False


def reap_orphans() -> dict:
    """Stop engines a previous run of this Neo left behind, then clear their folders.

    Runs at startup while this process holds the data directory's lock, so no live
    Neo owns these records. Only a process whose pid, start time and executable all
    still match its record is stopped; anything else is left running.
    """

    root = instances_dir()
    result = {"stopped": 0, "left_alone": 0, "cleared": 0}
    if not root.is_dir():
        return result
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.is_symlink():
            continue
        record_path = folder / RECORD
        record: dict = {}
        with contextlib.suppress(OSError, ValueError):
            record = json.loads(record_path.read_text(encoding="utf-8"))
        engine = record.get("engine") if isinstance(record, dict) else None
        if isinstance(engine, dict) and engine.get("pid"):
            if _kill_identity(engine):
                result["stopped"] += 1
                _LOG.warning("native_orphan_stopped pid=%s", engine.get("pid"))
                if _still_running(engine):
                    # Signalled and still there: keep its record for the next start.
                    result["kept"] = result.get("kept", 0) + 1
                    _LOG.warning("native_orphan_kept pid=%s", engine.get("pid"))
                    continue
            else:
                result["left_alone"] += 1
        remove_tree(folder, ignore_errors=True)
        result["cleared"] += 1
    return result


_SUPERVISOR: Supervisor | None = None
_SUPERVISOR_LOCK = threading.Lock()


def supervisor() -> Supervisor:
    global _SUPERVISOR
    with _SUPERVISOR_LOCK:
        if _SUPERVISOR is None:
            _SUPERVISOR = Supervisor()
        return _SUPERVISOR


def stop_all() -> None:
    """Stop every instance; used by the server's shutdown hook. Cheap when none run."""

    global _SUPERVISOR
    with _SUPERVISOR_LOCK:
        current, _SUPERVISOR = _SUPERVISOR, None
    if current is not None:
        current.stop_all(final=True)
