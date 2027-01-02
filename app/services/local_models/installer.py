"""Downloading a model and making it the one Neo is using.

This is the step that turns "here is what would run well" into a model the user can
actually talk to. Everything before it is advice; without it the feature asks someone
who has never opened a terminal to open a terminal.

Progress is reported as events rather than returned at the end, because the download is
measured in gigabytes and a screen that sits still for ten minutes reads as broken.
Every message is already in plain language -- the caller relays it, it does not compose
it, so the wizard and any future interface say the same thing.

The one thing Neo cannot do for the user is install Ollama itself: that needs a
host-level installer and an administrator. So that case is a first-class outcome with
its own guidance rather than an error.
"""

from __future__ import annotations

import contextvars
import json
import logging
import threading
import uuid
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import requests

from app.core import shutdown
from app.core.config import active_profile_database_url, active_profile_storage_dir, get_settings
from app.services import stay_awake, stoppable_http
from app.services.llm import LLMRegistry
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.types import ProviderCreate
from app.services.provider_runtime import ollama_here

_LOG = logging.getLogger(__name__)

# Where to send someone who has no engine yet.
OLLAMA_DOWNLOAD_URL = "https://ollama.com/download"

# A pull of a 40 GB model on a slow connection is a long wait, but a connection that has
# gone away should not hold the screen forever. Applied per chunk, not to the whole
# download, so a live transfer is never cut off. Long, because Ollama says nothing while
# it checks the finished file, and giving up then makes it check from the start again.
_CHUNK_TIMEOUT_SECONDS = 1200
_REACHABILITY_TIMEOUT_SECONDS = 3

Event = dict[str, Any]



class AlreadyInstalling(RuntimeError):
    """Another model is on its way; two at once would only share the line."""


class Install:
    """One model on its way. It goes on in Neo, whoever looks, until it ends or is cancelled."""

    def __init__(self, model: dict[str, Any]) -> None:
        self.model_id = str(model.get("id"))
        #: This attempt and no other: a page that comes back follows it, and starts nothing.
        self.attempt = uuid.uuid4().hex
        self.cancelled = threading.Event()
        self.ended = threading.Event()
        self._model = model
        self._changed = threading.Condition()
        self._event: Event = {"type": "checking", "message": "Checking your computer is ready"}
        self._count = 0
        self._over = self._settled = False
        #: Whether anybody was told how it ended.
        self.told = False

    @property
    def running(self) -> bool:
        """Whether it goes on. One that was cancelled may still wait for Ollama's next word."""

        return not self._over and not self.cancelled.is_set()

    def start(self) -> None:
        # The profile the model is set up for is the one that asked.
        context = contextvars.copy_context()
        threading.Thread(
            target=context.run, args=(self._run,), name="neo-model-install", daemon=True
        ).start()

    def _run(self) -> None:
        try:
            with stay_awake.working():
                for event in install(self._model, self.cancelled, self._settle):
                    self._say(event)
        except Exception:  # noqa: BLE001 - whoever waits is told that it ended
            _LOG.exception("Setting up %s failed", self.model_id)
            self._say({"type": "error", "message": "The setup did not finish. Try again."})
        finally:
            with self._changed:
                self._over = True
                self._changed.notify_all()
            self.ended.set()

    def _settle(self) -> bool:
        """The model is here. From now on it is set up, unless it was cancelled before."""

        with self._changed:
            self._settled = not self.cancelled.is_set()
            return self._settled

    def cancel(self) -> bool:
        """Whether it is cancelled now. Who watches is told at once, and not only when Ollama
        says its next word."""

        with self._changed:
            if self._settled or not self.running:
                return False
            self.cancelled.set()
            self._event = {"type": "cancelled", "message": "Download cancelled."}
            self._count += 1
            self._changed.notify_all()
            return True

    def _say(self, event: Event) -> None:
        with self._changed:
            if self.cancelled.is_set() and event["type"] != "cancelled":
                return
            self._event, self._count = event, self._count + 1
            self._changed.notify_all()

    def now(self) -> Event:
        return self._event

    def watch(self) -> Generator[Event, None, None]:
        """What happens from here on. A slow reader gets the newest, never a backlog."""

        seen = -1
        while True:
            with self._changed:
                while self._count == seen and not self._over and not shutdown.requested():
                    self._changed.wait(1)
                if self._count == seen:
                    break
                event, seen = self._event, self._count
            yield event
            # Asked for more, so this one has arrived.
            if event["type"] in ENDS:
                self.told = True
                break


#: How an install can end.
ENDS = frozenset({"done", "error", "cancelled", "needs_engine", "manual_only"})
#: The last one of each profile, which is also the only one.
_installs: dict[str, Install] = {}
#: Profiles that are being deleted: a start that waited for its turn must not come after that.
_gone: set[str] = set()
_installs_lock = threading.Lock()


def _whose() -> str:
    return active_profile_database_url.get() or ""


def begin(model: dict[str, Any]) -> Install:
    """Start setting this model up, or join what is under way for it already."""

    with _installs_lock:
        known = _installs.get(_whose())
    if known is not None and known.cancelled.is_set():
        known.ended.wait(3)  # until its line to Ollama is closed
    with _installs_lock:
        if _whose() in _gone:
            raise AlreadyInstalling("This profile is being deleted.")
        known = _installs.get(_whose())
        if known is not None and known.running:
            if known.model_id == str(model.get("id")):
                return known
            raise AlreadyInstalling("Another model is being set up. Wait for it, or cancel it.")
        new = _installs[_whose()] = Install(model)
        new.start()
        return new


def current() -> Install | None:
    """The install under way, or one whose end nobody has seen."""

    with _installs_lock:
        known = _installs.get(_whose())
    if known is None or known.cancelled.is_set():
        return None
    return known if known.running or not known.told else None


def attempt(which: str) -> Install | None:
    """This one attempt, also when it is over by now."""

    with _installs_lock:
        known = _installs.get(_whose())
    return known if known is not None and known.attempt == which else None


def cancel(key: str, which: str | None = None) -> bool:
    """Ask the install of model ``key`` to stop. Returns whether one was running. ``which`` is
    the attempt that was on the screen: a later one of the same model goes on."""

    with _installs_lock:
        known = _installs.get(_whose())
    if known is None or known.model_id != key or which not in (None, known.attempt):
        return False
    return known.cancel()


def stop() -> None:
    """The profile goes away: nobody is left who could cancel what it was fetching."""

    with _installs_lock:
        _gone.add(_whose())
        known = _installs.pop(_whose(), None)
    if known is not None and not known.cancel():
        known.cancelled.set()


def not_gone(whose: str) -> None:
    """The profile could not be deleted after all."""

    with _installs_lock:
        _gone.discard(whose)


def _base_url() -> str:
    return get_settings().ollama_url.rstrip("/")


def engine_available() -> bool:
    """Whether there is an Ollama for Neo to talk to."""

    try:
        response = requests.get(f"{_base_url()}/api/tags", timeout=_REACHABILITY_TIMEOUT_SECONDS)
        return response.status_code == 200
    except requests.RequestException:
        return False


def installed_tags() -> set[str]:
    """Which models are already downloaded, so the interface can offer to use them."""

    try:
        response = requests.get(f"{_base_url()}/api/tags", timeout=_REACHABILITY_TIMEOUT_SECONDS)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        _LOG.debug("Could not list installed models: %s", exc)
        return set()

    tags: set[str] = set()
    for entry in payload.get("models") or []:
        name = entry.get("name") or entry.get("model")
        if name:
            tags.add(name)
            # Ollama answers to "qwen3:8b" and lists it as "qwen3:8b", but a catalog row
            # may name the default tag bare. Record both so either matches.
            if name.endswith(":latest"):
                tags.add(name.rsplit(":", 1)[0])
    return tags


def _human_bytes(value: float) -> str:
    if value >= 1e9:
        return f"{value / 1e9:.1f} GB"
    if value >= 1e6:
        return f"{value / 1e6:.0f} MB"
    return f"{value / 1e3:.0f} KB"


def _progress_message(status: str, completed: float, total: float) -> str:
    """Ollama's own status strings are jargon; these are not."""

    if total and completed:
        return f"Downloading {_human_bytes(completed)} of {_human_bytes(total)}"
    if "verif" in status or "sha" in status.lower():
        return "Checking the download is intact"
    if "manifest" in status:
        return "Looking the model up"
    if "extract" in status or "unpack" in status:
        return "Unpacking"
    return "Getting the model ready"


_BROKE_OFF = "The download broke off. Check that Ollama is running, then try again."
_NO_INTERNET = (
    "no such host", "dial tcp", "i/o timeout", "tls handshake", "network is unreachable",
    "connection re", "max retries", "unexpected eof", "no route to host", "stalled",
)


def _why_failed(error: str) -> str:
    """Ollama's own words name hosts, files and digests."""

    said = error.lower()
    if "no space left" in said or "not enough space" in said:
        return "The disk has no room left for this model. Free some, or choose a smaller one."
    if "newer version of ollama" in said:
        return "This model needs a newer Ollama. Update Ollama, then try again."
    if any(mark in said for mark in _NO_INTERNET):
        return (
            "Ollama could not reach the internet. Check your connection, then try again. "
            "What is here already is kept."
        )
    if "does not exist" in said or "not found" in said:
        return "Ollama does not offer this model any more. Choose another one."
    return "The download failed. Try again, or choose another model."


def _lines(response: requests.Response) -> Generator[bytes, None, None]:
    """The lines of the download as far as they come: Ollama may be quit meanwhile."""

    try:
        yield from response.iter_lines()
    except requests.RequestException as exc:
        _LOG.warning("The download of a model broke off: %s", exc)


def _pull(tag: str, cancel_event: threading.Event) -> Generator[Event, None, bool]:
    """Stream Ollama's pull, yielding progress. Returns True if the model is present."""

    # Ollama can be silent for minutes while it checks what it fetched. Cancelling hangs up at
    # once all the same, which is also what stops it.
    with (
        stoppable_http.mount(requests.Session()) as session,
        stoppable_http.watching(cancel_event.is_set) as watch,
    ):
        return (yield from _pulled(tag, cancel_event, session, watch))


def _pulled(
    tag: str, cancel_event: threading.Event, session: requests.Session,
    watch: stoppable_http.StopWatch | None,
) -> Generator[Event, None, bool]:
    if cancel_event.is_set():
        yield {"type": "cancelled", "message": "Download cancelled."}
        return False
    try:
        response = stoppable_http.send(
            session,
            f"{_base_url()}/api/pull",
            watch=watch,
            json={"model": tag, "stream": True},
            stream=True,
            timeout=_CHUNK_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        if cancel_event.is_set():
            yield {"type": "cancelled", "message": "Download cancelled."}
            return False
        _LOG.warning("The download of a model could not be started: %s", exc)
        yield {
            "type": "error",
            "message": "The download could not be started. Check that Ollama is running, "
            "then try again.",
        }
        return False

    last_percent = -1
    for line in _lines(response):
        if cancel_event.is_set():
            # Closing the connection is what actually stops Ollama pulling more of the
            # model -- returning from this generator without it would leave the
            # download running on Ollama's side with nothing left reading the stream.
            response.close()
            yield {"type": "cancelled", "message": "Download cancelled."}
            return False
        if not line:
            continue
        try:
            update = json.loads(line)
        except ValueError:
            continue

        if update.get("error"):
            _LOG.warning("Ollama could not download a model: %s", update["error"])
            yield {"type": "error", "message": _why_failed(str(update["error"]))}
            return False

        status = str(update.get("status") or "")
        completed = float(update.get("completed") or 0)
        total = float(update.get("total") or 0)
        percent = round(completed / total * 100) if total else None

        # Ollama reports progress far more often than a person can read it. Only send
        # an event when the number a user would see has actually changed.
        if percent is not None and percent == last_percent:
            continue
        if percent is not None:
            last_percent = percent

        yield {
            "type": "progress",
            "message": _progress_message(status, completed, total),
            "completed": completed,
            "total": total,
            "percent": percent,
        }

        if status == "success":
            return True

    if cancel_event.is_set():
        response.close()
        yield {"type": "cancelled", "message": "Download cancelled."}
        return False
    # The stream ended without saying so; trust what is actually on disk.
    if tag in installed_tags():
        return True
    yield {"type": "error", "message": _BROKE_OFF}
    return False


def _ensure_provider(registry: LLMRegistryService) -> dict[str, Any]:
    """Find the Ollama provider Neo should register into, creating one if needed."""

    base_url = _base_url()
    for provider in registry.list_providers():
        if provider.get("provider_type") != "ollama":
            continue
        if str(provider.get("base_url") or "").rstrip("/") == base_url:
            return provider

    return registry.create_provider(
        ProviderCreate(
            name="Ollama",
            provider_type="ollama",
            base_url=base_url,
            metadata={"created_by": "local_models"},
        )
    )


def _select_in_picker(tag: str) -> None:
    """Make the newly installed model the one the composer's dropdown shows.

    Best effort. The model is already downloaded and routed by this point, so failing
    to move a dropdown is not worth failing the install over -- the user can pick it
    themselves, and the message they get says so.
    """

    try:
        picker = LLMRegistry()
        configs, _ = picker.load()
        base = _base_url()
        match = next(
            (
                config
                for config in configs
                if config.model == tag and config.base_url.rstrip("/") == base and config.enabled
            ),
            None,
        )
        if match is not None:
            picker.select(match.id)
    except Exception as exc:  # noqa: BLE001 - a dropdown is not worth an install failure
        _LOG.warning("Could not move the model picker to %s: %s", tag, exc)


def install(
    model: dict[str, Any], cancel_event: threading.Event | None = None,
    settle: Callable[[], bool] | None = None,
) -> Generator[Event, None, None]:
    """Download ``model`` and make it the model Neo is using.

    A generator so the caller can stream each event as it happens: a multi-gigabyte
    download that reports nothing until it finishes reads as a hung screen. Never
    raises -- the caller is a streaming HTTP response, and an exception there would
    close the connection with nothing on screen to explain it.
    """

    name = model.get("display_name") or model.get("id") or "this model"
    tag = model.get("ollama")

    if not tag:
        yield {
            "type": "manual_only",
            "message": f"{name} has to be set up by hand. Neo can show you how.",
        }
        return

    yield {"type": "checking", "message": "Checking your computer is ready"}

    if not engine_available():
        # Not an error. Neo cannot install this itself -- it needs an administrator --
        # so this is the one point where the user may have to leave the app, and it
        # deserves explaining rather than reporting as a failure.
        gone = ollama_here.missing(_base_url())
        if gone:
            state = "is not installed yet. Install it, open it"
        elif gone is None:
            state = "does not answer. Check that it is installed and running"
        else:
            state = f"is not running. {ollama_here.how_to_open()}"
        yield {
            "type": "needs_engine",
            "message": (
                f"Neo runs local models through a free program called Ollama, which {state}, "
                "then come back to this page and try again."
            ),
            "download_url": None if gone is False else OLLAMA_DOWNLOAD_URL,
        }
        return

    if tag in installed_tags():
        yield {"type": "progress", "message": "Already downloaded", "percent": 100}
    else:
        yield {"type": "progress", "message": "Starting the download", "percent": 0}
        downloaded = yield from _pull(tag, cancel_event or threading.Event())
        if not downloaded:
            return

    if (settle is not None and not settle()) or (cancel_event and cancel_event.is_set()):
        yield {"type": "cancelled", "message": "Download cancelled."}
        return
    folder = active_profile_storage_dir.get()
    if folder and not Path(folder).is_dir():
        return  # A guest who left, or a profile deleted meanwhile.
    yield {"type": "registering", "message": f"Setting {name} up in Neo"}

    # Registration happens only after the download has succeeded, so a failed or
    # abandoned pull cannot leave a model registered that is not actually there.
    try:
        registry = LLMRegistryService()
        provider = _ensure_provider(registry)
        registry.discover_provider_models(provider["id"])
        # Two stores have to agree, and updating only one is worse than updating
        # neither: the composer's dropdown reads the legacy picker, while generation
        # resolves through the registry route. Setting the route alone would leave the
        # dropdown naming one model while a different one answered. This is the same
        # order the /llms/active/select route uses.
        _select_in_picker(tag)
        selected = registry.bind_picker_routes(tag, _base_url())
    except Exception:  # noqa: BLE001 - the download worked; say so honestly
        _LOG.exception("Could not register %s after downloading it", tag)
        yield {
            "type": "error",
            "message": (
                f"{name} downloaded, but Neo could not switch to it automatically. You "
                "can pick it from the model menu in the chat box."
            ),
        }
        return

    if selected:
        message = f"{name} is ready, and Neo is now using it."
    else:
        message = f"{name} is ready. Pick it from the model menu in the chat box to start using it."
    yield {"type": "done", "message": message, "model_id": model.get("id"), "tag": tag}
