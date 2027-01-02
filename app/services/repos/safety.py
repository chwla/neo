from __future__ import annotations

import os
from pathlib import Path

from app.core.config import get_settings
from app.core.paths import (
    account_containers,
    in_container,
    is_private,
    is_reparse_point,
    is_within,
    private_dir_mode,
    restrict_to_owner,
    same_path,
    split_roots,
    system_roots,
)

__all__ = [
    "ensure_inside",
    "in_container",
    "prepare_managed_root",
    "validate_browse_path",
    "validate_live_root",
    "validate_repo_root",
]


def prepare_managed_root(root: Path) -> None:
    """Create the code-only class and profile directories without public access."""

    for directory in (root.parent, root):
        if is_reparse_point(directory):
            raise ValueError("Managed workspace storage may not be a link.")
        directory.mkdir(parents=True, exist_ok=True, mode=private_dir_mode())
        if is_reparse_point(directory):
            raise ValueError("Managed workspace storage may not be a link.")
        restrict_to_owner(directory)
        if not is_private(directory):
            raise ValueError("Managed workspace storage is accessible to other users.")


def validate_repo_root(raw_path: str) -> Path:
    """The rules for any folder Neo will index, on every platform.

    Comparisons go through ``path_key`` rather than ``==``, because on Windows
    and macOS the filesystem ignores case: written as plain equality, every
    refusal below is bypassed by typing the path in a different case.
    """

    candidate = Path(raw_path).expanduser()
    # Junctions are checked as well as symlinks: on Windows a junction redirects
    # exactly like a symlink but reports ``is_symlink() == False``.
    if is_reparse_point(candidate):
        raise ValueError("That is only a link to a folder. Choose the folder itself.")
    if not candidate.exists():
        raise ValueError("That folder does not exist.")
    if not candidate.is_dir():
        raise ValueError("That is a file. Choose a folder.")
    resolved = candidate.resolve()
    # Code-only workspace copies and CLI homes are per-profile runtime state.
    # Attaching one as a live repository would let another profile name it as
    # its own workspace and bypass the scope that the isolation policy applies.
    from app.services.isolation.roots import data_root, overlaps_protected

    runtime_root = data_root()
    for name in ("workspaces", "agent-state"):
        scoped = runtime_root / name
        if same_path(resolved, scoped) or is_within(scoped, resolved):
            raise ValueError("Neo keeps its own data in that folder, so it cannot be opened.")
    if is_reparse_point(resolved):
        raise ValueError("That is only a link to a folder. Choose the folder itself.")
    if same_path(resolved, resolved.anchor):
        raise ValueError("That is the whole disk. Choose a project folder on it.")
    if same_path(resolved, Path.home().resolve()):
        raise ValueError("That is your whole home folder. Choose a project folder inside it.")
    if any(same_path(resolved, container) for container in account_containers()):
        raise ValueError(
            "That folder holds every user of this computer. Choose a project folder inside it."
        )
    if any(is_within(root, resolved) for root in system_roots()):
        raise ValueError("That folder belongs to the system, so Neo will not open it.")
    # Checked before Neo's own storage below, which lists the same home paths but
    # would describe them as Neo's data.
    sensitive = _sensitive_overlap(resolved)
    if sensitive:
        raise ValueError(
            f"That folder holds credentials or another app's private data ({sensitive}), "
            "so Neo will not open it."
        )
    # The rest of Neo's own storage: every profile's database and files, the
    # registry, the connector key. On macOS a run inside such a folder is refused
    # by the isolation layer, but Neo's own file tools and the unsandboxed command
    # path elsewhere would read it, so it is refused here, on every platform.
    refusal = overlaps_protected(resolved)
    if refusal:
        raise ValueError(f"Neo's own storage cannot be attached: {refusal}.")
    return resolved


#: Refused at attach time in addition to the isolation layer's own list. Kept
#: apart from it because that list is also what a sandboxed run is denied, and a
#: run may legitimately read, say, ``~/.config/git``; attaching the whole of
#: ``~/.config`` as a workspace is a different thing.
ATTACH_PRIVATE = (
    ".config",
    ".local/share/keyrings",
    ".gnupg",
    ".docker",
    ".kube",
    ".azure",
    ".password-store",
    "AppData",
)

#: Windows keeps what POSIX keeps in dotfiles under these: browser profiles
#: (``Google\Chrome\User Data``, ``Microsoft\Edge\User Data``, Firefox), saved
#: credentials (``Microsoft\Credentials``, ``Microsoft\Vault``), the DPAPI master
#: keys (``Microsoft\Protect``) and every other application's private state.
_WINDOWS_PRIVATE_VARIABLES = ("APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE")


def _private_app_roots(environ: dict[str, str] | None = None) -> list[Path]:
    """Per-user and machine-wide application data trees, where the platform has them.

    Read from the environment as well as derived from the home directory, because a
    redirected profile puts ``%APPDATA%`` somewhere other than the home folder's
    own ``AppData``. Each is resolved, so an 8.3 short name or an extended-length
    spelling of the same folder compares equal to the long one.
    """

    env = os.environ if environ is None else environ
    raw: list[str] = []
    for variable in _WINDOWS_PRIVATE_VARIABLES:
        value = env.get(variable)
        if value:
            raw.append(value)
    local = env.get("LOCALAPPDATA")
    if local:
        raw.append(local + "Low")
    roots: list[Path] = []
    for value in raw:
        try:
            roots.append(Path(value).resolve())
        except OSError:
            continue
    return roots


def _sensitive_overlap(resolved: Path) -> str | None:
    """The credential or private-app path ``resolved`` is, sits inside, or contains.

    The list is the one the isolation layer keeps runs out of, applied at attach
    time and on every platform, because Seatbelt enforces it only on macOS and
    only for the processes it launches. It is anchored at the home directory and
    at each configured workspace root: in a container the user's home is the
    mount, not the server's own ``~``.
    """

    from app.services.isolation.roots import HOME_PRIVATE

    # Whole trees first, and before anything looks inside the folder: these are
    # refused by where they are, not by what a walk of them would find.
    for root in _private_app_roots():
        if same_path(resolved, root) or is_within(root, resolved):
            return str(root)
    # The built-in engine and its models: a workspace there would let an agent replace
    # the files Neo runs (each launch re-checks the engine's hashes, but models are big).
    from app.services.local_models.store import homes
    from app.services.native_runtime.paths import native_home

    for engine_home in (native_home(), *homes()):
        if is_within(engine_home, resolved) or (
            is_within(resolved, engine_home) and engine_home.exists()
        ):
            return str(engine_home)
    home = Path.home().resolve()
    if same_path(resolved.parent, home) and resolved.name.upper().startswith("NTUSER.DAT"):
        return str(resolved)

    bases: list[Path] = []
    for raw in (str(Path.home()), *split_roots(get_settings().workspace_live_roots)):
        try:
            bases.append(Path(raw).expanduser().resolve())
        except OSError:
            continue
    for base in bases:
        for name in (*HOME_PRIVATE, *ATTACH_PRIVATE):
            path = base / name
            if is_within(path, resolved) or (is_within(resolved, path) and path.exists()):
                return str(path)
    return None


def ensure_inside(root: Path, candidate: Path) -> Path:
    resolved = candidate.resolve()
    if not is_within(root, resolved):
        raise ValueError("Repository entry escapes the selected folder.")
    return resolved


def _live_roots() -> list[Path]:
    """The configured roots, parsed with the platform's own list separator.

    ``os.pathsep`` rather than a hardcoded colon: on Windows ``C:\\code`` would
    split into ``C`` and ``\\code``, turning one real root into two that do not
    exist -- which fails open into "no roots configured".
    """

    raw = get_settings().workspace_live_roots
    configured = split_roots(raw)
    roots: list[Path] = []
    for part in configured:
        try:
            candidate = Path(part).expanduser().resolve()
        except OSError:
            continue
        if candidate.is_dir():
            roots.append(candidate)
    if configured and not roots:
        # Fail closed, loudly. The caller's test is ``if roots``, so an empty
        # list reads as "no restriction configured" -- which would switch the
        # restriction off in precisely the case where someone tried to set it.
        # The realistic way to get here is a separator mismatch: ``C:\code``
        # written into a Linux container's environment splits on ``:`` into two
        # directories that do not exist.
        raise ValueError(
            f"NEO_WORKSPACE_LIVE_ROOTS is set to {raw!r} but none of those directories "
            f"exist here. Separate entries with {os.pathsep!r} on this platform, and use "
            "the path as it appears inside the container if Neo is containerised."
        )
    return roots


def validate_live_root(raw_path: str) -> Path:
    """Validate a folder the agent will edit *in place*, or copy from.

    Everything ``validate_repo_root`` refuses is refused here too -- this adds to
    that check rather than replacing it, because writing directly to a folder is
    strictly more dangerous than copying out of one. A managed copy's source goes
    through here as well: in a container the configured roots are the only part
    of the filesystem that is the user's, and copying from outside them reached
    Neo's own data directory.

    What it adds on top: the configured root list; the rule that a root is itself
    browse-only; and a better diagnosis when the path is simply not visible,
    because inside a container an unmounted host folder looks exactly like a typo
    and "does not exist" sends the user after the wrong problem.

    What it deliberately does *not* do is judge a folder by its name. Whether the
    agent may read or write anything once the workspace is open is decided
    per-operation by ``agent_core.permissions``; duplicating that here as a list
    of forbidden directories only made real projects -- and real user folders --
    unopenable.
    """

    candidate = Path(raw_path).expanduser()
    if not candidate.exists() and in_container():
        raise ValueError(
            "Neo cannot see that folder because it is running in a container. "
            "Bind-mount it and attach it by its path inside the container "
            "(see NEO_WORKSPACE_HOST_ROOT and NEO_WORKSPACE_LIVE_ROOTS), or run "
            "Neo directly on this machine."
        )
    resolved = validate_repo_root(raw_path)
    roots = _live_roots()
    if roots and not any(is_within(root, resolved) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise ValueError(f"Folders Neo opens must live under: {allowed}.")
    # A configured root is a container for projects, not a project. Opening one
    # would put every sibling project into a single workspace and index the lot,
    # so it is browse-only. ``same_path`` rather than ``==``: on macOS and Windows
    # the filesystem ignores case, and an equality test would let ``/WORKSPACE``
    # through as a different directory.
    if any(same_path(resolved, root) for root in roots):
        raise ValueError("Select a project folder inside this workspace.")
    return resolved


def private_workspace(path: Path) -> bool:
    from app.services.isolation.roots import data_root

    return is_within(data_root(), path)


def validate_browse_path(raw_path: str) -> Path:
    """A directory the folder browser may list.

    Listing is a narrower permission than attaching, so this checks containment
    and nothing else. A folder you have to navigate *through* is not necessarily
    one you may open -- the configured root itself is exactly that -- and
    applying the attach rules here would hide the route to the folder you want.
    ``validate_live_root`` stays the authority on what may actually be attached.

    Resolution happens before the containment test, which is what makes ``..``
    and a symlink pointing out of the tree both fail rather than escape.
    """

    candidate = Path(raw_path).expanduser()
    if is_reparse_point(candidate):
        raise ValueError("That folder is a symlink or junction.")
    if not candidate.is_dir():
        raise ValueError("That folder does not exist.")
    resolved = candidate.resolve()
    if is_reparse_point(resolved):
        raise ValueError("That folder is a symlink or junction.")
    if private_workspace(resolved):
        raise ValueError("This is Neo's own storage. Choose another folder.")
    roots = _live_roots()
    # Direct host mode can browse local paths without an explicit root. Bound
    # the picker to the user's home; containers still need a real host mount.
    if not roots and not in_container():
        home = Path.home().expanduser().resolve()
        if home.is_dir():
            roots = [home]
    if not roots:
        # ``validate_live_root`` reads an empty root list as "no restriction
        # configured", which is right for attaching a folder the server can
        # already see. It cannot mean that here: it would hand the browser every
        # directory on the machine.
        raise ValueError(
            "No workspace root is configured, so there is nothing to browse. "
            "Set NEO_WORKSPACE_LIVE_ROOTS."
        )
    containing = next((root for root in roots if is_within(root, resolved)), None)
    if containing is None:
        allowed = ", ".join(str(root) for root in roots)
        raise ValueError(f"Folders may only be browsed under: {allowed}.")
    return resolved
