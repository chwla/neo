"""Installing Neo's built-in SearXNG, on any platform, without touching Neo's own packages.

SearXNG has no PyPI package and cuts no releases, so "installing" it is two things: the source
tree of one pinned commit, and the packages that tree imports. The Docker image bakes both in.
Everywhere else Neo installs them itself -- on first start, in the background, or ahead of time
with ``python scripts/setup_searxng.py`` -- so a plain ``pip install -r requirements.txt``
install of Neo has SearXNG without anyone remembering a second step.

SearXNG's packages go into ``<source>/.deps`` with ``pip install --target``, not into Neo's
environment. That keeps Neo's tested versions exactly as they are (SearXNG pins some packages
Neo shares to other versions), and it is what makes installing while Neo is running safe: on
Windows a package whose DLL a running process has loaded cannot be replaced. The directory is
appended to ``sys.path`` after Neo's own, so where both have a package, Neo's version is used --
the same rule the Docker image follows by reinstalling Neo's pins last.

Neo's environment need not have pip: one made by ``uv sync`` has none. pip then runs straight
from the wheel Python ships inside ``ensurepip``, and failing that uv does the install, so Neo's
environment still gains nothing. A failed automatic install is written down beside the source
tree, and later starts wait before trying again (an hour, four hours, then a day) instead of
failing the same way on every start; ``scripts/setup_searxng.py`` retries at once.

What the installer prints can hold secrets (a package index's address with a password in it,
say), so its output is never passed on as it is: a failure is one of a few categories with a
fixed message, and the last lines kept for the log are redacted first. The installer runs
without a terminal, under a time limit, with everything it starts stopped with it; its output
is read as it comes and only the last lines are kept. Packages are installed into a folder
of their own and swapped in whole, so an interrupted install leaves the previous packages (or
none), never half of them. One Neo process installs at a time; the installer holds the lock
too, so a Neo killed mid-install does not let the next start install alongside it.
"""

from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path

from app.core.processes import ProcessTree

logger = logging.getLogger(__name__)

#: The SearXNG commit Neo is tested with. The Dockerfile's SEARXNG_COMMIT must match; a CI
#: check holds the two together.
SEARXNG_COMMIT = "54613defc7d4cbbc1d8ec3ba269b90717eab0958"
REPOSITORY = "https://github.com/searxng/searxng"
#: Build- and development-time only; dropping them takes the tree from ~90 MB to ~19 MB.
DEV_ONLY = frozenset({"docs", "tests", "client", "searxng_extra", "utils", ".git", ".github"})
#: Written into the source tree once it is complete, naming the commit it holds.
MARKER = ".neo-searxng"
#: What SearXNG imports at startup. Present means its packages are installed, wherever.
REQUIRED_MODULES = (
    "flask", "flask_babel", "babel", "lxml", "httpx", "httpx_socks", "valkey", "msgspec",
    "isodate", "whitenoise", "markdown_it", "pygments", "typer",
)
VERSION_FROZEN = '''\
# Written at install time -- searx/version.py prefers this over shelling
# out to git, which is absent from the fetched tree.
VERSION_STRING = "neo"
VERSION_TAG = "neo"
DOCKER_TAG = "neo"
GIT_URL = "https://github.com/searxng/searxng"
GIT_BRANCH = "master"
'''

#: How long a start waits before trying again after one, two, or three and more failures.
RETRY_AFTER_SECONDS = (3600, 4 * 3600, 24 * 3600)
#: The longest the packages' install, and the source's download, may take.
INSTALL_TIMEOUT = 20 * 60.0
DOWNLOAD_TIMEOUT = 10 * 60.0
#: The archive is about 25 MB; one far larger is not the download Neo expects.
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
#: What is kept of the installer's output, for the log: its last lines, each cut short.
TAIL_LINES = 15
LINE_CHARS = 300
#: How long a stopped installer gets to end before it is killed.
STOP_GRACE_SECONDS = 5.0

_lock = threading.Lock()
#: "idle", "installing", "installed" or "failed", for status reporting, with the failure's
#: category and safe message and, while a start waits, when it may try again.
state = {"status": "idle", "error": "", "category": "", "next_attempt": None}


class InstallError(RuntimeError):
    """A failed install: one of a few categories, each with a fixed message that is safe to
    show, log and keep (nothing the installer printed is in it)."""

    MESSAGES = {
        "network": "Could not download SearXNG or its packages. Check the internet connection.",
        "timeout": "Installing SearXNG took too long and was stopped.",
        "no_installer": "Neo's Python has no pip, no bundled pip and uv was not found, so "
                        "SearXNG's packages cannot be installed. Install pip or uv.",
        "disk": "There is not enough disk space to install SearXNG.",
        "permission": "Neo is not allowed to write SearXNG's folder.",
        "busy": "Another copy of Neo is installing SearXNG.",
        "download_invalid": "The SearXNG download was not what Neo expected.",
        "in_use": "SearXNG's packages are in use and could not be replaced. Restart Neo and "
                  "try again.",
        "installer_failed": "Installing SearXNG's packages failed.",
        "stopped": "Installing was stopped.",
        "does_not_load": "What was installed does not run on this computer.",
    }

    def __init__(self, category: str, detail: str = "") -> None:
        self.category = category if category in self.MESSAGES else "installer_failed"
        message = self.MESSAGES[self.category]
        super().__init__(f"{message} ({detail})" if detail else message)


_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/@:]+(?::[^\s/@]*)?@")
_SECRET_NAME = re.compile(r"(?i)token|passw|secret|key|auth|credential|cookie|index|proxy|netrc")
_DISK = re.compile(r"(?i)no space left on device|disk quota exceeded|not enough space")
_PERMISSION = re.compile(r"(?i)permission denied|operation not permitted|access is denied")
_NETWORK = re.compile(
    r"(?i)connection (?:refused|reset|aborted)|failed to establish|name or service not known|"
    r"nodename nor servname|name resolution|could not fetch url|no matching distribution|"
    r"network is unreachable|timed out|ssl|certificate|proxy|failed to (?:download|fetch)|"
    r"dns error|error sending request|could not find a version"
)


def _secret_values() -> list[str]:
    """Values from the environment that may be secrets an installer could echo."""
    found: set[str] = set()
    for name, value in os.environ.items():
        if len(value or "") < 6:
            continue
        upper = name.upper()
        if upper.startswith(("PIP_", "UV_")) or _SECRET_NAME.search(upper):
            found.add(value)
            with contextlib.suppress(ValueError):
                parts = urllib.parse.urlsplit(value)
                for part in (parts.password, parts.username):
                    if part and len(part) >= 4:
                        found.add(part)
    return sorted(found, key=len, reverse=True)


def redact(text: object) -> str:
    """Text with credentials taken out: in URLs, from the environment, and Neo's patterns."""
    from app.services.context_memory.redaction import redact_text

    value = _USERINFO.sub(r"\1***@", str(text))
    for secret in _secret_values():
        value = value.replace(secret, "***")
    return redact_text(value)


def _classify(text: str) -> str:
    for category, pattern in (("disk", _DISK), ("permission", _PERMISSION),
                              ("network", _NETWORK)):
        if pattern.search(text):
            return category
    return "installer_failed"


def source_dir() -> Path:
    from app.services.search.searxng_embedded import _source_dir

    return _source_dir()


def deps_dir() -> Path:
    return source_dir() / ".deps"


_untrusted_reported: set[str] = set()


def add_deps_to_path() -> None:
    """Make SearXNG's own packages importable, after Neo's so Neo's versions win; never from
    a folder someone else could write (``searxng_location.check``)."""
    deps = str(deps_dir())
    if Path(deps).is_dir() and deps not in sys.path:
        from app.services.search import searxng_location

        reason = searxng_location.check()
        if reason:
            if reason not in _untrusted_reported:
                _untrusted_reported.add(reason)
                logger.warning("SearXNG's packages are not used: %s", reason)
            return
        sys.path.append(deps)


def source_present() -> bool:
    return (source_dir() / "searx" / "webapp.py").is_file()


def packages_present() -> bool:
    add_deps_to_path()
    return all(importlib.util.find_spec(name) is not None for name in REQUIRED_MODULES)


def needs_install() -> bool:
    return not (source_present() and packages_present())


def _skip(relative: str) -> bool:
    parts = relative.split("/")
    if parts[0] in DEV_ONLY:
        return True
    # SearXNG's tree has file names Windows cannot hold (``...searxng.conf:socket``); they are
    # all under utils/, which is dropped anyway, but a name like that anywhere is skipped.
    return any(":" in part or part.endswith((" ", ".")) for part in parts)


def _remove(path: Path) -> None:
    def writable(function, name, _exc):
        os.chmod(name, stat.S_IWRITE)
        function(name)

    if path.exists():
        shutil.rmtree(path, onexc=writable)


def _download(url: str) -> bytes:
    """The body at ``url``, within the time and size limits."""
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    chunks: list[bytes] = []
    size = 0
    try:
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - fixed https URL
            while chunk := response.read(1 << 20):
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise InstallError("download_invalid")
                if time.monotonic() > deadline:
                    raise InstallError("timeout")
                chunks.append(chunk)
    except InstallError:
        raise
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        logger.debug("SearXNG download failed: %s", redact(exc))
        raise InstallError("network") from None
    return b"".join(chunks)


def fetch_source(commit: str = SEARXNG_COMMIT, *, log: Callable[[str], None] = logger.info) -> None:
    """Download the pinned commit's tree into the source directory, replacing it whole."""
    target = source_dir()
    staging = target.with_name(target.name + ".download")
    _remove(staging)
    url = f"{REPOSITORY}/archive/{commit}.zip"
    log(f"Downloading SearXNG {commit[:12]} from {url}")
    payload = _download(url)
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        raise InstallError("download_invalid") from None
    names = archive.namelist()
    prefix = names[0].split("/", 1)[0] + "/" if names else ""
    staging.mkdir(parents=True)
    for member in archive.infolist():
        relative = member.filename[len(prefix):]
        if not relative or member.is_dir() or _skip(relative):
            continue
        destination = staging / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(archive.read(member))
    if not (staging / "searx" / "webapp.py").is_file():
        _remove(staging)
        raise InstallError("download_invalid", "no searx/webapp.py")
    (staging / "searx" / "version_frozen.py").write_text(VERSION_FROZEN, encoding="utf-8")
    (staging / MARKER).write_text(commit, encoding="utf-8")
    # Swapped in only once complete, so an interrupted download never leaves a half tree that
    # would make the built-in provider look installed. Packages already installed are kept.
    deps = target / ".deps"
    if deps.is_dir():
        deps.rename(staging / ".deps")
    _remove(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging.rename(target)


def _bundled_pip() -> Path | None:
    """The pip wheel inside this Python's ``ensurepip``, if it has one (some Linux builds don't)."""
    try:
        import ensurepip
    except ImportError:
        return None
    wheels = sorted((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    return wheels[-1] if wheels else None


def installer() -> tuple[str, list[str]]:
    """Which tool installs SearXNG's packages: its name, and the command up to ``install``."""
    if importlib.util.find_spec("pip") is not None:
        return "pip", [sys.executable, "-m", "pip"]
    wheel = _bundled_pip()
    if wheel is not None:
        # pip runs from its own wheel (its __main__ supports this), so Neo's environment gains
        # nothing; an environment made by uv has no pip of its own.
        return "bundled pip", [sys.executable, str(wheel / "pip")]
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv:
        return "uv", [uv, "pip"]
    raise InstallError("no_installer")


def _installer_env() -> dict[str, str]:
    """Neo's environment, with every way an installer could stop to ask a question shut."""
    return {**os.environ, "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_KEYRING_PROVIDER": "disabled", "UV_KEYRING_PROVIDER": "disabled",
            "UV_NO_PROGRESS": "1", "GIT_TERMINAL_PROMPT": "0", "PYTHONUNBUFFERED": "1"}


def _stop_tree(process: subprocess.Popen, tree: ProcessTree | None = None) -> None:
    """Stop an installer and whatever it started (its process group, or ``tree`` on Windows)."""
    if tree is not None:
        with contextlib.suppress(OSError):
            tree.kill()
        process.wait()
        return
    # The group is the installer's own (start_new_session) and outlives it only while one of
    # its members runs, so the id cannot name anyone else's processes while it is unreaped.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _run(argv: list[str], *, timeout: float, keep_fd: int | None = None,
         stop: threading.Event | None = None) -> tuple[int, list[str]]:
    """Run an installer: its exit code and last lines of output (bounded, not yet redacted)."""
    tail: deque[str] = deque(maxlen=TAIL_LINES)
    options: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                     "stderr": subprocess.STDOUT, "env": _installer_env()}
    tree = None
    if os.name == "nt":
        # In a job object, which Windows ends with Neo however Neo exits, so an installer never
        # goes on writing after the lock is free.
        tree = ProcessTree(
            argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000, **options)
        process = tree.process
    else:
        if keep_fd is not None:
            options["pass_fds"] = (keep_fd,)
        process = subprocess.Popen(argv, start_new_session=True, **options)  # noqa: S603

    def read() -> None:
        stream = process.stdout
        for raw in iter(lambda: stream.readline(64 * 1024), b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                tail.append(line[:LINE_CHARS])

    reader = threading.Thread(target=read, name="searxng-installer-output", daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + timeout
        while True:
            left = max(0.0, deadline - time.monotonic())
            try:
                code = process.wait(timeout=min(left, 0.3) if stop else left)
                break
            except subprocess.TimeoutExpired:
                if stop and stop.is_set():
                    raise InstallError("stopped") from None
                if time.monotonic() >= deadline:
                    raise
    except subprocess.TimeoutExpired:
        _stop_tree(process, tree)
        raise InstallError("timeout") from None
    except BaseException:
        _stop_tree(process, tree)
        raise
    finally:
        if tree is not None:
            tree.close()
        reader.join(STOP_GRACE_SECONDS)
        with contextlib.suppress(OSError):
            process.stdout.close()
    return code, list(tail)


def _recover_deps() -> None:
    """Settle what an install interrupted while swapping its packages in left behind."""
    deps = deps_dir()
    old, partial = deps.with_name(".deps.old"), deps.with_name(".deps.partial")
    if not deps.exists() and old.is_dir():
        old.rename(deps)  # the swap was cut short: the previous packages are complete
    _remove(old)
    _remove(partial)


def _place(partial: Path, deps: Path) -> None:
    """Swap a complete install in for the previous one, whole."""
    old = deps.with_name(".deps.old")
    _remove(old)
    try:
        if deps.exists():
            deps.rename(old)
        partial.rename(deps)
    except OSError:
        if not deps.exists() and old.is_dir():
            with contextlib.suppress(OSError):
                old.rename(deps)
        _remove(partial)
        raise InstallError("in_use") from None
    _remove(old)


def install_packages(*, log: Callable[[str], None] = logger.info,
                     keep_fd: int | None = None) -> None:
    """Install what SearXNG imports into its own directory, never into Neo's environment."""
    target = source_dir()
    name, command = installer()
    deps, partial = target / ".deps", target / ".deps.partial"
    _remove(partial)
    log(f"Installing SearXNG's packages into {deps} with {name}")
    if name == "uv":
        options = ["--python", sys.executable]
    else:
        options = ["--disable-pip-version-check", "--no-warn-script-location", "--no-input"]
    argv = [*command, "install", *options, "--upgrade", "--target", str(partial),
            "-r", str(target / "requirements.txt")]
    try:
        code, tail = _run(argv, timeout=INSTALL_TIMEOUT, keep_fd=keep_fd)
    except InstallError:
        _remove(partial)
        raise
    except OSError as exc:
        _remove(partial)
        raise InstallError(_classify(str(exc)), name) from None
    if code != 0:
        for line in tail:
            log(f"  {redact(line)}")
        _remove(partial)
        raise InstallError(_classify("\n".join(tail)), f"{name}, exit {code}")
    _place(partial, deps)
    importlib.invalidate_caches()


@contextlib.contextmanager
def _install_lock(path: Path | None = None) -> Iterator[int | None]:
    """One install at a time across Neo processes sharing the folder: the lock's descriptor.

    The installer is given the descriptor too, so the lock lasts as long as it runs, even
    when Neo itself is killed. On Windows there is no descriptor to give (None): the installer
    ends with Neo there (see ``_run``), so Neo's own lock lasts long enough.
    """
    path = path or source_dir().with_name(source_dir().name + ".install.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        from app.services.native_runtime.paths import LockTimeout, file_lock

        try:
            with file_lock(path, timeout=0):
                yield None
        except LockTimeout:
            raise InstallError("busy") from None
        return
    import fcntl

    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError("busy") from None
        yield descriptor
    finally:
        os.close(descriptor)


def _record_path() -> Path:
    source = source_dir()
    return source.with_name(source.name + ".install-failed.json")


def _environment() -> dict[str, str]:
    """What a failure depends on: a change to any of these makes the next start try again."""
    try:
        tool = installer()[0]
    except InstallError:
        tool = "none"
    return {"commit": SEARXNG_COMMIT, "python": sys.executable, "installer": tool}


def _read_record() -> dict | None:
    try:
        record = json.loads(_record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _write_record(error: str, category: str = "installer_failed") -> None:
    old = _read_record() or {}
    environment = _environment()
    same = all(old.get(key) == value for key, value in environment.items())
    try:
        failures = int(old.get("failures", 0)) if same else 0
    except (TypeError, ValueError):
        failures = 0
    record = {**environment, "failures": failures + 1, "last_failure": time.time(),
              "error": redact(error)[:300], "category": category}
    path = _record_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        partial.write_text(json.dumps(record), encoding="utf-8")
        os.replace(partial, path)
    except OSError:
        logger.warning("Could not record the failed SearXNG install at %s", path, exc_info=True)


def _clear_record() -> None:
    try:
        _record_path().unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove %s", _record_path(), exc_info=True)


def next_automatic_attempt() -> float | None:
    """When a start may try again after a failed install (epoch seconds), or None if now."""
    record = _read_record()
    if record is None or any(record.get(k) != v for k, v in _environment().items()):
        return None
    try:
        failures = max(1, int(record.get("failures", 1)))
        last = float(record.get("last_failure", 0))
    except (TypeError, ValueError):
        return None
    now = time.time()
    if last > now + 60:  # the clock went back: don't wait on a time that may never come
        return None
    due = last + RETRY_AFTER_SECONDS[min(failures, len(RETRY_AFTER_SECONDS)) - 1]
    return due if due > now else None


def install(*, force: bool = False, log: Callable[[str], None] = logger.info) -> None:
    """Install whatever part of SearXNG is missing (or all of it, with ``force``).

    Raises ``InstallError``; its message is safe to show. Another process already installing
    is not a failure: nothing is written down, and ``state`` says it is being installed.
    """
    with _lock:
        state.update(status="installing", error="", category="", next_attempt=None)
        try:
            from app.services.search import searxng_location

            if searxng_location.check():
                raise InstallError("permission")
            with _install_lock() as descriptor:
                _recover_deps()
                if force or not source_present():
                    fetch_source(log=log)
                if force or not packages_present():
                    install_packages(log=log, keep_fd=descriptor)
        except InstallError as exc:
            if exc.category == "busy":
                state.update(status="installing", error=str(exc), category="busy")
                raise
            _failed(exc)
            raise
        except Exception as exc:
            # Something unforeseen: its text stays out of everything but a redacted debug line.
            logger.debug("SearXNG install failed unexpectedly: %s", redact(repr(exc)))
            error = InstallError(_classify(str(exc)))
            _failed(error)
            raise error from None
        except BaseException:
            state.update(status="idle", error="", category="")  # interrupted, not failed
            raise
        _clear_record()
        state.update(status="installed", error="", category="", next_attempt=None)


def _failed(error: InstallError) -> None:
    message = redact(str(error))[:300]
    state.update(status="failed", error=message, category=error.category)
    _write_record(message, error.category)


def install_in_background(*, automatic: bool = False) -> threading.Thread | None:
    """Install on a daemon thread, then boot it. Search falls back to other providers meanwhile.

    ``automatic`` (Neo's own start) skips the attempt, returning None, while an earlier failure
    in the same environment is still waiting out its retry delay.
    """
    if automatic:
        if not needs_install():
            _clear_record()  # installed since, by another process or by hand
            state.update(status="installed", error="", category="", next_attempt=None)
            return None
        due = next_automatic_attempt()
        if due is not None:
            record = _read_record() or {}
            error = redact(record.get("error", ""))[:300]
            category = str(record.get("category") or "installer_failed")[:40]
            state.update(status="failed", error=error, category=category, next_attempt=due)
            logger.warning("Built-in SearXNG is not installed; the last attempt failed: %s Neo "
                           "tries again after %s, or run scripts/setup_searxng.py to retry now. "
                           "Other providers serve searches meanwhile.", error,
                           time.strftime("%Y-%m-%d %H:%M", time.localtime(due)))
            return None

    def work() -> None:
        from app.services.search import searxng_embedded

        try:
            install()
        except InstallError as exc:
            if exc.category == "busy":
                logger.info("Built-in SearXNG is being installed by another copy of Neo.")
                return
            logger.warning("Built-in SearXNG could not be installed: %s Other providers will serve "
                           "searches. Run scripts/setup_searxng.py to retry.", redact(exc))
            return
        except Exception:
            logger.warning("Built-in SearXNG could not be installed. Other providers will serve "
                           "searches. Run scripts/setup_searxng.py to retry.")
            return
        # A search made during the install found SearXNG missing and remembered that; forget
        # it so the next search boots the tree that is now there.
        searxng_embedded.reset_for_tests()
        searxng_embedded.warm_up()

    thread = threading.Thread(target=work, name="searxng-install", daemon=True)
    thread.start()
    return thread
