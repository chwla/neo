"""Who a process id belongs to right now: its start time and executable.

A pid alone names whatever process holds it today, which after a reboot or a long
uptime can be anything. The engine's records keep the start time and the executable
too, and a process is treated as Neo's only when all three still match. Anything else
is somebody else's, and is never signalled.
"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

from app.core.paths import IS_WINDOWS


@dataclass(frozen=True)
class Identity:
    pid: int
    start: str
    exe: str

    def as_dict(self) -> dict:
        return {"pid": self.pid, "start": self.start, "exe": self.exe}


def identity(pid: int) -> Identity | None:
    """The identity of a live process, or None when it is gone or cannot be read."""

    if pid <= 0:
        return None
    try:
        if IS_WINDOWS:
            return _windows(pid)
        if sys.platform == "darwin":
            return _darwin(pid)
        return _linux(pid)
    except (OSError, ValueError, AttributeError):
        return None


def matches(record: dict | None) -> bool:
    """Whether a recorded identity is still the same live process."""

    if not isinstance(record, dict):
        return False
    try:
        current = identity(int(record.get("pid") or 0))
    except (TypeError, ValueError):
        return False
    return (
        current is not None
        and current.start == str(record.get("start"))
        and os.path.normcase(current.exe) == os.path.normcase(str(record.get("exe") or ""))
    )


def _darwin(pid: int) -> Identity | None:
    from app.services.isolation import procs

    found = procs.identity(pid)
    if found is None:
        return None
    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    buffer = ctypes.create_string_buffer(4096)
    size = lib.proc_pidpath(ctypes.c_int(pid), buffer, ctypes.c_uint32(len(buffer)))
    if size <= 0:
        return None
    exe = os.path.realpath(buffer.value.decode("utf-8", "replace"))
    return Identity(pid, f"{found.start_sec}.{found.start_usec:06d}", exe)


def _linux(pid: int) -> Identity | None:
    with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
        stat = handle.read()
    # The command name is in parentheses and may itself contain spaces or ")".
    fields = stat[stat.rindex(")") + 2 :].split()
    start = fields[19]  # field 22 overall: start time in clock ticks since boot
    exe = os.path.realpath(os.readlink(f"/proc/{pid}/exe"))
    return Identity(pid, start, exe)


def _windows(pid: int) -> Identity | None:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        creation, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exited),
            ctypes.byref(kernel_time), ctypes.byref(user_time),
        ):
            return None
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        start = str((creation.dwHighDateTime << 32) | creation.dwLowDateTime)
        return Identity(pid, start, os.path.realpath(buffer.value))
    finally:
        kernel.CloseHandle(handle)


def memory(pid: int) -> dict[str, int] | None:
    """What a process holds in memory, in bytes, or None when it cannot be read.

    ``resident`` is everything in RAM for it, including model weights mapped from disk;
    ``private`` is what only it holds and the system would have to swap out (macOS:
    physical footprint, Linux: anonymous memory, Windows: private bytes).
    """

    try:
        if IS_WINDOWS:
            return _windows_memory(pid)
        if sys.platform == "darwin":
            return _darwin_memory(pid)
        return _linux_memory(pid)
    except (OSError, ValueError, AttributeError):
        return None


def _darwin_memory(pid: int) -> dict[str, int] | None:
    class RusageInfoV0(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
            (name, ctypes.c_uint64)
            for name in (
                "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
                "wired_size", "resident_size", "phys_footprint", "start_abstime", "exit_abstime",
            )
        ]

    lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    info = RusageInfoV0()
    if lib.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(0), ctypes.byref(info)) != 0:
        return None
    return {"resident": int(info.resident_size), "private": int(info.phys_footprint)}


def locked_memory() -> int | None:
    """macOS: what the whole computer keeps locked in memory, in bytes."""

    from app.services.local_models import probe

    if sys.platform != "darwin":
        return None
    return probe.macos_locked_bytes()


def _linux_memory(pid: int) -> dict[str, int] | None:
    values: dict[str, int] = {}
    with open(f"/proc/{pid}/status", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            name, _, rest = line.partition(":")
            if name in {"VmRSS", "RssAnon", "RssShmem"}:
                values[name] = int(rest.split()[0]) * 1024
    if "VmRSS" not in values:
        return None
    private = values.get("RssAnon", values["VmRSS"]) + values.get("RssShmem", 0)
    return {"resident": values["VmRSS"], "private": private}


def _windows_memory(pid: int) -> dict[str, int] | None:
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                "PagefileUsage", "PeakPagefileUsage", "PrivateUsage",
            )
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        if not kernel.K32GetProcessMemoryInfo(
            wintypes.HANDLE(handle), ctypes.byref(counters), counters.cb
        ):
            return None
        return {"resident": int(counters.WorkingSetSize), "private": int(counters.PrivateUsage)}
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))
