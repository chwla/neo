"""How short of memory this computer already is, whatever a model would add.

A model can fit a computer on paper while its other programs are already being written to
disk to make room for each other. Running it then is slow for everything, so suggestions
are made for the memory that is really spare.
"""

from __future__ import annotations

import platform
import re
import subprocess
from dataclasses import dataclass, replace
from typing import Any

from app.services.local_models import probe
from app.services.local_models.types import Machine
from app.services.provider_runtime.memory_budget import system_memory

#: Swap in use below this share of memory is ordinary: idle programs, long forgotten.
SWAPPING_SHARE = 0.10
#: The most that swap in use takes off what a model may have. Part of it is idle too.
MOST_TAKEN_SHARE = 0.25


@dataclass(frozen=True)
class Pressure:
    total_gb: float
    available_gb: float
    swap_used_gb: float
    level: str  # normal, tight or critical

    @property
    def swapping(self) -> bool:
        return bool(self.total_gb) and self.swap_used_gb >= self.total_gb * SWAPPING_SHARE

    def as_dict(self) -> dict[str, Any]:
        return {
            "available_gb": round(self.available_gb, 1),
            "swap_used_gb": round(self.swap_used_gb, 1),
            "level": self.level,
            "swapping": self.swapping,
            "note": self.note(),
        }

    def note(self) -> str:
        if self.swapping:
            return (
                "This computer is already keeping some programs' memory on disk, so Neo "
                "suggests models that leave more room."
            )
        if self.level != "normal":
            return "Memory is short right now. Closing some apps keeps a model quick."
        return ""


def read() -> Pressure:
    memory = system_memory(fresh=True)
    swap, kernel_level = 0.0, 1
    system = platform.system()
    if system == "Darwin":
        swap, kernel_level = _macos()
    elif system == "Linux" and probe._cgroup_memory_limit_gb() is None:
        info = probe._parse_meminfo()
        swap = max(0.0, info.get("SwapTotal", 0.0) - info.get("SwapFree", 0.0))
    level = "normal"
    if memory.critical or kernel_level >= 4:
        level = "critical"
    elif kernel_level >= 2 or (memory.total_gb and memory.available_gb < memory.headroom_gb):
        level = "tight"
    return Pressure(memory.total_gb, memory.available_gb, swap, level)


def _macos() -> tuple[float, int]:
    """Swap in use in GB, and the kernel's own pressure level (1 normal, 2 warn, 4 critical)."""

    try:
        answer = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "vm.swapusage", "kern.memorystatus_vm_pressure_level"],
            capture_output=True, text=True, timeout=2, check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0.0, 1
    used = re.search(r"used = ([\d.]+)([MG])", answer)
    level = re.search(r"^(\d)$", answer, re.MULTILINE)
    gigabytes = float(used[1]) / (1024 if used[2] == "M" else 1) if used else 0.0
    return gigabytes, int(level[1]) if level else 1


def spare(machine: Machine, pressure: Pressure) -> Machine:
    """``machine`` with the memory its other programs already lack taken off what a model
    may use. A graphics card's own memory is not affected."""

    if not pressure.swapping or (
        machine.accelerator != "cpu" and machine.has_gpu and not machine.unified_memory
    ):
        return machine
    taken = min(pressure.swap_used_gb, pressure.total_gb * MOST_TAKEN_SHARE)
    return replace(machine, usable_memory_gb=max(0.0, machine.usable_memory_gb - taken))
