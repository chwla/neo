"""HTTP surface for Neo's built-in engine: status, install, rollback, and its models.

Nothing here does authentication: ProfileSessionMiddleware in app/main.py gates every
/api path centrally. Installing needs ``native_runtime_enabled``; status is always
readable, so the interface can explain what is missing.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.core.config import get_base_settings
from app.services.llm_registry.engines import NATIVE_ENGINE_KEY
from app.services.native_runtime import installer
from app.services.native_runtime.paths import LockTimeout
from app.services.native_runtime.service import INSTALL_JOB, runtime_status
from app.services.provider_runtime import scheduler

router = APIRouter(prefix="/native-runtime", tags=["native-runtime"])

#: How long removing a model waits for background work on it to stop.
BACKGROUND_STOPS_SECONDS = 5.0
_TURNED_OFF = "The built-in engine is turned off (NEO_NATIVE_RUNTIME_ENABLED)."


class InstallRequest(BaseModel):
    package: str | None = Field(default=None, max_length=64)
    #: The engine's archive on this computer, for one without internet. It has to match the
    #: pinned fingerprint exactly, like a download.
    path: str | None = Field(default=None, max_length=4096)


class ImportRequest(BaseModel):
    #: A GGUF file on this computer. Only read: it is copied into Neo's store.
    path: str = Field(min_length=1, max_length=4096)
    projector_path: str | None = Field(default=None, max_length=4096)


class DownloadRequest(BaseModel):
    #: A model in Neo's catalogue. Nothing else can be downloaded.
    model_id: str = Field(min_length=1, max_length=240)
    #: The id of the licence the user has just accepted, for a model with its own terms.
    accept_licence: str | None = Field(default=None, max_length=120)


class LocationRequest(BaseModel):
    #: A folder for new models; null goes back to Neo's own.
    path: str | None = Field(default=None, max_length=4096)


class SetupRequest(DownloadRequest):
    #: Make it this profile's chat model once it is ready.
    use: bool = True


class FinishRequest(BaseModel):
    #: Also when another model was chosen by hand since setup began.
    switch: bool = False


class PreferencesRequest(BaseModel):
    auto_resume: bool | None = None
    device: Literal["auto", "gpu", "cpu"] | None = None
    keep_alive: Literal["auto", "5m", "30m", "2h", "-1"] | None = None


class SpeedCheckRequest(BaseModel):
    model: str = Field(min_length=1, max_length=200)


def _require_enabled() -> None:
    if not get_base_settings().native_runtime_enabled:
        raise HTTPException(status_code=409, detail=_TURNED_OFF)


@router.get("")
def status() -> dict:
    return runtime_status()


@router.get("/setup")
def setup_status() -> dict:
    """How far setting up local AI is in this profile."""

    from app.services.local_models import setup, store

    try:
        return setup.status()
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/setup")
def start_setup(request: SetupRequest) -> dict:
    """Download a model with everything it needs: the engine, and the memory search model."""

    from app.services.local_models import setup, store
    from app.services.local_models.downloads import DownloadError, LicenceRequired

    _require_enabled()
    begin = setup.start if request.use else setup.get_model
    try:
        return begin(request.model_id, request.accept_licence)
    except LicenceRequired as exc:
        raise _licence_required(exc) from exc
    except (setup.SetupError, DownloadError, store.StoreError, LockTimeout, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/setup/later")
def setup_later() -> dict:
    """Do not open the setup screen by itself in this profile any more."""

    from app.services.local_models import setup

    _require_enabled()
    return setup.later()


@router.post("/setup/forget")
def forget_setup() -> dict:
    """This profile no longer waits for the model it asked for. Downloads are not touched."""

    from app.services.local_models import setup

    _require_enabled()
    return setup.forget()


@router.post("/setup/finish")
def finish_setup(request: FinishRequest) -> dict:
    """Have the model answer once, then make it this profile's chat model."""

    from app.services.local_models import setup, store

    _require_enabled()
    try:
        return setup.finish(request.switch)
    except (setup.SetupError, store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.put("/preferences")
def set_preferences(request: PreferencesRequest) -> dict:
    """How downloads and the engine behave, for everyone on this computer."""

    from app.services.local_models import preferences
    from app.services.local_models.downloads import DOWNLOADS
    from app.services.native_runtime import residency

    _require_enabled()
    changes = request.model_dump(include={"device", "keep_alive"}, exclude_none=True)
    try:
        if request.auto_resume is not None:
            DOWNLOADS.set_auto_resume(request.auto_resume)
        if changes:
            preferences.save(**changes)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="That could not be saved.") from exc
    if "device" in changes:
        residency.device_changed()
    kept = preferences.load()
    return {name: kept[name] for name in ("auto_resume", "device", "keep_alive")}


def _licence_required(exc) -> HTTPException:
    detail = {"code": "licence_required", "message": str(exc), "licence": exc.licence}
    return HTTPException(status_code=409, detail=detail)


@router.post("/install")
def install(request: InstallRequest | None = None) -> dict:
    """Start installing the pinned engine in the background; poll GET /install."""

    _require_enabled()
    request = request or InstallRequest()
    source = None
    if request.path:
        source = Path(request.path.strip()).expanduser()
        if not source.is_absolute() or not source.is_file():
            raise HTTPException(status_code=400, detail="There is no file at that path.")
    try:
        return INSTALL_JOB.start(request.package, source)
    except installer.InstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/install")
def install_progress() -> dict:
    return INSTALL_JOB.snapshot()


@router.post("/install/cancel")
def cancel_install() -> dict:
    return {"cancelled": INSTALL_JOB.cancel()}


@router.post("/rollback")
def rollback() -> dict:
    """Go back to the previous engine build. Running models keep theirs until restarted."""

    _require_enabled()
    if INSTALL_JOB.running():
        raise HTTPException(status_code=409, detail="An engine install is running.")
    try:
        current = installer.rollback(lock_timeout=5.0)
    except LockTimeout as exc:
        raise HTTPException(status_code=409, detail="Another Neo is changing the engine.") from exc
    except installer.InstallError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"install_id": current.get("install_id"), "previous": current.get("previous")}


#: The licences of the engine Neo downloads, kept beside Neo's own LICENSE and NOTICE.
NOTICES = Path(__file__).resolve().parents[3] / "THIRD_PARTY_NOTICES.md"


@router.get("/notices")
def notices() -> dict:
    """The engine's third-party licences, for Settings. Readable with the engine off."""

    try:
        return {"text": NOTICES.read_text(encoding="utf-8")}
    except OSError as exc:
        raise HTTPException(
            status_code=404, detail="The licences are in THIRD_PARTY_NOTICES.md in Neo's folder."
        ) from exc


@router.post("/speed-check")
def start_speed_check(request: SpeedCheckRequest) -> dict:
    """Measure a model on this computer's processor and GPU; poll GET /speed-check."""

    from app.services.native_runtime.calibration import CALIBRATION_JOB

    _require_enabled()
    try:
        return CALIBRATION_JOB.start(request.model)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/speed-check")
def speed_check() -> dict:
    from app.services.native_runtime import calibration

    return {"job": calibration.CALIBRATION_JOB.snapshot(), "results": calibration.results()}


@router.post("/speed-check/cancel")
def cancel_speed_check() -> dict:
    from app.services.native_runtime.calibration import CALIBRATION_JOB

    return {"cancelled": CALIBRATION_JOB.cancel()}


@router.get("/models")
def models() -> dict:
    """The stored models, what this profile uses each for, and the disk space they take."""

    from app.services.llm_registry.features import used_for
    from app.services.local_models import store
    from app.services.local_models.downloads import DOWNLOADS

    try:
        entries = store.list_models()
        place = store.current_home()
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    used = used_for()
    shown = [{**entry, "total_bytes": store.total_bytes(entry), "available": store.available(entry),
              "folder": str(store.entry_folder(entry)), "used_for": used.get(entry["id"], [])}
             for entry in entries]
    return {
        "models": shown,
        "home": str(store.models_root()),
        "disk": {
            "location": str(place), "default_location": str(store.models_root()),
            "location_available": place == store.models_root() or place.is_dir(),
            "free_bytes": store.free_bytes(place),
            "models_bytes": sum(entry["total_bytes"] for entry in shown),
            "unfinished_bytes": DOWNLOADS.partial_bytes(),
        },
    }


@router.put("/models/location")
def set_location(request: LocationRequest) -> dict:
    """Where new models go. Models already stored stay where they are."""

    from app.services.local_models import store

    _require_enabled()
    try:
        return {"location": str(store.set_location(request.path))}
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


_GOALS = Query(["chat"], description="What the model is for; repeat it for several.")


@router.get("/catalogue")
def catalogue(goal: list[str] = _GOALS, fresh: bool = Query(False)) -> dict:
    """Models Neo can download, judged for this computer, and the three to choose from."""

    from app.services.local_models import store
    from app.services.local_models.service import LocalModelsService

    try:
        return LocalModelsService().native_catalogue(goals=goal, fresh=fresh)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/downloads")
def downloads() -> dict:
    from app.services.local_models.downloads import DOWNLOADS

    return {"downloads": DOWNLOADS.snapshot()}


@router.get("/downloads/events")
async def download_events() -> StreamingResponse:
    """The downloads and the engine's install as they change (SSE). Ends once nothing runs."""

    from app.core import shutdown
    from app.services.local_models.downloads import DOWNLOADS

    async def stream():
        last, sent = None, 0.0
        while not shutdown.requested():
            items = await asyncio.to_thread(DOWNLOADS.snapshot)
            engine = INSTALL_JOB.snapshot()
            data = json.dumps({"downloads": items, "install": engine})
            if data != last:
                last, sent = data, time.monotonic()
                yield f"data: {data}\n\n"
            elif time.monotonic() - sent > 15:
                sent = time.monotonic()
                yield ": keep-alive\n\n"
            if engine["state"] != "running" and not any(
                item["state"] in ("queued", "downloading", "verifying") for item in items
            ):
                break
            await asyncio.sleep(0.5)
        yield "event: end\ndata: {}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/downloads")
def start_download(request: DownloadRequest) -> dict:
    """Download a catalogue model, or resume the download there already is."""

    from app.services.local_models import store
    from app.services.local_models.downloads import DOWNLOADS, DownloadError, LicenceRequired

    _require_enabled()
    try:
        return DOWNLOADS.start(request.model_id, accept_licence=request.accept_licence)
    except LicenceRequired as exc:
        raise _licence_required(exc) from exc
    except (DownloadError, store.StoreError, LockTimeout, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/downloads/{download_id}/{action}")
def change_download(download_id: str, action: str) -> dict:
    """``pause``, ``resume`` or ``cancel`` (which removes what was downloaded)."""

    from app.services.local_models import store
    from app.services.local_models.downloads import DOWNLOADS, DownloadError

    _require_enabled()
    actions = {"pause": DOWNLOADS.pause, "resume": DOWNLOADS.resume, "cancel": DOWNLOADS.cancel}
    if action not in actions:
        raise HTTPException(status_code=404, detail="There is no such action.")
    try:
        return actions[action](download_id)
    except (DownloadError, store.StoreError, LockTimeout, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/models/import")
def import_model(request: ImportRequest) -> dict:
    """Start copying a GGUF file into Neo's store; poll GET /models/import.

    The engine tries the model before it is added, so it is installed first if need be.
    """

    from app.services.local_models import setup
    from app.services.local_models.imports import IMPORT_JOB

    _require_enabled()
    try:
        setup.ensure_engine()
        return IMPORT_JOB.start(request.path, request.projector_path)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/models/import")
def import_progress() -> dict:
    from app.services.local_models.imports import IMPORT_JOB

    return IMPORT_JOB.snapshot()


@router.post("/models/import/cancel")
def cancel_import() -> dict:
    from app.services.local_models.imports import IMPORT_JOB

    return {"cancelled": IMPORT_JOB.cancel()}


@router.delete("/models/{model_id}")
def delete_model(model_id: str) -> dict:
    """Stop the model if it is running, then remove it from Neo's store."""

    from app.services.local_models import store
    from app.services.native_runtime import supervisor as supervisor_module

    _require_enabled()
    try:
        entry = store.get(model_id)
    except store.StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if entry is None:
        raise HTTPException(status_code=404, detail="That model is not in Neo's store.")

    def release(marked: dict) -> None:
        # Runs once the model is marked, so no new request can start it meanwhile.
        current = supervisor_module._SUPERVISOR
        path = store.model_path(marked)
        using = [i for i in current.running() if i.config.model == path] if current else []
        # Work nobody waits for, such as reading ahead, gives way; an answer does not.
        with scheduler.foreground(NATIVE_ENGINE_KEY):
            end = time.monotonic() + BACKGROUND_STOPS_SECONDS
            while any(instance.active or instance.waiting for instance in using):
                if time.monotonic() > end:
                    raise store.StoreError("That model is answering right now; try again.")
                time.sleep(0.05)
            for instance in using:
                current.stop(instance, reason="model deleted")

    try:
        store.delete(model_id, release)
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": model_id}
