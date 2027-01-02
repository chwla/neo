"""Neo's own model store for the built-in engine: files, and a journal of what they are.

Each model lives in ``<native_home>/models/<id>/`` under its original file name (split
files keep working), next to its vision projector if it has one. New models can be sent
to another folder instead, such as an external drive (``set_location``); models already
stored stay where they are.

``registry.json`` is the journal: replaced atomically, with a sequence number every
change must match (compare and swap), under a machine-wide lock so two Neo processes
never interleave. Every model folder also holds its own record, ``neo-model.json``, so:

* a journal that is lost or damaged is rebuilt from the folders, never taken to mean
  that there are no models;
* a model whose files were in place when Neo crashed is adopted, not thrown away.

Rules:

* A model is registered only after its files are complete, verified and in place.
* Deleting has three steps (mark, move the folder to ``.trash``, drop the entry), and
  ``recover()`` finishes one a crash interrupted.
* A folder Neo has no record of is not Neo's, and is left alone.
* Files are hashed when registered; at load, a changed size or time means a re-hash,
  and a file that no longer matches its hash is refused.

Ollama's models are never read, referenced or changed here.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from app.core.paths import (
    IS_WINDOWS,
    fsync_file,
    install_root,
    is_reparse_point,
    is_within,
    remove_tree,
    rename_durably,
    same_path,
    system_roots,
)
from app.services.native_runtime.paths import (
    LockTimeout,
    ensure_private_dir,
    file_lock,
    machine_lock,
    models_root,
    native_home,
)

_LOG = logging.getLogger(__name__)

JOURNAL = "registry.json"
LOCATIONS = "locations.json"
RECORD = "neo-model.json"
STAGING = ".staging"
TRASH = ".trash"
DOWNLOADS = ".downloads"
#: The folder Neo makes inside one the user chose, so only that is ever Neo's.
CHOSEN_FOLDER = "Neo models"
#: Kept free on the disk after any copy or download.
SPARE_BYTES = 1 << 30
_LOCK = "model-store"
_CHUNK = 1 << 20
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")


class StoreError(RuntimeError):
    """A store change could not be made; the message says why, for a person."""


class _Damaged(Exception):
    """The journal is missing or unreadable while there are models it should list."""


# ------------------------------------------------------------------------- locations


def _read_json(path: Path) -> Any:
    """The parsed file; None when there is none. ValueError when it is damaged."""

    for attempt in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except OSError as exc:  # Windows: briefly unreadable while it is being replaced
            if attempt == 4:
                raise StoreError(
                    f"Neo's list of models cannot be read ({exc.strerror})."
                ) from exc
            time.sleep(0.05)
    return None


def write_json(path: Path, data: Any) -> None:
    """Replace ``path`` atomically with an owner-only file that is on disk when this returns."""

    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    try:
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        if not IS_WINDOWS:
            with contextlib.suppress(OSError):  # external drives often have no permissions
                os.chmod(temporary, 0o600)
        fsync_file(temporary)
        rename_durably(temporary, path, replace=True)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _locations() -> dict[str, Any]:
    try:
        data = _read_json(models_root() / LOCATIONS)
    except ValueError:
        data = None
    known = data.get("known") if isinstance(data, dict) else None
    current = data.get("current") if isinstance(data, dict) else None
    return {"current": str(current) if current else None,
            "known": [str(item) for item in known] if isinstance(known, list) else []}


def homes() -> list[Path]:
    """Every folder that may hold models: Neo's own, and those chosen so far."""

    return [models_root(), *(Path(item) for item in _locations()["known"])]


def current_home() -> Path:
    """Where the next model goes."""

    chosen = _locations()["current"]
    return Path(chosen) if chosen else models_root()


def ready_home() -> Path:
    """``current_home``, checked to be there. A missing drive is never created as a folder."""

    home = current_home()
    if same_path(home, models_root()):
        return ensure_private_dir(home)
    if not home.is_dir():
        raise StoreError(
            f"The folder chosen for models is not available: {home.parent}. Connect the drive, "
            "or choose another folder."
        )
    return home


def set_location(raw: str | None) -> Path:
    """Send new models to a folder the user chose; None goes back to Neo's own.

    Models already stored are not moved.
    """

    root = ensure_private_dir(models_root())
    if not raw:
        with machine_lock(_LOCK, timeout=60):
            write_json(root / LOCATIONS, {**_locations(), "current": None})
        return root
    chosen = Path(raw).expanduser()
    if not chosen.is_absolute():
        raise StoreError("Give the full path to the folder.")
    if chosen.is_symlink() or is_reparse_point(chosen) or not chosen.is_dir():
        raise StoreError("That folder does not exist, or is a link to another one.")
    chosen = chosen.resolve()
    _refuse_private_folder(chosen)
    home = chosen if chosen.name == CHOSEN_FOLDER else chosen / CHOSEN_FOLDER
    try:
        if home.is_symlink() or is_reparse_point(home):
            raise StoreError("That folder does not exist, or is a link to another one.")
        home.mkdir(exist_ok=True)
        if not IS_WINDOWS:
            with contextlib.suppress(OSError):
                os.chmod(home, 0o700)
        write_json(home / ".write-check", {})
        (home / ".write-check").unlink()
    except OSError as exc:
        raise StoreError(f"Neo cannot write to that folder ({exc.strerror}).") from exc
    with machine_lock(_LOCK, timeout=60):
        known = _locations()["known"]
        if str(home) not in known:
            known.append(str(home))
        write_json(root / LOCATIONS, {"current": str(home), "known": known})
    return home


def _refuse_private_folder(chosen: Path) -> None:
    from app.services.isolation.roots import data_root

    for private in (data_root(), install_root(), native_home()):
        if is_within(private, chosen):
            raise StoreError("Choose a folder outside Neo's own files.")
    if is_within(Path("/run/media"), chosen):
        return  # where some Linux desktops mount external drives
    if any(is_within(system, chosen) for system in system_roots()):
        raise StoreError("That folder belongs to the system; choose one of your own.")


def free_bytes(path: Path) -> int:
    while not path.exists() and path != path.parent:
        path = path.parent
    return shutil.disk_usage(path).free


# --------------------------------------------------------------------------- reading


def _journal_path() -> Path:
    return models_root() / JOURNAL


def _recorded_folders() -> Iterator[tuple[Path, Path]]:
    """(home, folder) of every folder carrying a model record."""

    for home in homes():
        try:
            children = sorted(home.iterdir())
        except OSError:
            continue  # nothing stored there yet, or its drive is not connected
        for child in children:
            if child.name.startswith(".") or child.is_symlink() or is_reparse_point(child):
                continue
            if (child / RECORD).is_file():
                yield home, child


def _read() -> dict[str, Any]:
    try:
        data = _read_json(_journal_path())
    except ValueError as exc:
        raise _Damaged("unreadable") from exc
    if data is None:
        if next(_recorded_folders(), None) is not None:
            raise _Damaged("missing")
        return {"seq": 0, "models": {}}
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        raise _Damaged("unreadable")
    return data


def load() -> dict[str, Any]:
    """The journal, rebuilt first if it was lost."""

    try:
        return _read()
    except _Damaged:
        with machine_lock(_LOCK, timeout=30):
            return _load_locked()


def _load_locked() -> dict[str, Any]:
    """``load`` for a caller that holds the store lock."""

    try:
        return _read()
    except _Damaged as exc:
        return _rebuild(str(exc))


def _recorded_entry(home: Path, folder_path: Path) -> dict[str, Any] | None:
    """The model a folder's own record describes, if its files are all there."""

    try:
        entry = _read_json(folder_path / RECORD)
        if not isinstance(entry, dict) or entry.get("id") != folder_path.name:
            return None
        if not _ID.fullmatch(folder_path.name):
            return None
        for record in file_records(entry):
            name = str(record["name"])
            if Path(name).name != name or "\\" in name:
                return None
            path = folder_path / name
            if path.is_symlink() or path.stat().st_size != int(record["size"]):
                return None
            if not re.fullmatch(r"[0-9a-f]{64}", str(record["sha256"])) or "mtime_ns" not in record:
                return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StoreError):
        return None
    if not same_path(home, models_root()):
        entry = _from_a_drive(entry)
    return _with_home({**entry, "state": "installed"}, home)


def _from_a_drive(entry: dict[str, Any]) -> dict[str, Any]:
    """A record kept outside Neo's own folder, where others may have written it.

    It is believed as far as Neo's catalogue bears it out; otherwise the model counts as
    imported. Either way its files are hashed again before they are first used.
    """

    from app.services.local_models import catalog

    for record in file_records(entry):
        record["mtime_ns"] = 0
    model = catalog.native_model(str(entry.get("catalogue_id"))) or {}
    native = model.get("native") or {"files": []}
    if [record["sha256"] for record in file_records(entry)] == [
        file["sha256"] for file in native["files"]
    ]:
        return {**entry, "source": "catalogue", "verified_source": True,
                "capabilities": catalog.capabilities(model),
                "sampling": native.get("sampling") or {}}
    return {**entry, "source": "imported", "verified_source": False, "sampling": {},
            "capabilities": {"source": "detected", "tools": "untested", "json_schema": True,
                             "vision": bool(entry.get("mmproj"))}}


def _with_home(entry: dict[str, Any], home: Path) -> dict[str, Any]:
    entry = {key: value for key, value in entry.items() if key != "home"}
    return entry if same_path(home, models_root()) else {**entry, "home": str(home)}


def _rebuild(why: str) -> dict[str, Any]:
    """Write a new journal from the records in the model folders."""

    root = ensure_private_dir(models_root())
    journal = _journal_path()
    if journal.exists():
        # Kept for whoever has to find out what happened to it.
        rename_durably(journal, root / f"{JOURNAL}.damaged", replace=True)
    models: dict[str, Any] = {}
    for home, child in _recorded_folders():
        entry = _recorded_entry(home, child)
        if entry is not None and entry["id"] not in models:
            models[entry["id"]] = entry
    _LOG.warning("native_model_journal_rebuilt why=%s models=%d", why, len(models))
    # Later than any sequence number the lost journal can have reached, so nobody takes
    # this one for the version they last saw.
    data = {"seq": int(time.time()), "models": models, "updated_at": time.time()}
    write_json(journal, data)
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


def folder(model_id: str, home: Path | str | None = None) -> Path:
    if not _ID.fullmatch(model_id):
        raise StoreError("That is not a model in Neo's store.")
    return (Path(home) if home else models_root()) / model_id


def entry_folder(entry: dict[str, Any]) -> Path:
    return folder(str(entry["id"]), entry.get("home"))


def model_path(entry: dict[str, Any]) -> Path:
    return entry_folder(entry) / str(entry["file"]["name"])


def part_paths(entry: dict[str, Any]) -> tuple[Path, ...]:
    """The rest of a model split over several files; the engine finds them by name."""

    return tuple(entry_folder(entry) / str(part["name"]) for part in entry.get("parts") or [])


def projector_path(entry: dict[str, Any]) -> Path | None:
    projector = entry.get("mmproj")
    return entry_folder(entry) / str(projector["name"]) if projector else None


def file_records(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Every file of a model: the first, the rest of a split one, the vision projector."""

    projector = entry.get("mmproj")
    return [entry["file"], *(entry.get("parts") or []), *([projector] if projector else [])]


def weights_bytes(entry: dict[str, Any]) -> int:
    return sum(int(item["size"]) for item in (entry["file"], *(entry.get("parts") or [])))


def total_bytes(entry: dict[str, Any]) -> int:
    return sum(int(item["size"]) for item in file_records(entry))


def available(entry: dict[str, Any]) -> bool:
    """Whether the folder this model was stored in is there (its drive is connected)."""

    home = entry.get("home")
    return not home or Path(home).is_dir()


def complete(entry: dict[str, Any]) -> bool:
    """Whether all of its files are there in their size. Their content is checked when it is
    used (``check_files``): that reads gigabytes."""

    place = entry_folder(entry)
    try:
        return available(entry) and all(
            (place / str(record["name"])).lstat().st_size == record["size"]
            for record in file_records(entry)
        )
    except OSError:
        return False


def sha256_of(
    path: Path, cancel=None, progress: Callable[[int], None] | None = None
) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(_CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise StoreError("Cancelled.")
            digest.update(block)
            if progress is not None:
                progress(len(block))
    return digest.hexdigest()


def file_record(path: Path, sha256: str) -> dict[str, Any]:
    info = path.stat()
    return {"name": path.name, "sha256": sha256, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns}


def check_files(entry: dict[str, Any]) -> tuple[bool, str]:
    """Whether a model's files are still the ones registered (re-hashed only if touched)."""

    if not available(entry):
        return False, f"the drive or folder it is stored in is not connected ({entry['home']})"
    place = entry_folder(entry)
    touched: dict[str, int] = {}
    for record in file_records(entry):
        path = place / str(record["name"])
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
            record["mtime_ns"] = touched[record["sha256"]] = info.st_mtime_ns
    if touched:
        _note_times(str(entry["id"]), touched)
    return True, ""


def _note_times(model_id: str, touched: dict[str, int]) -> None:
    """Remember the new times of files whose content was checked; nothing else changes."""

    with machine_lock(_LOCK, timeout=30):
        data = _load_locked()
        entry = data["models"].get(model_id)
        if not entry:
            return
        for record in file_records(entry):
            if record["sha256"] in touched:
                record["mtime_ns"] = touched[record["sha256"]]
        _write(data, int(data.get("seq") or 0))


# --------------------------------------------------------------------------- changing


def _write(data: dict[str, Any], expected_seq: int) -> dict[str, Any]:
    """Replace the journal; the caller holds the store lock and read ``expected_seq``."""

    current = _load_locked()
    if int(current.get("seq") or 0) != expected_seq:
        raise StoreError("Another change to the model store happened at the same time.")
    data = {**data, "seq": expected_seq + 1, "updated_at": time.time()}
    write_json(ensure_private_dir(models_root()) / JOURNAL, data)
    return data


def unique_id(name: str) -> str:
    stem = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._") or "model"
    stem = stem[:80]
    existing = set(load()["models"])
    places = homes()
    candidate, number = stem, 2
    while candidate in existing or any(folder(candidate, home).exists() for home in places):
        candidate = f"{stem}-{number}"
        number += 1
    return candidate


def find_by_sha256(sha256: str) -> dict[str, Any] | None:
    return next((m for m in list_models() if m["file"]["sha256"] == sha256), None)


def work_folder(home: Path, name: str) -> Path:
    """One of Neo's own hidden folders in a model home."""

    path = home / name
    if same_path(home, models_root()):
        return ensure_private_dir(path)
    path.mkdir(exist_ok=True)
    return path


@contextlib.contextmanager
def staging() -> Iterator[Path]:
    """A new staging folder, locked for as long as the caller uses it.

    It is on the disk the next model goes to. The lock file sits in Neo's own models
    folder, so ``recover`` (in this or another Neo) can tell an import still copying
    from one a crash abandoned. The folder is removed on the way out unless
    ``register`` has already moved it into place.
    """

    locks = ensure_private_dir(ensure_private_dir(models_root()) / STAGING)
    root = work_folder(ready_home(), STAGING)
    name = uuid.uuid4().hex
    path = root / name
    lock = locks / f"{name}.lock"
    acquired = False
    try:
        with file_lock(lock, timeout=0):
            acquired = True
            path.mkdir(mode=0o700)
            try:
                yield path
            finally:
                remove_tree(path, ignore_errors=True)
    finally:
        # A failed or cancelled import too: otherwise its lock file stays behind for good.
        if acquired:
            lock.unlink(missing_ok=True)


def register(staged: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Move a complete, verified folder into place and record it, as one step.

    ``staged`` is inside the home the model is for (``<home>/.staging/<name>`` or
    ``<home>/.downloads/<id>/files``), so this is a rename on one disk. A crash right after
    it leaves a folder with its own record, which ``recover`` adopts.
    """

    home = staged.parents[1] if staged.parent.name == STAGING else staged.parents[2]
    with machine_lock(_LOCK, timeout=60):
        data = _load_locked()
        if entry["id"] in data["models"] or folder(entry["id"], home).exists():
            entry = {**entry, "id": unique_id(entry["id"])}
        entry = _with_home({**entry, "state": "installed", "added_at": time.time()}, home)
        destination = folder(entry["id"], home)
        if not _journal_path().exists():
            # The first model ever: a recorded folder without a journal means a lost one.
            data = _write(data, int(data.get("seq") or 0))
        write_json(staged / RECORD, entry)
        rename_durably(staged, destination, replace=False)
        data["models"][entry["id"]] = entry
        try:
            _write(data, int(data.get("seq") or 0))
        except BaseException:
            left = _discard(destination, home)
            if left is not None:
                remove_tree(left, ignore_errors=True)
            raise
    return entry


def _discard(target: Path, home: Path) -> Path | None:
    """Move a model folder out of sight in one step; what is left to remove, if anything.

    Never a half-deleted model folder: the rename either happened or it did not.
    """

    if not target.exists():
        return None
    trash = work_folder(home, TRASH) / f"{target.name}.{uuid.uuid4().hex}"
    rename_durably(target, trash, replace=False)
    return trash


def delete(model_id: str, release: Callable[[dict[str, Any]], None] | None = None) -> None:
    """Mark, remove the files, drop the entry. ``recover`` finishes an interrupted one.

    ``release`` runs once no new request can start the model, to stop what is using it.
    If it refuses (raises), the model stays.
    """

    with machine_lock(_LOCK, timeout=60):
        data = _load_locked()
        entry = data["models"].get(model_id)
        if not entry:
            raise StoreError("That model is not in Neo's store.")
        if not available(entry):
            raise StoreError("Connect the drive this model is stored on, then remove it.")
        entry["state"] = "deleting"
        data = _write(data, int(data.get("seq") or 0))
        try:
            if release is not None:
                release(entry)
            try:
                left = _discard(entry_folder(entry), Path(entry.get("home") or models_root()))
            except OSError as exc:
                raise StoreError(
                    "The model's files are in use, perhaps by another Neo; try again."
                ) from exc
        except BaseException:
            data["models"][model_id]["state"] = "installed"
            _write(data, int(data["seq"]))
            raise
        data["models"].pop(model_id, None)
        _write(data, int(data["seq"]))
    if left is not None:
        remove_tree(left, ignore_errors=True)  # what stays is cleared by ``recover``


def recover() -> dict[str, int]:
    """Finish what a crash interrupted; safe to run at any time.

    Deletes are completed, models whose files were in place are adopted, and leftovers in
    Neo's own hidden folders are cleared. Nothing else is touched.
    """

    result = {"finished_deletes": 0, "adopted": 0}
    root = models_root()
    if not root.is_dir():
        return result
    with machine_lock(_LOCK, timeout=60):
        data = _load_locked()
        changed = False
        for model_id, entry in list(data["models"].items()):
            if entry.get("state") == "deleting":
                if not available(entry):
                    continue  # finished once its drive is back
                try:
                    _discard(entry_folder(entry), Path(entry.get("home") or root))
                except OSError:
                    continue  # in use; the next start tries again
                data["models"].pop(model_id)
                result["finished_deletes"] += 1
                changed = True
            elif entry_folder(entry).is_dir() and not (entry_folder(entry) / RECORD).exists():
                # Stored before folders carried their own record.
                with contextlib.suppress(OSError):
                    write_json(entry_folder(entry) / RECORD, entry)
        for home, child in _recorded_folders():
            if child.name in data["models"]:
                continue
            found = _recorded_entry(home, child)
            if found is not None:
                data["models"][found["id"]] = found
                result["adopted"] += 1
                changed = True
        if changed:
            _write(data, int(data.get("seq") or 0))
        for leftover in root.glob(".*.json.*"):
            if leftover.is_file():
                leftover.unlink(missing_ok=True)  # a write that never landed
        for home in homes():
            if (home / STAGING).is_dir():
                _clear_abandoned_staging(home / STAGING, root / STAGING)
            if (home / TRASH).is_dir():
                for child in (home / TRASH).iterdir():
                    remove_tree(child, ignore_errors=True)
    return result


def _clear_abandoned_staging(folder_path: Path, locks: Path) -> None:
    """Remove staging folders whose import is gone (their lock is free); keep live ones."""

    ensure_private_dir(locks)
    for child in folder_path.iterdir():
        if child.suffix == ".lock" or not child.is_dir():
            continue
        lock = locks / f"{child.name}.lock"
        try:
            with file_lock(lock, timeout=0):
                remove_tree(child, ignore_errors=True)
        except LockTimeout:
            continue  # an import in this or another Neo is still copying
        lock.unlink(missing_ok=True)
