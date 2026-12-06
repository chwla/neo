"""Neo's own model store for the built-in engine: files, and a journal of what they are.

Each model lives in ``<native_home>/models/<id>/`` under its original file name (split
files keep working), next to its vision projector if it has one. ``registry.json`` is
the journal: replaced atomically, with a sequence number every change must match
(compare and swap), under a machine-wide lock so two Neo processes never interleave.

* A model is registered only after its files are complete, verified and in place.
* Deleting has three steps -- mark, remove the files, drop the entry -- so a crash at
  any point is finished by ``recover()`` on the next start.
* Files are hashed when registered; at load, a changed size or time means a re-hash,
  and a file that no longer matches its hash is refused.

Ollama's models are never read, referenced or changed here.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.core.paths import IS_WINDOWS, fsync_file, remove_tree, rename_durably
from app.services.native_runtime.paths import (
    LockTimeout,
    ensure_private_dir,
    file_lock,
    machine_lock,
    models_root,
)

JOURNAL = "registry.json"
STAGING = ".staging"
_LOCK = "model-store"
_CHUNK = 1 << 20


class StoreError(RuntimeError):
    """A store change could not be made; the message says why, for a person."""


def _journal_path() -> Path:
    return models_root() / JOURNAL


def load() -> dict[str, Any]:
    try:
        data = json.loads(_journal_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"seq": 0, "models": {}}
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        return {"seq": 0, "models": {}}
    return data


def seq() -> int:
    return int(load().get("seq") or 0)


def list_models(*, include_deleting: bool = False) -> list[dict[str, Any]]:
    models = load()["models"].values()
    return sorted(
        (m for m in models if include_deleting or m.get("state") == "installed"),
        key=lambda m: str(m.get("name") or m.get("id")).lower(),
    )


def get(model_id: str) -> dict[str, Any] | None:
    entry = load()["models"].get(model_id)
    return entry if isinstance(entry, dict) and entry.get("state") == "installed" else None


def folder(model_id: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", model_id):
        raise StoreError("That is not a model in Neo's store.")
    return models_root() / model_id


def model_path(entry: dict[str, Any]) -> Path:
    return folder(str(entry["id"])) / str(entry["file"]["name"])


def projector_path(entry: dict[str, Any]) -> Path | None:
    projector = entry.get("mmproj")
    return folder(str(entry["id"])) / str(projector["name"]) if projector else None


def sha256_of(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise StoreError("Cancelled.")
            digest.update(block)
    return digest.hexdigest()


def file_record(path: Path, sha256: str) -> dict[str, Any]:
    info = path.stat()
    return {"name": path.name, "sha256": sha256, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns}


def check_files(entry: dict[str, Any]) -> tuple[bool, str]:
    """Whether a model's files are still the ones registered (re-hashed only if touched)."""

    records = [(model_path(entry), entry["file"])]
    projector = projector_path(entry)
    if projector is not None:
        records.append((projector, entry["mmproj"]))
    changed = False
    for path, record in records:
        try:
            info = path.lstat()
        except OSError:
            return False, f"{path.name} is missing"
        if not path.is_file() or path.is_symlink():
            return False, f"{path.name} is not a regular file"
        if info.st_size != record["size"]:
            return False, f"{path.name} changed size since it was added"
        if info.st_mtime_ns != record["mtime_ns"]:
            if sha256_of(path) != record["sha256"]:
                return False, f"{path.name} changed since it was added"
            record["mtime_ns"] = info.st_mtime_ns
            changed = True
    if changed:
        with machine_lock(_LOCK, timeout=30):
            data = load()
            if entry["id"] in data["models"]:
                data["models"][entry["id"]] = entry
                _write(data, int(data.get("seq") or 0))
    return True, ""


def _write(data: dict[str, Any], expected_seq: int) -> dict[str, Any]:
    """Replace the journal; the caller holds the store lock and read ``expected_seq``."""

    current = load()
    if int(current.get("seq") or 0) != expected_seq:
        raise StoreError("Another change to the model store happened at the same time.")
    data = {**data, "seq": expected_seq + 1, "updated_at": time.time()}
    root = ensure_private_dir(models_root())
    temporary = root / f".{JOURNAL}.{uuid.uuid4().hex}"
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if not IS_WINDOWS:
        os.chmod(temporary, 0o600)
    fsync_file(temporary)
    rename_durably(temporary, root / JOURNAL, replace=True)
    return data


def unique_id(name: str) -> str:
    stem = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._") or "model"
    stem = stem[:80]
    existing = set(load()["models"])
    candidate, number = stem, 2
    while candidate in existing or folder(candidate).exists():
        candidate = f"{stem}-{number}"
        number += 1
    return candidate


def find_by_sha256(sha256: str) -> dict[str, Any] | None:
    return next((m for m in list_models() if m["file"]["sha256"] == sha256), None)


@contextlib.contextmanager
def staging() -> Iterator[Path]:
    """A new staging folder, locked for as long as the caller uses it.

    The lock file sits beside the folder, so ``recover`` (in this or another Neo) can
    tell an import still copying from one a crash abandoned. The folder is removed on
    the way out unless ``register`` has already moved it into place.
    """

    root = ensure_private_dir(ensure_private_dir(models_root()) / STAGING)
    name = uuid.uuid4().hex
    path = root / name
    lock = root / f"{name}.lock"
    acquired = False
    try:
        with file_lock(lock, timeout=0):
            acquired = True
            ensure_private_dir(path)
            try:
                yield path
            finally:
                remove_tree(path, ignore_errors=True)
    finally:
        # A failed or cancelled import too: otherwise its lock file stays behind for good.
        if acquired:
            lock.unlink(missing_ok=True)


def register(staged: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Move a complete, verified staging folder into place and record it, as one step."""

    with machine_lock(_LOCK, timeout=60):
        data = load()
        if entry["id"] in data["models"] or folder(entry["id"]).exists():
            entry = {**entry, "id": unique_id(entry["id"])}
        destination = folder(entry["id"])
        rename_durably(staged, destination, replace=False)
        entry = {**entry, "state": "installed", "added_at": time.time()}
        data["models"][entry["id"]] = entry
        try:
            _write(data, int(data.get("seq") or 0))
        except BaseException:
            remove_tree(destination, ignore_errors=True)
            raise
    return entry


def delete(model_id: str) -> None:
    """Mark, remove the files, drop the entry. ``recover`` finishes an interrupted one."""

    with machine_lock(_LOCK, timeout=60):
        data = load()
        entry = data["models"].get(model_id)
        if not entry:
            raise StoreError("That model is not in Neo's store.")
        entry["state"] = "deleting"
        data = _write(data, int(data.get("seq") or 0))
        remove_tree(folder(model_id), ignore_errors=False)
        data["models"].pop(model_id, None)
        _write(data, int(data["seq"]))


def recover() -> dict[str, int]:
    """Finish interrupted deletes and clear leftovers; safe to run at any time."""

    result = {"finished_deletes": 0, "cleared": 0}
    root = models_root()
    if not root.is_dir():
        return result
    with machine_lock(_LOCK, timeout=60):
        data = load()
        for model_id, entry in list(data["models"].items()):
            if entry.get("state") == "deleting":
                remove_tree(folder(model_id), ignore_errors=True)
                data["models"].pop(model_id)
                result["finished_deletes"] += 1
        if result["finished_deletes"]:
            _write(data, int(data.get("seq") or 0))
        known = set(data["models"])
        for child in root.iterdir():
            if child.name in {JOURNAL} or child.name.startswith(f".{JOURNAL}."):
                if child.name != JOURNAL:
                    child.unlink(missing_ok=True)
                continue
            if child.name == STAGING:
                _clear_abandoned_staging(child)
                continue
            if child.is_dir() and child.name not in known:
                remove_tree(child, ignore_errors=True)
                result["cleared"] += 1
    return result


def _clear_abandoned_staging(root: Path) -> None:
    """Remove staging folders whose import is gone (their lock is free); keep live ones."""

    for child in root.iterdir():
        if child.suffix == ".lock" or not child.is_dir():
            continue
        lock = root / f"{child.name}.lock"
        try:
            with file_lock(lock, timeout=0):
                remove_tree(child, ignore_errors=True)
        except LockTimeout:
            continue  # an import in this or another Neo is still copying
        lock.unlink(missing_ok=True)
