"""Import a GGUF model file the user already has into Neo's own store.

The original is only read, never moved or changed. In order:

A model split over several files (``name-00001-of-00003.gguf``) is imported whole from
its first one.

1. The path must be a regular ``.gguf`` file (no links or junctions), and its header
   must parse within ``gguf.read_header``'s limits. A vision projector, if given, must
   be one.
2. There must be room for the copy plus 1 GiB.
3. The file is copied into a locked staging folder while being hashed, and must not
   change while that happens. The copy's header is read again: it is what will run.
4. A model already in the store (same sha256) is not copied twice.
5. The copy is loaded once in a throwaway engine instance; a model the engine cannot
   load is never registered.
6. Only then is it moved into place and recorded, labelled an import from an
   unverified source, with tool calling marked untested.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

from app.core.paths import fsync_file, is_reparse_point
from app.services.local_models import store
from app.services.native_runtime import gguf

_CHUNK = 1 << 20
TRIAL_CONTEXT = 2048
_SPLIT = re.compile(r"^(?P<stem>.+)-(?P<number>\d{5})-of-(?P<count>\d{5})\.gguf$", re.IGNORECASE)
MAX_PARTS = 256


class ModelImportError(RuntimeError):
    """The model could not be imported; the message says why, for a person."""


def _check_source(raw: str, *, projector: bool) -> tuple[Path, gguf.GGUFInfo]:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ModelImportError("Give the full path to the model file.")
    if path.is_symlink() or is_reparse_point(path):
        raise ModelImportError("Choose the model file itself, not a shortcut or link to it.")
    if not path.is_file():
        raise ModelImportError("That model file does not exist.")
    if path.suffix.lower() != ".gguf":
        raise ModelImportError("Only GGUF model files (.gguf) can be imported.")
    try:
        info = gguf.read_header(path)
    except gguf.GGUFError as exc:
        raise ModelImportError(str(exc)) from None
    if projector and not info.is_projector:
        raise ModelImportError("The vision file is not a vision projector (mmproj).")
    if not projector and info.is_projector:
        raise ModelImportError(
            "That is a vision projector (mmproj). Import the model, and add this as its "
            "vision file."
        )
    return path, info


def _other_parts(first: Path) -> list[Path]:
    """The rest of a split model, which must all be next to its first file."""

    match = _SPLIT.match(first.name)
    if match is None:
        return []
    if int(match["number"]) != 1:
        raise ModelImportError(
            "This is one part of a model in several files. Choose the first one, ending in "
            f"-00001-of-{match['count']}.gguf."
        )
    count = int(match["count"])
    if count > MAX_PARTS:
        raise ModelImportError("This model is split into too many files.")
    parts = []
    for number in range(2, count + 1):
        path = first.with_name(f"{match['stem']}-{number:05d}-of-{match['count']}.gguf")
        if path.is_symlink() or is_reparse_point(path) or not path.is_file():
            raise ModelImportError(f"A part of this model is missing: {path.name}.")
        parts.append(path)
    return parts


def _copy(source: Path, target: Path, progress, cancel, done_before: int, total: int) -> str:
    import hashlib

    before = source.stat()
    digest = hashlib.sha256()
    copied = done_before
    with source.open("rb") as reader, target.open("xb") as writer:
        for block in iter(lambda: reader.read(_CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise ModelImportError("The import was cancelled.")
            digest.update(block)
            writer.write(block)
            copied += len(block)
            progress("copying", copied, total)
    after = source.stat()
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise ModelImportError("The model file changed while it was being copied; try again.")
    fsync_file(target)
    return digest.hexdigest()


def _trial_load(
    model: Path, projector: Path | None, info: gguf.GGUFInfo, parts: tuple[Path, ...] = ()
) -> dict[str, Any]:
    from app.services.native_runtime import supervisor as supervisor_module
    from app.services.native_runtime.launch import LaunchConfig

    ctx = min(TRIAL_CONTEXT, info.context_length or TRIAL_CONTEXT)
    trial = supervisor_module.Supervisor()  # throwaway: never shared with real requests
    try:
        instance = trial.ensure(
            LaunchConfig(model=model, ctx=ctx, mmproj=projector, embeddings=info.is_embedding,
                         cache_ram_mib=0, parts=parts)
        )
        return {"ready_seconds": instance.ready_seconds}
    except supervisor_module.EngineError as exc:
        if exc.category in {"not_installed", "unverified"}:
            raise ModelImportError(str(exc)) from None
        raise ModelImportError(
            "The built-in engine could not load this model, so it was not added."
        ) from exc
    finally:
        trial.stop_all()


def import_model(
    source: str, projector: str | None = None, *, progress=None, cancel=None
) -> dict[str, Any]:
    """Import ``source`` (and its vision projector); returns the store entry."""

    report = progress or (lambda *_args: None)
    model_path, info = _check_source(source, projector=False)
    projector_path, projector_info = (None, None)
    if projector:
        projector_path, projector_info = _check_source(projector, projector=True)
    others = _other_parts(model_path)
    sources = [model_path, *others, *([projector_path] if projector_path else [])]
    total = sum(path.stat().st_size for path in sources)
    free = store.free_bytes(store.ready_home())
    if free < total + store.SPARE_BYTES:
        need = (total + store.SPARE_BYTES) / 1e9
        raise ModelImportError(
            f"Not enough free disk space: the copy needs about {need:.1f} GB, "
            f"{free / 1e9:.1f} GB is free."
        )
    with store.staging() as staged:
        report("copying", 0, total)
        model_copy = staged / model_path.name
        sha = _copy(model_path, model_copy, report, cancel, 0, total)
        existing = store.find_by_sha256(sha)
        if existing is not None and not projector:
            report("done", total, total)
            return {**existing, "already_present": True}
        done = model_path.stat().st_size
        parts = []
        for path in others:
            copy = staged / path.name
            parts.append(store.file_record(copy, _copy(path, copy, report, cancel, done, total)))
            done += path.stat().st_size
        projector_copy = None
        projector_sha = None
        if projector_path is not None:
            projector_copy = staged / projector_path.name
            if projector_copy.name == model_copy.name:
                raise ModelImportError("The model and its vision file have the same name.")
            projector_sha = _copy(projector_path, projector_copy, report, cancel, done, total)
        report("checking", total, total)
        try:
            copied = gguf.read_header(model_copy)
        except gguf.GGUFError as exc:
            raise ModelImportError(str(exc)) from None
        trial = _trial_load(model_copy, projector_copy, copied,
                            tuple(staged / part["name"] for part in parts))
        split = _SPLIT.match(model_path.name)
        stem = split["stem"] if split else model_path.stem
        entry = {
            "id": store.unique_id(stem),
            "name": copied.name or stem,
            "file": store.file_record(model_copy, sha),
            "parts": parts,
            "mmproj": store.file_record(projector_copy, projector_sha) if projector_copy else None,
            "source": "imported",
            "verified_source": False,
            "origin_name": model_path.name,
            "architecture": copied.architecture,
            "embedding_length": copied.embedding_length,
            "context_length": copied.context_length,
            "kind": "embedding" if copied.is_embedding else "chat",
            "has_chat_template": copied.has_chat_template,
            **copied.cache_facts(),
            "capabilities": {
                "source": "detected",
                "tools": "untested",
                "json_schema": True,
                "vision": projector_info is not None,
            },
            "trial_load_seconds": trial.get("ready_seconds"),
            "imported_at": time.time(),
        }
        report("adding", total, total)
        registered = store.register(staged, entry)
    report("done", total, total)
    return registered


class ImportJob:
    """One import at a time per Neo process, run in the background with progress."""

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

    def start(self, source: str, projector: str | None = None) -> dict:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("A model import is already running.")
            self._cancel = threading.Event()
            self._state = {"state": "running", "stage": "starting", "done": 0, "total": 0,
                           "started_at": time.time()}
            self._thread = threading.Thread(
                target=self._run, args=(source, projector, self._cancel), daemon=True,
                name="native-model-import",
            )
            self._thread.start()
            return dict(self._state)

    def cancel(self) -> bool:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._cancel.set()
            return True

    def _progress(self, stage: str, done: int, total: int) -> None:
        with self._lock:
            self._state.update(stage=stage, done=done, total=total)

    @staticmethod
    def _wait_for_engine(cancel: threading.Event) -> None:
        from app.services.native_runtime.service import INSTALL_JOB, engine_state

        if engine_state() == "ready":
            return
        while INSTALL_JOB.running():
            if cancel.wait(0.3):
                raise ModelImportError("The import was cancelled.")
        failed = INSTALL_JOB.snapshot().get("error")
        if failed:
            raise ModelImportError(f"The built-in engine could not be installed. {failed}")

    def _run(self, source: str, projector: str | None, cancel: threading.Event) -> None:
        try:
            self._progress("engine", 0, 0)
            self._wait_for_engine(cancel)
            entry = import_model(source, projector, progress=self._progress, cancel=cancel)
            outcome = {"state": "done", "model_id": entry["id"],
                       "already_present": bool(entry.get("already_present"))}
        except (ModelImportError, store.StoreError) as exc:
            outcome = {"state": "cancelled" if cancel.is_set() else "failed", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - reported to the person, never raised in a thread
            outcome = {"state": "failed", "error": f"The model could not be imported: {exc}"}
        with self._lock:
            self._state.update(outcome, finished_at=time.time())


IMPORT_JOB = ImportJob()
