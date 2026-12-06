"""Which engine package suits this computer, whether it can run here, and what it can use.

Nothing is guessed from marketing names: the operating system and processor decide the
package, a few checks decide whether its binaries can start at all, and the engine's
own ``--list-devices`` reports the accelerators it actually found.
"""

from __future__ import annotations

import ctypes.util
import os
import platform
import re
import sys
from dataclasses import dataclass

from app.services.native_runtime.manifest import Package, load

_ARCH = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}


def host() -> tuple[str, str]:
    """(``darwin`` | ``linux`` | ``windows``, ``arm64`` | ``x86_64``)."""

    system = "windows" if os.name == "nt" else "darwin" if sys.platform == "darwin" else "linux"
    machine = platform.machine().lower()
    if system == "darwin" and machine == "x86_64" and _rosetta():
        machine = "arm64"
    return system, _ARCH.get(machine, machine)


def _rosetta() -> bool:
    """An x86-64 Python on Apple Silicon: the arm64 engine is still the right one."""

    try:
        import subprocess

        out = subprocess.run(
            ["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return out.stdout.strip() == "1"
    except (OSError, ValueError):
        return False


def candidates() -> list[Package]:
    """Packages for this computer, best first. Empty when there is none."""

    system, arch = host()
    packages = load().packages
    names: list[str] = []
    if system == "darwin":
        names = ["macos-arm64"] if arch == "arm64" else ["macos-x64"]
    elif system == "windows" and arch == "x86_64":
        names = ["win-vulkan-x64", "win-cpu-x64"]
    elif system == "linux" and arch == "x86_64":
        names = (["ubuntu-vulkan-x64"] if _has_vulkan_loader() else []) + ["ubuntu-x64"]
    elif system == "linux" and arch == "arm64":
        names = ["ubuntu-arm64"]
    return [packages[name] for name in names if name in packages]


def _has_vulkan_loader() -> bool:
    return ctypes.util.find_library("vulkan") is not None


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def preflight(package: Package) -> list[str]:
    """Why this package's binaries cannot start here, in words a person can act on."""

    problems: list[str] = []
    system, arch = host()
    if (package.os, package.arch) != (system, arch):
        problems.append(
            f"This engine package is for {package.os} {package.arch}, not this computer."
        )
        return problems
    if system == "darwin" and package.min_os:
        current = platform.mac_ver()[0]
        if current and _version_tuple(current) < _version_tuple(package.min_os):
            problems.append(
                f"The built-in engine needs macOS {package.min_os} or later; "
                f"this Mac has {current}."
            )
    if system == "linux":
        libc, version = platform.libc_ver()
        if libc != "glibc":
            problems.append("The built-in engine needs a glibc-based Linux (it was not found).")
        elif _version_tuple(version) < (2, 34):
            problems.append(
                "Your Linux system is too old for the built-in engine "
                f"(needs glibc 2.34, has {version})."
            )
        for library, why in (("ssl", "OpenSSL 3 (libssl.so.3)"), ("gomp", "OpenMP (libgomp.so.1)")):
            found = ctypes.util.find_library(library)
            if found is None or (library == "ssl" and not found.endswith(".so.3")):
                problems.append(f"The built-in engine needs {why}, which is not installed.")
    return problems


@dataclass(frozen=True)
class Device:
    name: str
    description: str
    total_mib: int | None
    free_mib: int | None

    @property
    def backend(self) -> str:
        """``metal``, ``vulkan``, ``cuda``, ``blas``... from the device name."""

        prefix = re.match(r"[A-Za-z]+", self.name)
        kind = (prefix.group(0) if prefix else self.name).lower()
        return {"mtl": "metal"}.get(kind, kind)


_DEVICE_LINE = re.compile(
    r"^\s*(?P<name>[A-Za-z][\w-]*\d*):\s*(?P<desc>.*?)"
    r"(?:\s*\((?P<total>\d+)\s*MiB,\s*(?P<free>\d+)\s*MiB free\))?\s*$"
)


def parse_devices(text: str) -> list[Device]:
    """The devices ``llama-server --list-devices`` printed, in its order."""

    devices: list[Device] = []
    listing = False
    for line in text.splitlines():
        if line.strip().lower().startswith("available devices"):
            listing = True
            continue
        if not listing or not line.strip():
            continue
        match = _DEVICE_LINE.match(line)
        if not match:
            continue
        devices.append(
            Device(
                name=match.group("name"),
                description=match.group("desc").strip(),
                total_mib=int(match.group("total")) if match.group("total") else None,
                free_mib=int(match.group("free")) if match.group("free") else None,
            )
        )
    return devices
