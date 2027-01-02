"""Whose program is at the other end of a connection on this computer.

Every user of a computer can open an address of Neo's in their own browser. The icon, the small
window and the text selected in an app belong to the one who started Neo, so the system is asked
who is asking. The way there differs: Linux lists every connection with its user, a Mac tells a
user about their own programs only, and Windows knows in whose sign-in a program runs.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
from pathlib import Path

_LOG = logging.getLogger(__name__)


#: An address and a port.
End = tuple[str, int]


def is_mine(here: End, neo: End) -> bool:
    """Whether the program that holds ``here`` of the connection to ``neo`` is the same person's
    as Neo. Both ends count: two programs can have the same port, each to another server."""

    try:
        if sys.platform == "linux":
            return _linux(here, neo)
        if sys.platform == "darwin":
            return _mac(here, neo)
        if sys.platform == "win32":
            return _windows(here, neo)
    except (OSError, ValueError, subprocess.SubprocessError):
        _LOG.warning("connection_owner_unknown", exc_info=True)
    return False


def _as_a_number(address: str) -> int:
    """As Linux and Windows keep an address: its four bytes read by this computer."""

    return int.from_bytes(socket.inet_aton(address), sys.byteorder)


def _linux(here: End, neo: End) -> bool:
    lines = Path("/proc/net/tcp").read_text().splitlines()[1:]
    ends = [f"{_as_a_number(address):08X}:{port:04X}" for address, port in (here, neo)]
    return any(
        one[1:3] == ends and one[7] == str(os.getuid()) for one in map(str.split, lines)
    )


def _mac(here: End, neo: End) -> bool:
    found = subprocess.run(
        ["/usr/sbin/lsof", "-nP", "-a", "-u", str(os.getuid()), f"-iTCP:{here[1]}", "-Fn"],
        capture_output=True, text=True, timeout=5, check=False,
    ).stdout
    # Neo's own end of the connection is in the list too, the other way round.
    ends = (f"[{host}]:{port}" if ":" in host else f"{host}:{port}" for host, port in (here, neo))
    return f"n{'->'.join(ends)}" in found.splitlines()


def _windows(here: End, neo: End) -> bool:
    import ctypes
    from ctypes import byref, sizeof
    from ctypes.wintypes import DWORD

    class Row(ctypes.Structure):
        _fields_ = [(name, DWORD) for name in
                    ("state", "address", "port", "far_address", "far_port", "pid")]

    table, ask = None, ctypes.windll.iphlpapi.GetExtendedTcpTable
    size = DWORD(0)
    for _ in range(5):  # it can grow between the two questions
        answer = ask(table, byref(size), False, 2, 5, 0)
        if answer != 122:
            break
        table = ctypes.create_string_buffer(size.value)
    if answer or table is None:
        raise OSError(f"the connections could not be read ({answer})")
    count = DWORD.from_buffer(table).value
    rows = (Row * count).from_buffer(table, sizeof(DWORD))
    # A port stands in the lower half, its two bytes the other way round.
    ends = [part for address, port in (here, neo)
            for part in (_as_a_number(address), socket.htons(port))]
    pid = next((row.pid for row in rows if row.pid and ends == [
        row.address, row.port & 0xFFFF, row.far_address, row.far_port & 0xFFFF]), None)
    if pid is None:
        return False
    mine, theirs = DWORD(), DWORD()
    session = ctypes.windll.kernel32.ProcessIdToSessionId
    if not session(os.getpid(), byref(mine)) or not session(pid, byref(theirs)):
        raise OSError("the sign-in of a program could not be read")
    return mine.value == theirs.value


__all__ = ["is_mine"]
