"""Download catalogue models into Neo's store: one at a time, resumable, verified.

A download is a folder, ``<models>/.downloads/<id>/``, holding ``download.json`` (what is
wanted, and how far it got) and ``files/``. So it survives a restart. One that was
interrupted carries on by itself (after a restart, or once the network or disk space is
back) unless that is turned off. One the user paused or cancelled never does.

* Only a repository, commit, size and sha256 pinned in Neo's catalogue is ever fetched,
  over HTTPS from Hugging Face's hosts. No account, token or ``.netrc`` entry is sent.
* Bytes count as received once they are flushed to disk, so a power cut cannot leave a
  hole that is only found at the end.
* Room for the model plus 1 GiB is checked before the download and while it runs.
* Trouble that passes (the network, a full disk) pauses a download and keeps what it has.
* Every file's sha256 is checked before the model is registered. Nothing else is needed
  to trust it: the same bytes were tested on the engine build Neo pins.

One Neo process downloads at a time (a machine-wide lock), so two backends sharing a
store never write the same file.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from app.core.paths import is_reparse_point, remove_tree
from app.services.local_models import catalog, preferences, store
from app.services.native_runtime import gguf
from app.services.native_runtime.paths import LockTimeout, machine_lock

_LOG = logging.getLogger(__name__)

HUB = "https://huggingface.co"
RECORD = "download.json"
FILES = "files"
_LOCK = "model-downloads"
_CHUNK = 64 * 1024
#: Flush, record how far it got, and look at the free space this often.
SYNC_BYTES = 128 << 20
TIMEOUT = (15, 30)
#: Waits between attempts that got nowhere; after the last one the download pauses.
RETRY_WAITS = (1.0, 3.0, 10.0, 30.0, 60.0)
MAX_RETRY_AFTER = 300.0
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_WAITING = ("queued", "downloading", "verifying")
_DISK_FULL = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}

INTERRUPTED = "The download was interrupted. Resume it to carry on where it stopped."
#: Waits before an interrupted download tries again by itself; the last one repeats.
RESUME_WAITS = (30.0, 120.0, 300.0, 900.0)
#: Why a download is paused when the user did not pause it.
_BY_ITSELF = ("interrupted", "network", "disk_full", "disk")


class DownloadError(RuntimeError):
    """The download cannot be made or changed; the message says why, for a person."""


class LicenceRequired(DownloadError):
    """The model's licence has to be accepted first."""

    def __init__(self, licence: dict[str, Any]) -> None:
        super().__init__(f"Accept the {licence['name']} before downloading this model.")
        self.licence = licence


class _Stopped(Exception):
    """Paused or cancelled by the user; the record already says which."""


class _Pause(Exception):
    """Cannot go on for now; what was received is kept."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class _Retry(Exception):
    """This attempt failed in a way another may not."""

    def __init__(self, message: str, after: float | None = None) -> None:
        super().__init__(message)
        self.after = after


def _allowed(url: str) -> bool:
    """HTTPS to Hugging Face: its site, and the hosts it keeps files on."""

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return (
        parts.scheme == "https"
        and parts.port in (None, 443)
        and (host == "huggingface.co" or host.endswith((".huggingface.co", ".hf.co")))
    )


def _gb(value: float) -> str:
    return f"{value / 1e9:.1f} GB"


def _session() -> requests.Session:
    session = requests.Session()
    session.auth = lambda request: request  # otherwise requests looks in ~/.netrc
    session.headers.update({"User-Agent": "Neo", "Accept-Encoding": "identity"})
    return session


class _Speed:
    """Bytes a second over the last few seconds."""

    def __init__(self) -> None:
        self._marks: deque[tuple[float, int]] = deque()

    def add(self, done: int) -> int | None:
        now = time.monotonic()
        if not self._marks or now - self._marks[-1][0] >= 0.25:
            self._marks.append((now, done))
        while len(self._marks) > 2 and now - self._marks[0][0] > 8:
            self._marks.popleft()
        elapsed = now - self._marks[0][0]
        return int((done - self._marks[0][1]) / elapsed) if elapsed >= 1 else None


class Downloads:
    """The downloads on this computer, and the one worker that carries them out."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        #: The download being worked on, and how to interrupt it.
        self._active: tuple[str, threading.Event] | None = None
        self._live: dict[str, dict[str, Any]] = {}
        #: How a download ended when not even that could be written: the disk is full.
        self._unsaved: dict[str, dict[str, Any]] = {}
        #: Finished since Neo started, so a screen that is watching sees how it ended.
        self._finished: deque[dict[str, Any]] = deque(maxlen=20)
        self._closing = False
        #: Waits for a chance to carry on with what was interrupted.
        self._resumer: threading.Thread | None = None
        self._wake = threading.Event()
        #: Tries since a download last got any further; each waits longer than the one before.
        self._tries = 0

    # -- records ----------------------------------------------------------------------

    @staticmethod
    def _folders() -> list[Path]:
        found = []
        for home in store.homes():
            try:
                found += [child for child in (home / store.DOWNLOADS).iterdir() if child.is_dir()]
            except OSError:
                continue
        return found

    def _records(self) -> list[dict[str, Any]]:
        records = []
        for folder in self._folders():
            try:
                record = store._read_json(folder / RECORD)
            except (ValueError, store.StoreError):
                continue
            if isinstance(record, dict) and record.get("id") == folder.name:
                record = {**record, "folder": str(folder)}
                try:
                    self._present(record)
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue  # damaged
                records.append(record)
        return sorted(records, key=lambda item: item.get("queued_at") or 0)

    def _find(self, download_id: str) -> dict[str, Any]:
        for record in self._records():
            if record["id"] == download_id:
                return record
        raise DownloadError("That download no longer exists.")

    @staticmethod
    def _save(record: dict[str, Any]) -> None:
        data = {key: value for key, value in record.items() if key != "folder"}
        store.write_json(Path(record["folder"]) / RECORD, data)

    def _set(self, download_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            record = {**self._find(download_id), **changes}
            self._save(record)
            return record

    # -- what the interface shows -------------------------------------------------------

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            records = self._records()
            mine = self._thread is not None
            live = dict(self._live)  # its values are replaced, never changed
            finished = list(self._finished)
            resuming = self._resumer is not None
        elsewhere = False
        if not mine and any(record["state"] in _WAITING for record in records):
            elsewhere = self._held_elsewhere()
        shown = []
        for record in records:
            item = self._present(record, live.get(record["id"]))
            if record["state"] in _WAITING and not mine:
                if elsewhere:
                    item["message"] = "Another Neo on this computer is downloading this."
                else:
                    item.update(state="paused", reason="interrupted", message=INTERRUPTED)
            item.update(self._unsaved.get(record["id"]) or {})
            item["resumes_itself"] = (
                resuming and item["state"] == "paused" and item["reason"] in _BY_ITSELF
            )
            shown.append(item)
        current = {item["id"] for item in shown}
        return [item for item in finished if item["id"] not in current] + shown

    @staticmethod
    def _present(record: dict[str, Any], live: dict[str, Any] | None = None) -> dict[str, Any]:
        total = sum(int(file["size"]) for file in record["files"])
        done = sum(int(file.get("synced") or 0) for file in record["files"])
        item = {
            "id": record["id"], "model_id": record["model_id"], "name": record["name"],
            "state": record["state"], "reason": record.get("reason"),
            "message": record.get("message") or "", "done": done, "total": total,
            "bytes_per_second": None, "seconds_left": None,
        }
        if live and record["state"] in _WAITING:
            item.update(live)
            speed = item["bytes_per_second"]
            if speed:
                item["seconds_left"] = int(max(0, total - item["done"]) / speed)
        elif live and record["state"] == "paused":
            # What just arrived is still being flushed; progress must not jump back meanwhile.
            item["done"] = max(done, int(live["done"]))
        return item

    @staticmethod
    def _held_elsewhere(wait: float = 0) -> bool:
        try:
            with machine_lock(_LOCK, timeout=wait):
                return False
        except LockTimeout:
            return True

    def busy(self) -> bool:
        with self._lock:
            return self._thread is not None

    def partial_bytes(self) -> int:
        """Disk space taken by downloads that are not finished."""

        total = 0
        for folder in self._folders():
            for path in (folder / FILES).glob("*"):
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
        return total

    # -- what the user does ---------------------------------------------------------------

    def start(self, model_id: str, *, accept_licence: str | None = None) -> dict[str, Any]:
        """Queue a catalogue model; the same one again resumes the download there is."""

        model = catalog.native_model(model_id)
        if model is None:
            raise DownloadError("That model is not in Neo's catalogue.")
        native = model["native"]
        existing = installed(native)
        if existing is not None:
            return {"model_id": model_id, "state": "installed", "store_id": existing["id"]}
        licence = catalog.licence(model)
        if licence["custom"] and accept_licence != licence["id"]:
            raise LicenceRequired(licence)
        with self._lock:
            self._open_check()
            for record in self._records():
                if record["model_id"] == model_id:
                    if record["files"] and _same_files(record["files"], native["files"]):
                        return self.resume(record["id"])
                    self.cancel(record["id"])  # the catalogue now pins other files
            home = store.ready_home()
            total = sum(int(file["size"]) for file in native["files"])
            _check_room(home, total)
            download_id = uuid.uuid4().hex
            folder = store.work_folder(home, store.DOWNLOADS) / download_id
            (folder / FILES).mkdir(parents=True, mode=0o700)
            record = {
                "id": download_id, "folder": str(folder), "model_id": model_id,
                "name": model.get("display_name") or model_id, "state": "queued",
                "queued_at": time.time(), "repo": native["repo"], "revision": native["revision"],
                "files": [{**file, "synced": 0} for file in native["files"]],
                "licence": {**licence, "accepted_at": time.time() if licence["custom"] else None},
            }
            self._save(record)
            try:
                self._ensure_worker()
            except DownloadError:
                remove_tree(folder, ignore_errors=True)
                raise
            return self._present(record)

    def resume(self, download_id: str) -> dict[str, Any]:
        with self._lock:
            self._open_check()
            record = self._find(download_id)
            stuck = self._unsaved.pop(download_id, None)
            if record["state"] in _WAITING and self._thread is not None and not stuck:
                return self._present(record, self._live.get(download_id))
            # Asked for before anything is written: another Neo may be working on it.
            self._ensure_worker(idle=True)
            record = self._set(download_id, state="queued", reason=None, message="",
                               queued_at=time.time())
            self._ensure_worker()
            return self._present(record)

    def pause(self, download_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._find(download_id)
            if record["state"] not in _WAITING:
                return self._present(record)
            self._require_mine()
            record = self._set(download_id, state="paused", reason="user", message="")
            self._interrupt(download_id)
            return self._present(record, self._live.get(download_id))

    def cancel(self, download_id: str) -> dict[str, Any]:
        """Stop, and remove what was downloaded."""

        with self._lock:
            record = self._find(download_id)
            self._require_mine()
            record = self._set(download_id, state="cancelled", reason=None, message="")
            if not self._interrupt(download_id):
                remove_tree(record["folder"], ignore_errors=True)
            self._finished.append(self._present(record))
            return self._present(record)

    def close(self) -> None:
        """Neo is stopping: keep what there is, and say it was interrupted."""

        with self._lock:
            self._closing = True
            self._wake.set()
            thread = self._thread
            if self._active is not None:
                self._active[1].set()
        if thread is not None:
            thread.join(timeout=5)
        with self._lock:
            self._closing = thread is not None and thread.is_alive()

    def _open_check(self) -> None:
        if self._closing:
            raise DownloadError("Neo is closing.")

    def _interrupt(self, download_id: str) -> bool:
        if self._active is not None and self._active[0] == download_id:
            self._active[1].set()
            return True
        return False

    def _require_mine(self) -> None:
        if self._thread is None and self._held_elsewhere(wait=0.5):
            raise DownloadError("Another Neo on this computer is downloading a model.")

    # -- the worker -------------------------------------------------------------------------

    def _ensure_worker(self, *, idle: bool = False) -> None:
        """Have a worker running, or say that another Neo has one.

        With ``idle`` this only finds out whether one may run here.
        """

        if self._thread is not None:
            return
        if idle:
            self._require_mine()
            return
        ready = threading.Event()
        refused: list[bool] = []
        self._thread = threading.Thread(
            target=self._work, args=(ready, refused), name="neo-model-download", daemon=True
        )
        self._thread.start()
        ready.wait()
        if refused:
            self._thread = None
            raise DownloadError("Another Neo on this computer is downloading a model.")

    def _work(self, ready: threading.Event, refused: list[bool]) -> None:
        try:
            with machine_lock(_LOCK, timeout=2):
                ready.set()
                while True:
                    with self._lock:
                        waiting = [r for r in self._records()
                                   if r["state"] == "queued" and r["id"] not in self._unsaved]
                        if self._closing or not waiting:
                            self._thread = None
                            return
                        record = waiting[0]
                        stop = threading.Event()
                        self._active = (record["id"], stop)
                    self._one(record, stop)
        except LockTimeout:
            refused.append(True)
        except Exception:  # noqa: BLE001 - a thread has nobody to raise to
            _LOG.exception("native_download_worker_failed")
            with self._lock:
                self._thread = None
        finally:
            ready.set()

    def _one(self, record: dict[str, Any], stop: threading.Event) -> None:
        download_id = record["id"]
        outcome: dict[str, Any] = {}
        before = sum(int(file["synced"]) for file in record["files"])
        try:
            self._run(record, stop)
        except _Stopped:
            if self._closing:
                outcome = {"state": "paused", "reason": "interrupted", "message": INTERRUPTED}
        except _Pause as exc:
            outcome = {"state": "paused", "reason": exc.reason, "message": str(exc)}
        except (DownloadError, store.StoreError) as exc:
            outcome = {"state": "failed", "reason": None, "message": str(exc)}
        except OSError as exc:
            trouble = _disk_trouble(exc)
            outcome = {"state": "paused", "reason": trouble.reason, "message": str(trouble)}
        except Exception as exc:  # noqa: BLE001 - shown to the person, never raised in a thread
            _LOG.exception("native_download_failed")
            outcome = {"state": "failed", "reason": None,
                       "message": f"The model could not be downloaded: {exc}"}
        with self._lock:
            if sum(int(file["synced"]) for file in record["files"]) > before:
                self._tries = 0
            self._active = None
            self._live.pop(download_id, None)
            try:
                current = self._find(download_id)
            except DownloadError:
                return
            if current["state"] == "cancelled":
                remove_tree(current["folder"], ignore_errors=True)
            elif outcome and current["state"] in _WAITING:
                # Not when the user has paused or resumed it meanwhile: the newest wins.
                try:
                    self._set(download_id, **outcome)
                except (OSError, DownloadError):
                    self._unsaved[download_id] = outcome
                    _LOG.warning("native_download_state_not_saved", exc_info=True)
                if outcome.get("reason") in _BY_ITSELF:
                    self._resume_later()

    def _advance(self, record: dict[str, Any], stop: threading.Event, state: str) -> None:
        """Move to the next stage, unless the user has stepped in."""

        with self._lock:
            if stop.is_set():
                raise _Stopped
            self._set(record["id"], state=state, reason=None, message="")
            record["state"] = state

    def _run(self, record: dict[str, Any], stop: threading.Event) -> None:
        folder = Path(record["folder"])
        files = folder / FILES
        pinned = _pinned(record)
        record.update(repo=pinned["repo"], revision=pinned["revision"])
        total = sum(int(file["size"]) for file in record["files"])
        self._advance(record, stop, "downloading")
        files.mkdir(exist_ok=True)
        for path in (folder, files, *(files / file["name"] for file in record["files"])):
            if path.is_symlink() or is_reparse_point(path):
                raise DownloadError("Something replaced this download's files with links to "
                                    "others. Cancel it and download the model again.")
        _check_room(folder, total - sum(int(file["synced"]) for file in record["files"]),
                    pause=True)
        speed = _Speed()
        for file in record["files"]:
            self._fetch(record, file, files / file["name"], stop, speed)

        self._advance(record, stop, "verifying")
        checked = 0

        def progress(count: int) -> None:
            nonlocal checked
            checked += count
            self._live[record["id"]] = {"done": checked, "bytes_per_second": None}

        damaged = 0
        for file in record["files"]:
            path = files / file["name"]
            try:
                digest = store.sha256_of(path, cancel=stop, progress=progress)
            except store.StoreError:
                raise _Stopped from None
            if digest != file["sha256"]:
                # All are looked at, so that one more try gets everything that was wrong.
                path.unlink(missing_ok=True)
                file["synced"] = 0
                damaged += 1
                self._keep(record)
        if damaged:
            raise DownloadError("The downloaded file is damaged, so it was discarded. Try again.")
        entry = _entry(record, files)
        with self._lock:  # one step: after it there is no download left to pause or cancel
            if stop.is_set():
                raise _Stopped
            entry = store.register(files, entry)
            done = self._present({**record, "state": "installed"})
            self._finished.append({**done, "done": done["total"], "store_id": entry["id"]})
            remove_tree(folder, ignore_errors=True)

    def _keep(self, record: dict[str, Any]) -> None:
        """Record how far the files got, leaving the state to whoever changed it last."""

        self._set(record["id"], files=record["files"])

    def _fetch(
        self, record: dict[str, Any], file: dict[str, Any], path: Path, stop: threading.Event,
        speed: _Speed,
    ) -> None:
        """Receive one file, picking up where it stopped, until it is all there."""

        size = int(file["size"])
        before = sum(int(f["synced"]) for f in record["files"] if f is not file)
        failures, best = 0, int(file["synced"])
        while True:
            if stop.is_set():
                raise _Stopped
            have = min(int(file["synced"]), path.stat().st_size if path.exists() else 0, size)
            if have == size:
                return
            problem = _Retry("the connection ended early")
            try:
                with _open(record, file, have) as response:
                    if response.status_code == 200:
                        have = 0  # it sent the whole file, not the rest of it
                    self._receive(record, file, path, have, response, stop, speed, before)
            except _Retry as exc:
                problem = exc
            except (requests.RequestException, OSError) as exc:
                problem = _Retry(type(exc).__name__)
            if stop.is_set():
                raise _Stopped
            if int(file["synced"]) >= size:
                return
            # Further than ever before, not just further than this attempt began: a server
            # that only ever starts over must not keep this going for good.
            failures = 0 if int(file["synced"]) > best else failures + 1
            best = max(best, int(file["synced"]))
            if failures >= len(RETRY_WAITS):
                _LOG.warning("native_download_interrupted problem=%s", problem)
                raise _Pause("network", "The download was interrupted. Check your connection, "
                                        "then resume it to carry on where it stopped.")
            wait = RETRY_WAITS[max(0, failures - 1)]
            if problem.after is not None:
                wait = min(max(problem.after, wait), MAX_RETRY_AFTER)
            self._live[record["id"]] = {"done": before + int(file["synced"]),
                                        "bytes_per_second": None}
            stop.wait(wait)

    def _receive(
        self, record: dict[str, Any], file: dict[str, Any], path: Path, have: int,
        response: requests.Response, stop: threading.Event, speed: _Speed, before: int,
    ) -> None:
        size = int(file["size"])
        total = sum(int(each["size"]) for each in record["files"])
        synced = have
        try:
            handle = path.open("r+b" if path.exists() else "xb")
        except OSError as exc:
            raise _disk_trouble(exc) from exc
        try:
            handle.truncate(have)
            handle.seek(have)
            try:
                for chunk in response.iter_content(_CHUNK):
                    if stop.is_set():
                        return
                    if have + len(chunk) > size:
                        raise DownloadError(
                            "The file is larger than the one Neo expects, so it was refused."
                        )
                    try:
                        handle.write(chunk)
                    except OSError as exc:
                        raise _disk_trouble(exc) from exc
                    have += len(chunk)
                    self._live[record["id"]] = {
                        "done": before + have, "bytes_per_second": speed.add(before + have)
                    }
                    if have - synced >= SYNC_BYTES:
                        self._flush(record, file, handle, have)
                        synced = have
                        _check_room(path.parent, total - before - have, pause=True)
            finally:
                # Whatever ended it, what arrived is kept.
                self._flush(record, file, handle, have)
        finally:
            try:
                handle.close()
            except OSError as exc:
                raise _disk_trouble(exc) from exc

    def _flush(self, record: dict[str, Any], file: dict[str, Any], handle: Any, have: int) -> None:
        try:
            handle.flush()
            os.fsync(handle.fileno())
            file["synced"] = have
            self._keep(record)
        except OSError as exc:
            raise _disk_trouble(exc) from exc

    # -- carrying on by itself -------------------------------------------------------------

    def _resume_later(self) -> None:
        """Have interrupted downloads tried again after a while, if that is turned on."""

        with self._lock:
            if self._closing or self._resumer is not None or not preferences.auto_resume():
                return
            self._wake = threading.Event()
            self._resumer = threading.Thread(
                target=self._retry, args=(self._wake,), name="neo-download-resume", daemon=True
            )
            self._resumer.start()

    def _retry(self, wake: threading.Event) -> None:
        try:
            while True:
                wake.wait(RESUME_WAITS[min(self._tries, len(RESUME_WAITS) - 1)])
                self._tries += 1
                with self._lock:
                    if self._closing or not preferences.auto_resume():
                        self._resumer = None
                        return
                    busy = self._thread is not None
                if not busy:
                    self.resume_interrupted()
                with self._lock:
                    # Nothing left that stopped by itself; a running one starts this again.
                    if not self._stopped_by_itself():
                        self._resumer = None
                        return
        except Exception:  # noqa: BLE001 - a thread has nobody to raise to
            _LOG.exception("native_download_resume_failed")
            with self._lock:
                self._resumer = None

    def _stopped_by_itself(self) -> list[dict[str, Any]]:
        found = []
        for record in self._records():
            state = {**record, **(self._unsaved.get(record["id"]) or {})}
            if state["state"] == "paused" and state.get("reason") in _BY_ITSELF:
                found.append(state)
        return found

    def resume_interrupted(self) -> int:
        """Carry on with the downloads that stopped by themselves; how many could."""

        started = 0
        with self._lock:
            waiting = self._stopped_by_itself()
        for record in waiting:
            if record.get("reason") == "disk_full":
                left = sum(int(f["size"]) - int(f.get("synced") or 0) for f in record["files"])
                try:
                    _check_room(Path(record["folder"]), left)
                except (DownloadError, _Pause):
                    continue
            with self._lock:
                # Not if the user has paused, resumed or cancelled it meanwhile.
                if all(item["id"] != record["id"] for item in self._stopped_by_itself()):
                    continue
                try:
                    self.resume(record["id"])
                    started += 1
                except (DownloadError, store.StoreError, LockTimeout, OSError) as exc:
                    _LOG.info("native_download_not_resumed reason=%s", exc)
        return started

    def set_auto_resume(self, on: bool) -> None:
        preferences.save(auto_resume=on)
        if on:
            if self._stopped_by_itself():
                self._resume_later()
            return
        with self._lock:
            self._wake.set()

    # -- starting up -----------------------------------------------------------------------

    def recover(self) -> int:
        """Clear what finished or cancelled downloads left behind; the rest can be resumed."""

        cleared = 0
        folders = self._folders()
        if not folders:
            return 0
        try:
            with machine_lock(_LOCK, timeout=0):
                kept = {record["id"]: record for record in self._records()}
                for folder in folders:
                    record = kept.get(folder.name)
                    if record is not None and record["state"] != "cancelled" and (
                        installed(record) is None
                    ):
                        if record["state"] in _WAITING:
                            self._set(record["id"], state="paused", reason="interrupted",
                                      message=INTERRUPTED)
                        continue
                    remove_tree(folder, ignore_errors=True)
                    cleared += 1
        except LockTimeout:
            return 0
        return cleared


def _disk_trouble(exc: OSError) -> _Pause:
    if exc.errno in _DISK_FULL:
        return _Pause("disk_full", "The disk is full. Free some space, then resume.")
    return _Pause("disk", f"Neo could not write the file ({exc.strerror}). Check the disk, then "
                          "resume.")


def _check_room(home: Path, needed: int, *, pause: bool = False) -> None:
    try:
        free = store.free_bytes(home)
    except OSError as exc:
        raise _disk_trouble(exc) from exc
    if free >= needed + store.SPARE_BYTES:
        return
    message = (f"Not enough free disk space: this needs about {_gb(needed + store.SPARE_BYTES)}, "
               f"and {_gb(free)} is free.")
    raise _Pause("disk_full", f"{message} Free some space, then resume.") if pause \
        else DownloadError(message)


def _same_files(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    return [file["sha256"] for file in left] == [file["sha256"] for file in right]


def _pinned(record: dict[str, Any]) -> dict[str, Any]:
    """What the catalogue says this download fetches.

    The record may be on a drive that others can write to, so it only says how far a
    download got: never what is fetched, or where that is written.
    """

    native = (catalog.native_model(str(record["model_id"])) or {}).get("native") or {"files": []}
    keys = ("role", "name", "size", "sha256")
    wanted, recorded = (
        [[file.get(key) for key in keys] for file in files]
        for files in (native["files"], record["files"])
    )
    if not wanted or wanted != recorded:
        raise DownloadError("Neo's catalogue has changed since this download began. Cancel it "
                            "and download the model again.")
    return native


def installed(native: dict[str, Any]) -> dict[str, Any] | None:
    """The stored model made of exactly these files, if there is one."""

    wanted = {file["sha256"] for file in native["files"]}
    for entry in store.list_models():
        if wanted <= {record["sha256"] for record in store.file_records(entry)}:
            return entry
    return None


def _open(record: dict[str, Any], file: dict[str, Any], have: int) -> requests.Response:
    """The response holding the rest of ``file`` (206), or all of it (200)."""

    url = f"{HUB}/{record['repo']}/resolve/{record['revision']}/{file['name']}"
    headers = {"Range": f"bytes={have}-"} if have else {}
    session = _session()
    for _hop in range(6):
        if not _allowed(url):
            raise DownloadError("The download was redirected somewhere unexpected, so Neo "
                                "stopped it.")
        response = session.get(url, headers=headers, stream=True, timeout=TIMEOUT,
                               allow_redirects=False)
        _check_identity(response, record, file)
        if response.status_code not in _REDIRECTS:
            break
        location = response.headers.get("Location") or ""
        response.close()
        url = urljoin(url, location)
    else:
        raise DownloadError("The download was redirected too many times.")
    status = response.status_code
    if status == 206:
        begins = re.match(r"bytes (\d+)-", response.headers.get("Content-Range") or "")
        if have and begins and int(begins.group(1)) == have:
            return response
        response.close()
        file["synced"] = 0
        raise _Retry("the wrong part of the file was sent")
    if status == 200:
        return response
    response.close()
    if status == 416:
        file["synced"] = 0
        raise _Retry("the rest of the file was refused")
    if status in (401, 403) and urlsplit(url).hostname == urlsplit(HUB).hostname:
        raise DownloadError("This model now needs a Hugging Face account, so Neo cannot "
                            "download it.")
    if status in (404, 410):
        raise DownloadError("This model is no longer available where Neo's catalogue found it.")
    after = response.headers.get("Retry-After") or ""
    raise _Retry(f"HTTP {status}", float(after) if after.isdigit() else None)


def _check_identity(
    response: requests.Response, record: dict[str, Any], file: dict[str, Any]
) -> None:
    """Refuse before downloading gigabytes if the host says this is another file."""

    said = {name: (response.headers.get(name) or "").strip()
            for name in ("X-Linked-Etag", "X-Linked-Size", "X-Repo-Commit")}
    etag = said["X-Linked-Etag"].removeprefix("W/").strip('"').lower()
    if (
        (re.fullmatch(r"[0-9a-f]{64}", etag) and etag != file["sha256"])
        or (said["X-Linked-Size"].isdigit() and int(said["X-Linked-Size"]) != int(file["size"]))
        or (said["X-Repo-Commit"] and said["X-Repo-Commit"] != record["revision"])
    ):
        response.close()
        raise DownloadError("The file offered is not the one Neo's catalogue lists, so it was "
                            "refused.")


def _entry(record: dict[str, Any], files: Path) -> dict[str, Any]:
    """The store entry for a download whose files have all been verified."""

    model = catalog.native_model(record["model_id"]) or {}
    by_role: dict[str, list[dict[str, Any]]] = {}
    for file in record["files"]:
        by_role.setdefault(file["role"], []).append(
            store.file_record(files / file["name"], file["sha256"])
        )
    first, *parts = by_role["model"]
    try:
        info = gguf.read_header(files / first["name"])
        projector = by_role.get("mmproj", [None])[0]
        if projector and not gguf.read_header(files / projector["name"]).is_projector:
            raise gguf.GGUFError("The vision file is not a vision projector (mmproj).")
    except gguf.GGUFError as exc:
        raise DownloadError(str(exc)) from exc
    return {
        "id": store.unique_id(Path(first["name"]).stem),
        "name": record["name"],
        "file": first,
        "parts": parts,
        "mmproj": projector,
        "source": "catalogue",
        "verified_source": True,
        "catalogue_id": record["model_id"],
        "repo": record["repo"],
        "revision": record["revision"],
        "licence": record.get("licence"),
        "architecture": info.architecture,
        "embedding_length": info.embedding_length,
        "context_length": info.context_length,
        "kind": "embedding" if info.is_embedding else "chat",
        "has_chat_template": info.has_chat_template,
        **info.cache_facts(),
        "capabilities": catalog.capabilities(model),
        "sampling": (model.get("native") or {}).get("sampling") or {},
    }


DOWNLOADS = Downloads()
