"""Whether the built-in engine runs models on this computer's GPU or its processor.

The engine's own ``--list-devices``, kept with its install record, says what it can use.
On that:

* Apple Silicon runs on the GPU, which shares the computer's memory;
* a separate graphics card is used;
* graphics built into an Intel or AMD processor are not, unless the speed check found
  them faster here: they share the processor's memory and are often no quicker;
* with nothing else, the processor.

The choice in Settings, or ``native_device``, overrides this, and a model whose memory ran
out on the GPU is moved to the processor for a while (``residency``).
"""

from __future__ import annotations

import platform
import re
import sys
from dataclasses import dataclass

from app.services.native_runtime import host

#: Graphics that are part of the processor, as Vulkan names them.
_INTEGRATED = re.compile(
    r"\b(?:iris|uhd|hd graphics|radeon\s*(?:\(tm\))?\s*graphics|vega \d{1,2}\b(?! ?\d)"
    r"|radeon\s*(?:\(tm\))?\s*\d{3}m)\b|^intel(?!.*\barc\b)",
    re.IGNORECASE,
)
#: Software renderers: a processor pretending to be a GPU.
_SOFTWARE = re.compile(r"llvmpipe|swiftshader|lavapipe|basic render", re.IGNORECASE)
#: Device kinds that are not GPUs (the CPU's own maths library, a remote engine).
_NOT_GPUS = frozenset({"blas", "cpu", "rpc", "accelerate"})

_CACHE: dict[str, tuple[Accelerator, ...]] = {}


@dataclass(frozen=True)
class Accelerator:
    name: str
    description: str
    backend: str
    total_mib: int | None
    #: Shares the computer's memory instead of having its own.
    integrated: bool


def classify(devices: list[host.Device]) -> tuple[Accelerator, ...]:
    """The GPUs among the devices the engine listed."""

    return tuple(
        Accelerator(
            name=device.name, description=device.description, backend=device.backend,
            total_mib=device.total_mib,
            integrated=device.backend == "metal" or bool(_INTEGRATED.search(device.description)),
        )
        for device in devices
        if device.backend not in _NOT_GPUS and not _SOFTWARE.search(device.description)
    )


def found() -> tuple[Accelerator, ...]:
    """The GPUs the installed engine found; empty when there are none or it is not installed."""

    from app.services.native_runtime import installer

    install_id = str(installer.read_current().get("install_id") or "")
    if not install_id:
        return ()
    if install_id not in _CACHE:
        record = installer.read_record(installer.install_dir(install_id)) or {}
        listed = []
        for item in record.get("devices") or []:
            if isinstance(item, dict) and item.get("name"):
                listed.append(host.Device(
                    name=str(item["name"]), description=str(item.get("description") or ""),
                    total_mib=item.get("total_mib"), free_mib=item.get("free_mib"),
                ))
        _CACHE[install_id] = classify(listed)
    return _CACHE[install_id]


def apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine().lower() in {"arm64", "aarch64"}


def unified_memory() -> bool:
    """Whether a model on the GPU still takes the computer's own memory."""

    return apple_silicon() or all(gpu.integrated for gpu in found())


def setting() -> str:
    """``auto``, ``gpu`` or ``cpu``, as chosen in Settings or the environment."""

    from app.services.local_models import preferences

    return preferences.engine_option("device")["value"] or "auto"


def choose(model_id: str | None = None) -> tuple[str, str]:
    """(``gpu`` | ``cpu``, why) for a model that has not failed here."""

    wanted = setting()
    gpus = found()
    if wanted == "cpu":
        return "cpu", "chosen"
    if wanted == "gpu":
        return ("gpu", "chosen") if gpus or apple_silicon() else ("cpu", "no_gpu")
    if apple_silicon():
        return "gpu", "apple_silicon"
    if any(not gpu.integrated for gpu in gpus):
        return "gpu", "graphics_card"
    if not gpus:
        return "cpu", "no_gpu"
    from app.services.native_runtime import calibration

    if calibration.preferred_device(model_id) == "gpu":
        return "gpu", "speed_check"
    return "cpu", "integrated_graphics"
