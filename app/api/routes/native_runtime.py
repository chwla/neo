"""HTTP surface for Neo's built-in engine: status, install, rollback, and its model store.

Nothing here does authentication: ProfileSessionMiddleware in app/main.py gates every
/api path centrally. Installing needs ``native_runtime_enabled``; status is always
readable, so the interface can explain what is missing.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_base_settings
from app.services.native_runtime import installer
from app.services.native_runtime.paths import LockTimeout
from app.services.native_runtime.service import INSTALL_JOB, runtime_status

router = APIRouter(prefix="/native-runtime", tags=["native-runtime"])

_TURNED_OFF = "The built-in engine is turned off (NEO_NATIVE_RUNTIME_ENABLED)."


class InstallRequest(BaseModel):
    package: str | None = Field(default=None, max_length=64)


class ImportRequest(BaseModel):
    #: A GGUF file on this computer. Only read: it is copied into Neo's store.
    path: str = Field(min_length=1, max_length=4096)
    projector_path: str | None = Field(default=None, max_length=4096)


class SpeedCheckRequest(BaseModel):
    model: str = Field(min_length=1, max_length=200)


def _require_enabled() -> None:
    if not get_base_settings().native_runtime_enabled:
        raise HTTPException(status_code=409, detail=_TURNED_OFF)


@router.get("")
def status() -> dict:
    return runtime_status()


@router.post("/install")
def install(request: InstallRequest | None = None) -> dict:
    """Start installing the pinned engine in the background; poll GET /install."""

    _require_enabled()
    try:
        return INSTALL_JOB.start(request.package if request else None)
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
    from app.services.local_models import store

    return {"models": store.list_models(), "home": str(store.models_root())}


@router.post("/models/import")
def import_model(request: ImportRequest) -> dict:
    """Start copying a GGUF file into Neo's store; poll GET /models/import."""

    from app.services.local_models.imports import IMPORT_JOB

    _require_enabled()
    try:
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
    current = supervisor_module._SUPERVISOR
    if current is not None:
        path = store.model_path(entry)
        for instance in current.running():
            if instance.config.model == path:
                if instance.active:
                    raise HTTPException(status_code=409,
                                        detail="That model is answering right now; try again.")
                current.stop(instance, reason="model deleted")
    try:
        store.delete(model_id)
    except (store.StoreError, LockTimeout) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": model_id}
