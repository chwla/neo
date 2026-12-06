"""Start, watch and stop the engine processes this Neo owns.

An instance is one ``llama-server`` serving one model with one configuration. Each
launch:

* re-checks every file of the engine against ``install.json`` and refuses a changed
  one (the developer override is reported as unverified instead);
* gets a fresh 256-bit key in an owner-only file under this Neo's data root, a free
  loopback port, a clean environment and its own temporary folder;
* runs confined by the platform sandbox where there is one (``sandbox.py``);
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
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import get_base_settings
from app.core.paths import IS_WINDOWS, fsync_file, install_root, remove_tree, rename_durably
from app.services.native_runtime import procinfo, sandbox
from app.services.native_runtime.installer import active_runtime, clean_env
from app.services.native_runtime.launch import HOST, LaunchConfig, server_args
from app.services.native_runtime.paths import ensure_private_dir, instances_dir, native_home

_LOG = logging.getLogger(__name__)

LIFELINE = Path(__file__).with_name("lifeline.py")
RECORD = "instance.json"
KEY_FILE = "key"
#: Ports never used, whatever the system offers: other services Neo knows about.
_RESERVED_PORTS = frozenset({8000, 8080, 6333, 11434})
_PORT_ATTEMPTS = 5
_GRACE_SECONDS = 5.0
#: Longest wait between readiness checks while the engine loads.
_READY_POLL_MAX = 0.1
_LOG_LINES = 200
#: Assumed for the load timeout until a measured disk rate exists (P4).
_ASSUMED_BYTES_PER_SECOND = 100 * 1024 * 1024
_BASE_READY_SECONDS = 30.0
_IDLE_CHECK_SECONDS = 30.0
_BIND_FAILURE = re.compile(r"couldn't bind|address already in use", re.IGNORECASE)


class EngineError(RuntimeError):
    """The engine could not serve; ``category`` says why, ``detail`` is for logs."""

    def __init__(self, category: str, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.category = category
        self.detail = detail


def keep_alive_seconds(raw: str | None = None) -> float | None:
    """``native_keep_alive`` in seconds: ``None`` keeps instances running for good.

    Same forms as Ollama's ``keep_alive``: ``"30m"``, ``"1h"``, ``"90s"``, a bare
    number of seconds; a negative value means never stop, ``0`` stop once idle.
    """

    text = str(get_base_settings().native_keep_alive if raw is None else raw).strip().lower()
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
        self._lock = threading.RLock()
        self._instances: dict[str, Instance] = {}
        self._idle_thread: threading.Thread | None = None
        self._closed = threading.Event()
        self._final = False

    # -- public -------------------------------------------------------------------

    def ensure(self, config: LaunchConfig) -> Instance:
        """A ready instance for ``config``: the running one, or a new one."""

        key = config.key()
        with self._lock:
            if self._final:
                raise EngineError("stopping", "Neo is shutting down.")
            existing = self._instances.get(key)
            if existing is None or not (existing.alive or not existing.settled.is_set()):
                existing = None
                instance = self._prepare(config)
                self._instances[key] = instance
        if existing is not None:
            # Running, or being started by another caller: share its outcome.
            existing.settled.wait()
            if existing.error is not None:
                raise existing.error
            if existing.state == "ready" and existing.alive:
                existing.last_used = time.monotonic()
                return existing
            return self.ensure(config)
        try:
            self._launch(instance)
        except EngineError as exc:
            instance.error = exc
            raise
        except BaseException as exc:
            instance.error = EngineError(
                "start_failed", "The engine could not be started.", repr(exc)
            )
            raise
        finally:
            instance.settled.set()
            if instance.error is not None:
                with self._lock:
                    if self._instances.get(key) is instance:
                        del self._instances[key]
        return instance

    @contextlib.contextmanager
    def lease(self, instance: Instance) -> Iterator[Instance]:
        """Mark a request in flight, so the idle stop leaves the instance alone."""

        with self._lock:
            instance.active += 1
            instance.last_used = time.monotonic()
        try:
            yield instance
        finally:
            with self._lock:
                instance.active = max(0, instance.active - 1)
                instance.last_used = time.monotonic()

    def running(self) -> list[Instance]:
        with self._lock:
            return [i for i in self._instances.values() if i.alive]

    def stop(self, instance: Instance, reason: str = "requested") -> None:
        with self._lock:
            if instance.state in {"stopping", "stopped"}:
                pass
            else:
                instance.state = "stopping"
        _LOG.info("native_instance_stop id=%s reason=%s", instance.id, reason)
        self._terminate(instance)
        instance.exited_event.wait(timeout=_GRACE_SECONDS + 5)
        if instance.settled.is_set():
            self._cleanup_files(instance)
        with self._lock:
            if self._instances.get(instance.config.key()) is instance:
                del self._instances[instance.config.key()]

    def stop_all(self, reason: str = "shutdown", *, final: bool = False) -> None:
        """Stop every instance; ``final`` also refuses any launch after this."""

        with self._lock:
            self._final = self._final or final
        self._closed.set()
        with self._lock:
            instances = list(self._instances.values())
        threads = [threading.Thread(target=self.stop, args=(i, reason), daemon=True)
                   for i in instances]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=_GRACE_SECONDS + 10)

    def status(self) -> list[dict]:
        with self._lock:
            return [i.as_dict() for i in self._instances.values()]

    # -- launch -------------------------------------------------------------------

    def _prepare(self, config: LaunchConfig) -> Instance:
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
        for path in config.readable_files():
            if not path.is_file():
                raise EngineError("model_missing", f"The model file {path.name} is missing.")
        instance_id = uuid.uuid4().hex[:12]
        folder = ensure_private_dir(instances_dir()) / instance_id
        ensure_private_dir(folder)
        ensure_private_dir(folder / "tmp")
        return Instance(
            id=instance_id,
            config=config,
            port=0,
            key=secrets.token_urlsafe(32),
            folder=folder,
            server=runtime.server,
            protection=sandbox.protection(),
            runtime_build=runtime.build,
            verified=runtime.verified,
        )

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
                self._spawn(instance, server, key_file)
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
                instance.state = "starting"
        self._terminate(instance)
        instance.exited_event.wait(timeout=_GRACE_SECONDS + 5)
        self._cleanup_files(instance)
        assert last_error is not None
        raise last_error

    def _spawn(self, instance: Instance, server: Path, key_file: Path) -> None:
        argv = [str(server), *server_args(instance.config, port=instance.port, key_file=key_file)]
        confinement = sandbox.Confinement(
            readable_files=(*instance.config.readable_files(), key_file),
            runtime_dir=server.parent,
            writable_dir=instance.folder / "tmp",
            denied_trees=_denied_trees(),
        )
        argv, instance.protection = sandbox.wrap(argv, confinement)
        env = clean_env(instance.folder / "tmp")
        cwd = str(instance.folder / "tmp")
        started = time.monotonic()
        if IS_WINDOWS:
            from app.core.processes import ProcessTree

            tree = ProcessTree(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, cwd=cwd, creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            instance.tree = tree
            instance.process = tree.process
            engine_pid = tree.process.pid
        else:
            pid_file = instance.folder / "engine.pid"
            with contextlib.suppress(FileNotFoundError):
                pid_file.unlink()
            instance.process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [sys.executable, "-I", str(LIFELINE), "--pid-file", str(pid_file), "--", *argv],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, cwd=cwd, start_new_session=True, close_fds=True,
            )
            self._watch(instance, started)
            engine_pid = self._read_pid(instance, pid_file)
        if IS_WINDOWS:
            self._watch(instance, started)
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
        code = process.wait()
        instance.exit_code = code
        expected = instance.state in {"stopping", "stopped"}
        instance.state = "stopped" if expected else "failed"
        if not expected:
            _LOG.warning(
                "native_instance_exit id=%s code=%s after=%.1fs", instance.id, code,
                time.monotonic() - started,
            )
        if instance.tree is not None:
            with contextlib.suppress(Exception):
                instance.tree.close()
        instance.exited_event.set()
        # A crash after the launch settled leaves nobody else to tidy up; a failure
        # while loading is tidied (or retried) by the launch itself.
        if not expected and instance.settled.is_set():
            self._cleanup_files(instance)

    def _wait_ready(self, instance: Instance, timeout: float) -> None:
        started = time.monotonic()
        delay = 0.05
        while True:
            if instance.exited_event.wait(timeout=delay):
                tail = instance.log_tail()
                if _BIND_FAILURE.search(tail):
                    raise EngineError("port_in_use", "The engine's port was taken.", tail)
                raise EngineError(
                    "load_failed",
                    "The engine stopped while loading the model.",
                    tail,
                )
            status = _health(instance.port)
            if status == 200:
                self._confirm_identity(instance)
                instance.ready_seconds = round(time.monotonic() - started, 3)
                instance.state = "ready"
                instance.last_used = time.monotonic()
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
        remove_tree(instance.folder, ignore_errors=True)

    # -- idle stop ----------------------------------------------------------------

    def _ensure_idle_thread(self) -> None:
        with self._lock:
            if self._idle_thread is not None and self._idle_thread.is_alive():
                return
            self._closed.clear()
            self._idle_thread = threading.Thread(target=self._idle_loop, daemon=True,
                                                 name="native-idle-stop")
            self._idle_thread.start()

    def stop_idle(self, now: float | None = None) -> list[str]:
        """Stop instances unused for longer than ``native_keep_alive``; their ids."""

        limit = keep_alive_seconds()
        if limit is None:
            return []
        now = time.monotonic() if now is None else now
        with self._lock:
            idle = [i for i in self._instances.values()
                    if i.state == "ready" and i.active == 0 and now - i.last_used >= limit]
        for instance in idle:
            self.stop(instance, reason="idle")
        return [i.id for i in idle]

    def _idle_loop(self) -> None:
        while not self._closed.wait(_IDLE_CHECK_SECONDS):
            try:
                self.stop_idle()
            except Exception:  # noqa: BLE001 - the loop must survive one bad pass
                _LOG.exception("native_idle_stop_failed")
            with self._lock:
                if not self._instances:
                    self._idle_thread = None
                    return


def _denied_trees() -> tuple[Path, ...]:
    from app.services.isolation.roots import data_root

    trees = [data_root(), install_root(), native_home()]
    return tuple(dict.fromkeys(trees))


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
