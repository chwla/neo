"""Install the pinned engine: download, verify, extract, check, then switch to it atomically.

Every step leaves something recoverable:

1. The archive is downloaded (or copied from a file the user chose) into a staging
   folder, no larger than the manifest says, and its sha256 must equal the pin.
2. Only the server, the libraries it loads and licence files are extracted. Absolute
   paths, ``..``, links leaving the folder and special files are refused, and nothing
   else in the archive (the RPC server, the other tools) ever reaches the disk.
3. Permissions become owner-only, and the server must answer ``--version`` (naming
   the pinned build) and ``--list-devices`` in a clean environment within 20 s.
4. ``install.json`` records a sha256 for every file, which every launch re-checks.
5. The folder is renamed into place, then ``current.json`` is replaced (compare and
   swap on its sequence number), keeping the previous build for rollback.

An interrupted install leaves only staging, which the next install clears. Nothing a
user owns is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import requests

from app.core.paths import IS_WINDOWS, fsync_file, remove_tree, rename_durably, restrict_to_owner
from app.services.native_runtime import host, manifest, sandbox
from app.services.native_runtime.paths import ensure_private_dir, machine_lock, runtime_root

CURRENT = "current.json"
RECORD = "install.json"
SMOKE_TIMEOUT = 20.0
_CHUNK = 1 << 20
_SHARED_LIBRARY = (".dylib", ".dll", ".so")


class InstallError(RuntimeError):
    """The engine could not be installed; the message says why, for a person."""


@dataclass
class Progress:
    stage: str
    done: int = 0
    total: int = 0
    message: str = ""


ProgressFn = Callable[[Progress], None]


def _noop(_progress: Progress) -> None:
    return None


# --------------------------------------------------------------------------- reading


def read_current() -> dict:
    path = runtime_root() / CURRENT
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"seq": 0, "install_id": None, "previous": None}
    return data if isinstance(data, dict) else {"seq": 0, "install_id": None, "previous": None}


def install_dir(install_id: str) -> Path:
    return runtime_root() / install_id


def read_record(folder: Path) -> dict | None:
    try:
        data = json.loads((folder / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_install(folder: Path) -> tuple[bool, str]:
    """Whether the folder holds exactly what ``install.json`` lists, unchanged.

    Extra files count as a change: the engine's backend loader scans its own folder for
    ``ggml-*`` libraries, so a library dropped beside it would be loaded and run.
    """

    record = read_record(folder)
    if not record or not isinstance(record.get("files"), dict) or not record["files"]:
        return False, "install record missing or unreadable"
    links = record.get("links") or {}
    try:
        present = {entry.name for entry in os.scandir(folder)} - {RECORD}
    except OSError:
        return False, "install folder unreadable"
    expected_names = set(record["files"]) | set(links)
    if present != expected_names:
        extra = sorted(present - expected_names)
        listed = ", ".join(extra[:3]) or "some are missing"
        return False, f"unexpected files in the engine folder: {listed}"
    for name, target in links.items():
        path = folder / name
        if not path.is_symlink() or os.readlink(path) != target or target not in record["files"] \
                and target not in links:
            return False, f"{name} is not the link it was installed as"
    for relative, expected in record["files"].items():
        path = folder / relative
        try:
            info = path.lstat()
        except OSError:
            return False, f"{relative} is missing"
        if not stat.S_ISREG(info.st_mode):
            return False, f"{relative} is not a regular file"
        if _sha256(path) != expected:
            return False, f"{relative} has changed since it was installed"
    return True, ""


# --------------------------------------------------------------------------- download


def _download(url: str, target: Path, expected_size: int, progress: ProgressFn,
              cancel: threading.Event | None) -> None:
    """Stream ``url`` to ``target``, following redirects only to GitHub's release hosts."""

    session = requests.Session()
    current = url
    for _ in range(5):
        parts = urlsplit(current)
        if parts.scheme != "https" or parts.hostname not in manifest.REDIRECT_HOSTS:
            raise InstallError(
                "The engine download was redirected somewhere unexpected; refused."
            )
        response = session.get(current, stream=True, timeout=(15, 60), allow_redirects=False)
        if response.is_redirect or response.is_permanent_redirect:
            current = response.headers.get("Location", "")
            response.close()
            continue
        break
    else:
        raise InstallError("The engine download was redirected too many times.")
    with response:
        if response.status_code != 200:
            raise InstallError(f"The engine download failed (HTTP {response.status_code}).")
        received = 0
        with target.open("wb") as handle:
            for chunk in response.iter_content(_CHUNK):
                if cancel is not None and cancel.is_set():
                    raise InstallError("The engine download was cancelled.")
                received += len(chunk)
                if received > expected_size:
                    raise InstallError(
                        "The engine download is larger than the pinned archive; refused."
                    )
                handle.write(chunk)
                progress(Progress("downloading", received, expected_size))
        fsync_file(target)


# --------------------------------------------------------------------------- extraction


def _member_wanted(name: str, package: manifest.Package) -> bool:
    """The server, every shared library except other tools' own, and licence files."""

    base = PurePosixPath(name).name
    lower = base.lower()
    if lower == package.server_name.lower():
        return True
    if lower.startswith("license") or lower.startswith("copying"):
        return True
    is_library = lower.endswith(_SHARED_LIBRARY) or ".so." in lower or ".dylib" in lower
    if not is_library:
        return False
    # Each tool ships its own "-impl" library; only the server's is needed.
    return "-impl" not in lower or "server-impl" in lower


def _safe_relative(name: str) -> PurePosixPath:
    path = PurePosixPath(name.replace("\\", "/"))
    unsafe = any(part in ("..", "") for part in path.parts) or ":" in path.parts[0]
    if path.is_absolute() or unsafe:
        raise InstallError(f"The engine archive contains an unsafe path ({name!r}); refused.")
    return path


def _strip_root(names: list[str]) -> str:
    """The single top folder every member sits under, or "" when there is none."""

    tops = {PurePosixPath(n.replace("\\", "/")).parts[0] for n in names if n.strip("/")}
    if len(tops) == 1:
        top = tops.pop()
        if all("/" in n.replace("\\", "/").strip("/") or n.rstrip("/") == top for n in names):
            return top
    return ""


def _extract_tar(
    archive: Path, tree: Path, package: manifest.Package, links_out: dict[str, str]
) -> list[str]:
    extracted: list[str] = []
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        root = _strip_root([m.name for m in members])
        links: list[tuple[tarfile.TarInfo, PurePosixPath]] = []
        for member in members:
            relative = _safe_relative(member.name)
            if root:
                if relative.parts[0] != root:
                    raise InstallError("The engine archive has an unexpected layout; refused.")
                relative = PurePosixPath(*relative.parts[1:]) if len(relative.parts) > 1 else None
            if relative is None or member.isdir():
                continue
            if len(relative.parts) != 1 or not _member_wanted(relative.name, package):
                continue
            if member.issym():
                links.append((member, relative))
                continue
            if not member.isfile():
                raise InstallError(
                    f"The engine archive contains a special file ({member.name!r})."
                )
            source = tar.extractfile(member)
            if source is None:
                raise InstallError(f"Could not read {member.name!r} from the engine archive.")
            target = tree / relative.name
            with source, target.open("xb") as handle:
                shutil.copyfileobj(source, handle, _CHUNK)
            extracted.append(relative.name)
        # Libraries are found through version links (libggml.1.dylib -> libggml.1.2.0.dylib).
        # They are recreated only as plain names in the same folder, pointing at a file that
        # was itself extracted; the record then hashes the file they point at.
        for member, relative in links:
            target_name = member.linkname
            if "/" in target_name or "\\" in target_name or target_name not in extracted + [
                lnk.name for _, lnk in links
            ]:
                raise InstallError(
                    f"The engine archive has a link leaving its folder ({member.name!r})."
                )
            os.symlink(target_name, tree / relative.name)
            links_out[relative.name] = target_name
    return extracted


def _extract_zip(
    archive: Path, tree: Path, package: manifest.Package, links_out: dict[str, str]
) -> list[str]:
    extracted: list[str] = []
    with zipfile.ZipFile(archive) as bundle:
        infos = bundle.infolist()
        root = _strip_root([i.filename for i in infos])
        for info in infos:
            relative = _safe_relative(info.filename)
            if root:
                relative = PurePosixPath(*relative.parts[1:]) if len(relative.parts) > 1 else None
            if relative is None or info.is_dir():
                continue
            if len(relative.parts) != 1 or not _member_wanted(relative.name, package):
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode and mode != stat.S_IFREG:
                raise InstallError(
                    f"The engine archive contains a special file ({info.filename!r})."
                )
            with bundle.open(info) as source, (tree / relative.name).open("xb") as handle:
                shutil.copyfileobj(source, handle, _CHUNK)
            extracted.append(relative.name)
    return extracted


def _lock_down(tree: Path, package: manifest.Package, files: list[str]) -> None:
    if IS_WINDOWS:
        restrict_to_owner(tree)
        return
    for name in files:
        path = tree / name
        executable = name == package.server_name or path.suffix in (".dylib",) or ".so" in name
        os.chmod(path, 0o700 if executable else 0o600)
    os.chmod(tree, 0o700)


# --------------------------------------------------------------------------- checking


def clean_env(tmpdir: Path) -> dict[str, str]:
    """The only environment the engine ever gets. Nothing from Neo's own is inherited:
    every ``llama-server`` flag can also be set by an ``LLAMA_ARG_*`` variable, and
    ``LLAMA_API_KEY`` would replace the per-launch key."""

    if IS_WINDOWS:
        search_path = os.environ.get("SystemRoot", "C:\\Windows") + "\\System32"
    else:
        search_path = "/usr/bin:/bin"
    env = {"PATH": search_path, "HOME": str(tmpdir), "TMPDIR": str(tmpdir), "LANG": "C"}
    if sys.platform == "darwin":
        # macOS keeps large blocks a program has freed, in case it wants them again. Every
        # turn the engine frees a copy of the model's state of a new size, so they pile up:
        # 2.3 GB became 9.4 GB in 26 turns (12B model, M5). Without it: 2.0 GB throughout,
        # and turns take as long.
        env["MallocLargeCache"] = "0"
    if IS_WINDOWS:
        for name in ("SystemRoot", "windir", "SystemDrive", "NUMBER_OF_PROCESSORS",
                     "PROCESSOR_ARCHITECTURE"):
            value = os.environ.get(name)
            if value:
                env[name] = value
        env["TEMP"] = env["TMP"] = str(tmpdir)
        env["USERPROFILE"] = str(tmpdir)
    return env


def _check_commands(server: Path, args: list[str], tmp: Path) -> list[list[str]]:
    """How to run the engine without a model: confined where there is a sandbox.

    The tightest profile first. Should a macOS version need more than it allows, the one
    every model launch uses is next; never unconfined while the sandbox is on.
    """

    command = [str(server), *args]
    if sandbox.protection().sandbox != "seatbelt":
        return [command]
    usual = sandbox.macos_profile(sandbox.Confinement(
        readable_files=(), runtime_dir=server.parent, writable_dir=tmp
    ))
    return [
        [sandbox.SANDBOX_EXEC, "-p", profile, *command]
        for profile in (sandbox.macos_fill_profile(server, None), usual)
    ]


def _run_checked(server: Path, args: list[str]) -> str:
    with tempfile.TemporaryDirectory(prefix="neo-engine-check-") as tmp:
        for command in _check_commands(server, args, Path(tmp)):
            try:
                done = subprocess.run(  # noqa: S603 - fixed argv, verified binary
                    command, cwd=server.parent, env=clean_env(Path(tmp)),
                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    timeout=SMOKE_TIMEOUT, check=False,
                )
            except subprocess.TimeoutExpired:
                raise InstallError(
                    "The engine did not start in time when it was checked."
                ) from None
            except OSError as exc:
                raise InstallError(
                    f"The engine could not be started on this computer ({exc.strerror})."
                ) from None
            if done.returncode == 0:
                return (done.stdout or "") + (done.stderr or "")
    raise InstallError("The engine failed its start-up check on this computer.")


def smoke_test(server: Path, build: str) -> dict:
    version = _run_checked(server, ["--version"])
    number = build.lstrip("b")
    if f"build {number}" not in version:
        raise InstallError("The engine reported a different build than the one pinned.")
    devices = host.parse_devices(_run_checked(server, ["--list-devices"]))
    return {
        "version": next(
            (line.strip() for line in version.splitlines() if line.startswith("version")), ""
        ),
        "devices": [d.__dict__ for d in devices],
    }


# --------------------------------------------------------------------------- activation


def _write_current(data: dict) -> None:
    root = runtime_root()
    temporary = root / f".{CURRENT}.{uuid.uuid4().hex}"
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if not IS_WINDOWS:
        os.chmod(temporary, 0o600)
    fsync_file(temporary)
    rename_durably(temporary, root / CURRENT, replace=True)


def _switch_to(install_id: str, expected_seq: int) -> dict:
    current = read_current()
    if int(current.get("seq") or 0) != expected_seq:
        raise InstallError("Another change to the engine happened at the same time; try again.")
    previous = current.get("install_id")
    data = {
        "seq": expected_seq + 1,
        "install_id": install_id,
        "previous": previous if previous != install_id else current.get("previous"),
        "switched_at": time.time(),
    }
    _write_current(data)
    return data


def choose_package() -> manifest.Package:
    options = host.candidates()
    if not options:
        system, arch = host.host()
        raise InstallError(f"There is no built-in engine for {system} on {arch} yet.")
    return options[0]


def clear_staging() -> None:
    staging = runtime_root() / ".staging"
    if staging.exists():
        remove_tree(staging, ignore_errors=True)


def install(
    package: manifest.Package | None = None,
    *,
    source_file: Path | None = None,
    progress: ProgressFn = _noop,
    cancel: threading.Event | None = None,
) -> dict:
    """Install and switch to the pinned engine; returns the new ``current.json``."""

    pin = manifest.load()
    package = package or choose_package()
    problems = host.preflight(package)
    if problems:
        raise InstallError(" ".join(problems))
    install_id = pin.install_id(package)
    ensure_private_dir(runtime_root())
    with machine_lock("engine-install"):
        before = read_current()
        destination = install_dir(install_id)
        if destination.exists():
            ok, _why = verify_install(destination)
            if ok:
                if before.get("install_id") == install_id:
                    progress(Progress("done", message="already installed"))
                    return before
                return _switch_to(install_id, int(before.get("seq") or 0))
            # A folder that no longer verifies is moved aside, never trusted or reused.
            aside = runtime_root() / ".staging" / f"broken-{uuid.uuid4().hex}"
            ensure_private_dir(aside.parent)
            rename_durably(destination, aside, replace=False)
        clear_staging()
        staging = ensure_private_dir(runtime_root() / ".staging" / uuid.uuid4().hex)
        try:
            archive = staging / package.asset
            if source_file is not None:
                progress(Progress("copying", 0, package.size))
                if source_file.stat().st_size != package.size:
                    raise InstallError("That file is not the pinned engine archive (wrong size).")
                shutil.copyfile(source_file, archive)
            else:
                _download(pin.url(package), archive, package.size, progress, cancel)
            progress(Progress("verifying"))
            if archive.stat().st_size != package.size or _sha256(archive) != package.sha256:
                raise InstallError(
                    "The engine archive does not match its pinned fingerprint; refused."
                )
            progress(Progress("extracting"))
            tree = ensure_private_dir(staging / install_id)
            extractor = _extract_zip if package.is_zip else _extract_tar
            links: dict[str, str] = {}
            files = extractor(archive, tree, package, links)
            server = tree / package.server_name
            if package.server_name not in files or not server.is_file():
                raise InstallError("The engine archive has no server in it.")
            _lock_down(tree, package, files)
            progress(Progress("checking"))
            checked = smoke_test(server, pin.build)
            record = {
                "install_id": install_id,
                "package": package.name,
                "release": pin.release,
                "build": pin.build,
                "commit": pin.commit,
                "archive_sha256": package.sha256,
                "files": {name: _sha256(tree / name) for name in sorted(files)},
                "links": dict(sorted(links.items())),
                "installed_at": time.time(),
                **checked,
            }
            (tree / RECORD).write_text(json.dumps(record, indent=2), encoding="utf-8")
            if not IS_WINDOWS:
                os.chmod(tree / RECORD, 0o600)
            fsync_file(tree / RECORD)
            archive.unlink()
            progress(Progress("activating"))
            rename_durably(tree, destination, replace=False)
        except BaseException:
            remove_tree(staging, ignore_errors=True)
            raise
        result = _switch_to(install_id, int(before.get("seq") or 0))
        clear_staging()
        # So the first message does not wait for it. Best effort: a launch does it too.
        from app.services.native_runtime import shader_cache

        shader_cache.ensure(destination / package.server_name, install_id, verified=True)
        progress(Progress("done"))
        return result


def rollback(*, lock_timeout: float = 600.0) -> dict:
    """Switch back to the previous build, if it is still installed and unchanged."""

    with machine_lock("engine-install", timeout=lock_timeout):
        current = read_current()
        previous = current.get("previous")
        if not previous:
            raise InstallError("There is no earlier engine build to go back to.")
        ok, why = verify_install(install_dir(previous))
        if not ok:
            raise InstallError(f"The earlier engine build cannot be used: {why}.")
        return _switch_to(previous, int(current.get("seq") or 0))


@dataclass(frozen=True)
class ActiveRuntime:
    server: Path
    install_id: str | None
    build: str | None
    verified: bool
    reason: str = ""


def active_runtime() -> ActiveRuntime | None:
    """The engine to launch: the developer override if set, else the verified current build."""

    from app.core.config import get_base_settings

    override = get_base_settings().native_runtime_path
    if override:
        path = Path(override).expanduser()
        return ActiveRuntime(path, None, None, False, "developer override (unverified)")
    current = read_current()
    install_id = current.get("install_id")
    if not install_id:
        return None
    folder = install_dir(install_id)
    record = read_record(folder) or {}
    package = manifest.load().packages.get(str(record.get("package") or ""))
    default = "llama-server.exe" if IS_WINDOWS else "llama-server"
    server_name = package.server_name if package else default
    ok, why = verify_install(folder)
    return ActiveRuntime(folder / server_name, install_id, record.get("build"), ok, why)
