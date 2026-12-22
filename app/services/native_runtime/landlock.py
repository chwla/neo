"""Linux Landlock for the engine: what it may read, write, execute and bind.

Standard library only, and nothing from Neo is imported: the lifeline (``lifeline.py``)
loads this file by path and applies the rules in the engine's process just before it
becomes ``llama-server``, and Neo itself uses it to ask what the kernel supports.

Landlock is an allowlist. Once applied, the engine (and anything it could start):

* reads and executes only the system's programs and libraries, ``/etc``, ``/proc``,
  ``/sys``, its own runtime folder, the model files it was given and its key file;
* writes only its own temporary folder and a few devices (``/dev/null``, the GPU's
  render nodes);
* on kernel 6.7 or later (Landlock ABI 4) may bind only its own port and connect to
  nothing over TCP;
* on kernel 6.12 or later (ABI 6) cannot reach abstract Unix sockets or signal
  processes outside its own sandbox.

Landlock cannot stop a program connecting to a Unix socket that has a path (measured: a
confined probe still reached one), and such a socket can be powerful (Docker's, for
one). So a small seccomp filter goes on top: the engine cannot create a Unix-domain
socket at all, nor set up io_uring, which could create one around the filter. The
engine needs neither.

Older kernels get what they support, and :func:`describe` says exactly what that is.
"""

from __future__ import annotations

import ctypes
import errno
import os
import platform
import sys

# The same numbers on x86-64 and arm64 (they are in the shared syscall table).
_SYS_CREATE, _SYS_ADD_RULE, _SYS_RESTRICT = 444, 445, 446
_CREATE_RULESET_VERSION = 1 << 0
_RULE_PATH_BENEATH, _RULE_NET_PORT = 1, 2
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2

EXECUTE = 1 << 0
WRITE_FILE = 1 << 1
READ_FILE = 1 << 2
READ_DIR = 1 << 3
REMOVE_DIR = 1 << 4
REMOVE_FILE = 1 << 5
MAKE_CHAR = 1 << 6
MAKE_DIR = 1 << 7
MAKE_REG = 1 << 8
MAKE_SOCK = 1 << 9
MAKE_FIFO = 1 << 10
MAKE_BLOCK = 1 << 11
MAKE_SYM = 1 << 12
REFER = 1 << 13  # ABI 2
TRUNCATE = 1 << 14  # ABI 3
IOCTL_DEV = 1 << 15  # ABI 5

NET_BIND_TCP = 1 << 0  # ABI 4
NET_CONNECT_TCP = 1 << 1  # ABI 4
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0  # ABI 6
SCOPE_SIGNAL = 1 << 1  # ABI 6

#: Rights that may be granted on a file (the rest only make sense on a folder).
FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE | IOCTL_DEV
READ = READ_FILE | READ_DIR
READ_EXEC = READ | EXECUTE
#: Everything for the one folder the engine may write.
WRITE_TREE = (
    READ | WRITE_FILE | REMOVE_DIR | REMOVE_FILE | MAKE_DIR | MAKE_REG | MAKE_SYM
    | MAKE_SOCK | MAKE_FIFO | REFER | TRUNCATE
)
DEVICE = READ_FILE | WRITE_FILE | IOCTL_DEV

#: Read and execute: where programs and the libraries they load live.
SYSTEM_EXEC = ("/usr", "/lib", "/lib32", "/lib64", "/libx32", "/bin", "/sbin")
#: Read only: the dynamic loader's cache, CPU and GPU facts, Vulkan's driver lists.
SYSTEM_READ = ("/etc", "/proc", "/sys", "/usr/share/vulkan")
#: Devices the engine may open read-write. ``/dev/dri`` holds the GPU's render nodes.
DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/dri")


class LandlockError(OSError):
    pass


def _fs_rights(abi: int) -> int:
    rights = (1 << 13) - 1  # ABI 1: EXECUTE .. MAKE_SYM
    if abi >= 2:
        rights |= REFER
    if abi >= 3:
        rights |= TRUNCATE
    if abi >= 5:
        rights |= IOCTL_DEV
    return rights


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _supported_machine() -> bool:
    return sys.platform.startswith("linux") and platform.machine().lower() in (
        "x86_64", "amd64", "aarch64", "arm64",
    )


def abi_version() -> tuple[int, str]:
    """(Landlock ABI version, why 0). 0 means Landlock cannot be used here."""

    if not _supported_machine():
        return 0, "Landlock is only used on Linux x86-64 and arm64"
    try:
        libc = _libc()
        libc.syscall.restype = ctypes.c_long
        version = libc.syscall(ctypes.c_long(_SYS_CREATE), None, ctypes.c_size_t(0),
                               ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except (OSError, AttributeError) as exc:
        return 0, f"the C library could not be used ({exc})"
    if version >= 1:
        return int(version), ""
    code = ctypes.get_errno()
    if code == errno.ENOSYS:
        return 0, "this kernel has no Landlock (it needs Linux 5.13 or later)"
    if code == errno.EOPNOTSUPP:
        return 0, "Landlock is built into this kernel but turned off at boot"
    if code == errno.EPERM:
        return 0, "a container or security policy blocks Landlock"
    return 0, f"Landlock is unavailable ({errno.errorcode.get(code, code)})"


def describe(abi: int, sockets: bool = True) -> dict:
    """What a ruleset at this ABI confines, in words for the engine status.

    ``sockets``: whether the filter against Unix-domain sockets is on too.
    """

    confined = [
        "cannot read your files or Neo's data, only the model it runs",
        "cannot write outside its own temporary folder",
    ]
    exceptions = []
    if abi >= 4:
        confined.append("cannot make network connections")
    else:
        exceptions.append(
            "network: this kernel cannot confine it (Landlock network rules need Linux 6.7); "
            "the engine runs offline and answers only on loopback"
        )
    if not sockets:
        exceptions.append("it can still connect to local services through Unix sockets")
    if abi < 6:
        exceptions.append("it can still signal other programs of yours (that needs Linux 6.12)")
    return {"confined": confined, "exceptions": exceptions}


def spec(*, read_files: list[str], runtime_dir: str, writable_dir: str,
         bind_port: int | None) -> dict:
    """The rules for one engine launch, as plain data the lifeline can read."""

    return {
        "read_files": [os.path.realpath(p) for p in read_files],
        "runtime_dir": os.path.realpath(runtime_dir),
        "writable_dir": os.path.realpath(writable_dir),
        "bind_port": bind_port,
    }


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


class _NetPort(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64),
                ("handled_access_net", ctypes.c_uint64),
                ("scoped", ctypes.c_uint64)]


def _syscall(libc, number: int, *args) -> int:
    result = libc.syscall(ctypes.c_long(number), *args)
    if result < 0:
        code = ctypes.get_errno()
        raise LandlockError(code, os.strerror(code))
    return int(result)


def _add_path(libc, ruleset: int, path: str, rights: int, abi: int) -> bool:
    """Allow ``rights`` beneath ``path``; False when the path does not exist."""

    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except (FileNotFoundError, NotADirectoryError):
        return False
    try:
        rights &= _fs_rights(abi)
        if not os.path.isdir(path):
            rights &= FILE_RIGHTS
        if not rights:
            return False
        attr = _PathBeneath(rights, fd)
        _syscall(libc, _SYS_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_RULE_PATH_BENEATH),
                 ctypes.byref(attr), ctypes.c_uint32(0))
        return True
    finally:
        os.close(fd)


def prepare(rules: dict) -> tuple[int, dict]:
    """Build the ruleset (nothing is restricted yet): its fd and what it covers.

    Raises :class:`LandlockError` when Landlock cannot be used.
    """

    abi, why = abi_version()
    if abi < 1:
        raise LandlockError(errno.ENOSYS, why)
    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    attr = _RulesetAttr(_fs_rights(abi), 0, 0)
    size = 8
    if abi >= 4:
        attr.handled_access_net = NET_BIND_TCP | NET_CONNECT_TCP
        size = 16
    if abi >= 6:
        attr.scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL
        size = 24
    ruleset = _syscall(libc, _SYS_CREATE, ctypes.byref(attr), ctypes.c_size_t(size),
                       ctypes.c_uint32(0))
    try:
        for path in SYSTEM_EXEC:
            _add_path(libc, ruleset, path, READ_EXEC, abi)
        for path in SYSTEM_READ:
            _add_path(libc, ruleset, path, READ, abi)
        for path in DEVICES:
            _add_path(libc, ruleset, path, DEVICE | READ_DIR, abi)
        if not _add_path(libc, ruleset, rules["runtime_dir"], READ_EXEC, abi):
            raise LandlockError(errno.ENOENT, "the engine's folder is missing")
        if not _add_path(libc, ruleset, rules["writable_dir"], WRITE_TREE, abi):
            raise LandlockError(errno.ENOENT, "the engine's temporary folder is missing")
        for path in rules["read_files"]:
            if not _add_path(libc, ruleset, path, READ_FILE, abi):
                raise LandlockError(errno.ENOENT, f"{os.path.basename(path)} is missing")
        port = rules.get("bind_port")
        if abi >= 4 and port:
            net = _NetPort(NET_BIND_TCP, int(port))
            _syscall(libc, _SYS_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_RULE_NET_PORT),
                     ctypes.byref(net), ctypes.c_uint32(0))
    except BaseException:
        os.close(ruleset)
        raise
    return ruleset, {"sandbox": "landlock", "abi": abi, "sockets": True,
                     **describe(abi, sockets=True)}


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8),
                ("k", ctypes.c_uint32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


_LD_ABS_W, _JEQ, _JSET, _RET = 0x20, 0x15, 0x45, 0x06
_ALLOW, _ERRNO = 0x7FFF0000, 0x00050000
_AF_UNIX = 1
_X32_BIT = 0x40000000
_IO_URING_SETUP = 425
#: (audit architecture, socket) for each 64-bit interface the filter understands. Both
#: are always in the program: the kernel names the interface each call came through,
#: which is not always the machine Python reports (x86-64 emulated on arm64, for one).
_INTERFACES = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}


def socket_filter(machine: str | None = None) -> list[tuple[int, int, int, int]]:
    """The seccomp program: refuse Unix-domain sockets and io_uring, allow the rest.

    A call through any other interface (32-bit, x32) is refused, so the filter cannot be
    stepped around that way. ``machine`` must be one Neo runs on; the program itself
    does not depend on it.
    """

    machine = (machine or platform.machine()).lower()
    if machine not in {"x86_64", "amd64", "aarch64", "arm64"}:
        raise LandlockError(errno.ENOSYS, f"no socket filter for {machine}")
    (x86, x86_socket), (arm, arm_socket) = _INTERFACES["x86_64"], _INTERFACES["aarch64"]
    program: list[tuple] = [
        (_LD_ABS_W, 0, 0, 4),                          # the call's interface
        (_JEQ, "x86", "next", x86),
        (_JEQ, "arm", "deny", arm),
        ("x86",), (_LD_ABS_W, 0, 0, 0),                # call number
        (_JSET, "deny", "next", _X32_BIT),
        (_JEQ, "deny", "next", _IO_URING_SETUP),
        (_JEQ, "family", "allow", x86_socket),
        ("arm",), (_LD_ABS_W, 0, 0, 0),
        (_JEQ, "deny", "next", _IO_URING_SETUP),
        (_JEQ, "family", "allow", arm_socket),
        ("family",), (_LD_ABS_W, 0, 0, 16),            # first argument, low half
        (_JEQ, "deny", "allow", _AF_UNIX),
        ("allow",), (_RET, 0, 0, _ALLOW),
        ("deny",), (_RET, 0, 0, _ERRNO | errno.EACCES),
    ]
    where: dict[str, int] = {}
    instructions: list[tuple] = []
    for item in program:
        if len(item) == 1:
            where[item[0]] = len(instructions)
        else:
            instructions.append(item)

    def jump(label, index: int) -> int:
        return 0 if label in ("next", 0) else where[label] - index - 1

    return [(code, jump(jt, i), jump(jf, i), k)
            for i, (code, jt, jf, k) in enumerate(instructions)]


def deny_unix_sockets() -> None:
    """Install :func:`socket_filter` on the calling process (needs no_new_privs)."""

    instructions = socket_filter()
    array = (_SockFilter * len(instructions))(*[_SockFilter(*each) for each in instructions])
    program = _SockFprog(len(instructions), array)
    libc = _libc()
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(program), 0, 0) != 0:
        code = ctypes.get_errno()
        raise LandlockError(code, os.strerror(code))


def restrict(ruleset: int, sockets: bool = True) -> None:
    """Confine the calling process (and everything it starts) for good.

    Meant for the child between fork and exec: nothing else runs there, so a failure
    raises and the caller decides what happens instead of running half-confined.
    ``sockets`` adds the filter against Unix-domain sockets.
    """

    libc = _libc()
    libc.syscall.restype = ctypes.c_long
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise LandlockError(code, os.strerror(code))
    _syscall(libc, _SYS_RESTRICT, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    if sockets:
        deny_unix_sockets()
