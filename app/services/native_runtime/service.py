"""What the API and the setup script ask of the engine: its status, and one install at a time."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from app.core.config import get_base_settings
from app.services.native_runtime import host, installer, manifest, sandbox, shader_cache
from app.services.native_runtime.paths import LockTimeout, native_home

_LOG = logging.getLogger(__name__)

_VERIFY_CACHE: dict[str, tuple[tuple, tuple[bool, str]]] = {}
_VERIFY_LOCK = threading.Lock()


def _fingerprint(folder: Path) -> tuple:
    entries = []
    for root, _dirs, files in os.walk(folder):
        for name in files:
            path = Path(root) / name
            try:
                info = path.lstat()
            except OSError:
                continue
            entries.append((str(path.relative_to(folder)), info.st_size, info.st_mtime_ns))
    return tuple(sorted(entries))


def verified(folder: Path) -> tuple[bool, str]:
    """``installer.verify_install``, re-hashed only when a file's size or time changed.

    For status reports, which may be polled; every launch still hashes in full.
    """

    key = str(folder)
    fingerprint = _fingerprint(folder)
    with _VERIFY_LOCK:
        cached = _VERIFY_CACHE.get(key)
        if cached and cached[0] == fingerprint:
            return cached[1]
    result = installer.verify_install(folder)
    with _VERIFY_LOCK:
        _VERIFY_CACHE[key] = (fingerprint, result)
    return result


def engine_state() -> str:
    """Whether the built-in engine can be used: ``off``, ``not_installed``, ``changed`` or
    ``ready``. Cheap enough to ask on every turn."""

    settings = get_base_settings()
    if not settings.native_runtime_enabled:
        return "off"
    if settings.native_runtime_path:
        return "ready"
    install_id = installer.read_current().get("install_id")
    if not install_id:
        return "not_installed"
    return "ready" if verified(installer.install_dir(str(install_id)))[0] else "changed"


def runtime_status() -> dict:
    settings = get_base_settings()
    pin = manifest.load()
    system, arch = host.host()
    try:
        package = installer.choose_package()
        choice = {"package": package.name, "accelerators": list(package.accelerators),
                  "download_bytes": package.size, "problems": host.preflight(package),
                  "asset": package.asset, "url": pin.url(package)}
    except installer.InstallError as exc:
        choice = {"package": None, "accelerators": [], "download_bytes": 0, "problems": [str(exc)]}

    current = installer.read_current()
    installed = None
    install_id = current.get("install_id")
    if settings.native_runtime_path:
        installed = {"install_id": None, "build": None, "verified": False,
                     "reason": "developer override (unverified)",
                     "path": settings.native_runtime_path}
    elif install_id:
        folder = installer.install_dir(str(install_id))
        record = installer.read_record(folder) or {}
        ok, why = verified(folder) if folder.is_dir() else (False, "missing")
        installed = {"install_id": install_id, "build": record.get("build"), "verified": ok,
                     "reason": why, "package": record.get("package"),
                     "devices": record.get("devices", [])}

    instances: list[dict] = []
    from app.services.local_models import preferences
    from app.services.native_runtime import devices, residency
    from app.services.native_runtime import supervisor as supervisor_module

    if supervisor_module._SUPERVISOR is not None:  # never started just to report on it
        instances = supervisor_module._SUPERVISOR.status()
    held = residency.held_bytes()
    names = _model_names()

    return {
        "enabled": bool(settings.native_runtime_enabled),
        "pinned": {"release": pin.release, "build": pin.build},
        "host": {"system": system, "arch": arch},
        "choice": choice,
        "installed": installed,
        "previous": current.get("previous"),
        "home": str(native_home()),
        "protection": sandbox.protection().as_dict(),
        "gpu_programs": shader_cache.status(),
        "install": INSTALL_JOB.snapshot(),
        "device": dict(zip(("chosen", "reason"), devices.choose(), strict=True)),
        "options": {name: preferences.engine_option(name) for name in ("device", "keep_alive")},
        "instances": [{**item, "name": names.get(item["model"], item["model"]),
                       "held_bytes": held.get(item["id"], 0)} for item in instances],
        "memory_events": [{**item, "name": names.get(item["model"], item["model"])}
                          for item in residency.events()[-20:]],
    }


def _model_names() -> dict[str, str]:
    """The stored models' names, by id and by file."""

    from app.services.local_models import store

    try:
        entries = store.list_models()
    except (store.StoreError, LockTimeout):
        return {}
    return {key: str(entry.get("name") or entry["id"]) for entry in entries
            for key in (entry["id"], store.model_path(entry).name)}


class InstallJob:
    """One background install per Neo process (the machine lock covers other processes)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._state: dict = {"state": "idle"}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self, package_name: str | None = None, source: Path | None = None) -> dict:
        package = None
        if package_name:
            package = manifest.load().packages.get(package_name)
            if package is None:
                raise installer.InstallError(f"There is no engine package called {package_name}.")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("An engine install is already running.")
            self._cancel = threading.Event()
            self._state = {"state": "running", "stage": "starting", "done": 0, "total": 0,
                           "message": "", "started_at": time.time()}
            _remember_wanted(True)
            self._thread = threading.Thread(target=self._run, args=(package, self._cancel, source),
                                            daemon=True, name="native-engine-install")
            self._thread.start()
            return dict(self._state)

    def cancel(self) -> bool:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._cancel.set()
            return True

    def _progress(self, progress: installer.Progress) -> None:
        with self._lock:
            self._state.update(stage=progress.stage, done=progress.done, total=progress.total,
                               message=progress.message)

    def _run(self, package: manifest.Package | None, cancel: threading.Event,
             source: Path | None) -> None:
        outcome: dict
        try:
            current = installer.install(package, source_file=source, progress=self._progress,
                                        cancel=cancel)
            outcome = {"state": "done", "install_id": current.get("install_id")}
        except installer.InstallError as exc:
            outcome = {"state": "cancelled" if cancel.is_set() else "failed", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - reported to the person, never raised into a thread
            outcome = {"state": "failed", "error": f"The engine could not be installed: {exc}"}
        if outcome["state"] != "failed":
            _remember_wanted(False)
        with self._lock:
            self._state.update(outcome, finished_at=time.time())


def _remember_wanted(wanted: bool) -> None:
    """So an install that closing Neo interrupted is tried again at the next start."""

    from app.services.local_models import preferences, store

    try:
        if preferences.load()["engine_wanted"] != wanted:
            preferences.save(engine_wanted=wanted)
    except (OSError, store.StoreError):
        _LOG.warning("native_engine_wanted_not_saved", exc_info=True)


INSTALL_JOB = InstallJob()
