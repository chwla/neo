"""Windows: run the engine at low integrity, and check that it really does.

A program at low integrity cannot write to anything labelled higher: the user's files,
Neo's data, most of the registry, or other programs (Neo included). It can still read
them; hiding them too would need an AppContainer, which also cuts a program off from
the graphics driver and from loopback, so the engine could not serve Neo.

The engine starts suspended (``ProcessTree``). Before any of its code runs, its token is
lowered here and read back; then it joins its job object and resumes. Its own temporary
folder is labelled low so it can still write there. Nothing in this module runs except
on Windows.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

LOW_RID = 0x1000
MEDIUM_RID = 0x2000
_LOW_SID = "S-1-16-4096"
#: A mandatory label: low, inherited by files and folders, no writes from below.
_LOW_LABEL = "S:(ML;OICI;NW;;;LW)"
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_INTEGRITY_LEVEL = 25
_SE_GROUP_INTEGRITY = 0x20
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SE_FILE_OBJECT = 1
_LABEL_SECURITY_INFORMATION = 0x10
_SDDL_REVISION_1 = 1


class IntegrityError(OSError):
    pass


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", ctypes.c_uint32)]


class _MandatoryLabel(ctypes.Structure):
    _fields_ = [("Label", _SidAndAttributes)]


def _api():
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle_p = ctypes.POINTER(wintypes.HANDLE)
    advapi.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, handle_p)
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.ConvertStringSidToSidW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    advapi.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi.GetLengthSid.argtypes = (ctypes.c_void_p,)
    advapi.GetLengthSid.restype = wintypes.DWORD
    advapi.SetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    advapi.SetTokenInformation.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.GetSidSubAuthorityCount.argtypes = (ctypes.c_void_p,)
    advapi.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi.GetSidSubAuthority.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    advapi.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    )
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi.GetSecurityDescriptorSacl.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL),
    )
    advapi.GetSecurityDescriptorSacl.restype = wintypes.BOOL
    advapi.SetNamedSecurityInfoW.argtypes = (
        wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p,
    )
    advapi.SetNamedSecurityInfoW.restype = wintypes.DWORD
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    return advapi, kernel


def _fail(what: str, code: int | None = None) -> IntegrityError:
    code = ctypes.get_last_error() if code is None else code  # type: ignore[attr-defined]
    return IntegrityError(code, f"Windows refused to {what} (error {code})")


def _token_rid(advapi, token) -> int:
    from ctypes import wintypes

    needed = wintypes.DWORD()
    advapi.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed))
    if not needed.value:
        raise _fail("report an integrity level")
    buffer = ctypes.create_string_buffer(needed.value)
    if not advapi.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buffer, needed,
                                      ctypes.byref(needed)):
        raise _fail("report an integrity level")
    sid = ctypes.cast(buffer, ctypes.POINTER(_MandatoryLabel)).contents.Label.Sid
    count = advapi.GetSidSubAuthorityCount(sid).contents.value
    return int(advapi.GetSidSubAuthority(sid, count - 1).contents.value)


def _rid_of_handle(advapi, kernel, process_handle) -> int:
    from ctypes import wintypes

    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        raise _fail("open a process token")
    try:
        return _token_rid(advapi, token)
    finally:
        kernel.CloseHandle(token)


def level(pid: int) -> int | None:
    """The integrity level (its RID: 0x1000 low, 0x2000 medium...) of a process, or None."""

    if os.name != "nt":
        return None
    advapi, kernel = _api()
    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        return _rid_of_handle(advapi, kernel, handle)
    except IntegrityError:
        return None
    finally:
        kernel.CloseHandle(handle)


def available() -> tuple[bool, str]:
    """Whether the engine can be started at low integrity here, and why not."""

    if os.name != "nt":
        return False, "low integrity is a Windows feature"
    own = level(os.getpid())
    if own is None:
        return False, "Windows did not report Neo's own integrity level"
    if own <= LOW_RID:
        return False, "Neo itself runs at low integrity, so the engine cannot go lower"
    return True, ""


def lower(process) -> None:
    """Lower a suspended ``subprocess.Popen``'s token to low integrity, then check it.

    Raises :class:`IntegrityError` if Windows refuses or the level does not read back low.
    """

    from ctypes import wintypes

    advapi, kernel = _api()
    handle = int(process._handle)  # noqa: SLF001 - Popen exposes no public handle
    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(handle, _TOKEN_ADJUST_DEFAULT | _TOKEN_QUERY,
                                   ctypes.byref(token)):
        raise _fail("open the engine's token")
    sid = ctypes.c_void_p()
    try:
        if not advapi.ConvertStringSidToSidW(_LOW_SID, ctypes.byref(sid)):
            raise _fail("build the low integrity label")
        label = _MandatoryLabel(_SidAndAttributes(sid, _SE_GROUP_INTEGRITY))
        size = ctypes.sizeof(label) + advapi.GetLengthSid(sid)
        if not advapi.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label),
                                          size):
            raise _fail("lower the engine's integrity level")
        rid = _token_rid(advapi, token)
    finally:
        if sid.value:
            kernel.LocalFree(sid)
        kernel.CloseHandle(token)
    if rid != LOW_RID:
        raise IntegrityError(0, f"the engine's integrity level read back as {rid:#x}, not low")


def label_low(folder: Path) -> None:
    """Label ``folder`` (and what is created in it) low, so a low-integrity engine can
    write there. Raises :class:`IntegrityError` if Windows refuses."""

    from ctypes import wintypes

    advapi, kernel = _api()
    descriptor = ctypes.c_void_p()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        _LOW_LABEL, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise _fail("build the low integrity label")
    try:
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        sacl = ctypes.c_void_p()
        if not advapi.GetSecurityDescriptorSacl(descriptor, ctypes.byref(present),
                                                ctypes.byref(sacl), ctypes.byref(defaulted)):
            raise _fail("read the low integrity label")
        code = advapi.SetNamedSecurityInfoW(str(folder), _SE_FILE_OBJECT,
                                            _LABEL_SECURITY_INFORMATION, None, None, None, sacl)
        if code != 0:
            raise _fail("label the engine's temporary folder", code)
    finally:
        kernel.LocalFree(descriptor)
