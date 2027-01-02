from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from app.core.paths import is_within, same_path
from app.services.files.types import WorkspaceFile
from app.services.repos import store
from app.services.repos.safety import (
    in_container,
    private_workspace,
    validate_browse_path,
    validate_live_root,
)
from app.services.repos.service import RepoWorkspaceService
from app.services.repos.types import RepoFile, RepoRegisterRequest, RepoStats, WorkspaceRepo

router = APIRouter(prefix="/repos", tags=["repos"])


def _service() -> RepoWorkspaceService:
    return RepoWorkspaceService()


def _stats(repo: dict) -> RepoStats:
    metadata = repo.get("metadata", {})
    return RepoStats(
        file_count=repo["file_count"],
        indexed_file_count=repo["indexed_file_count"],
        total_bytes=repo["total_bytes"],
        ignored_files=metadata.get("ignored_files", 0),
        ignored_dirs=metadata.get("ignored_dirs", 0),
        unsupported_files=metadata.get("unsupported_files", 0),
    )


@router.post("/register", status_code=201)
def register_repo(request: RepoRegisterRequest) -> dict:
    try:
        repo = _service().register(request)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"repo": WorkspaceRepo.model_validate(repo), "stats": _stats(repo)}


#: Enough to pick from without turning the dialog into a file manager. A root
#: holding more than this is not a project folder, and paging it would only make
#: that harder to notice.
_MAX_LISTED_FOLDERS = 200


def _folders_under(root: str) -> list[dict]:
    """The immediate subdirectories of one directory, for the folder browser.

    One level deep and directories only: this answers "what is in here?", and the
    browser asks it again for each level the user descends into. Linked entries
    are skipped for the same reason ``validate_repo_root`` refuses them.

    Dotted entries are listed like any other. ``.dotfiles``, ``.vscode`` and
    ``.config`` are ordinary folders to a coding agent, and hiding them by name
    would make a real project unreachable -- there is no typed path field left to
    fall back on.
    """

    from pathlib import Path

    from app.core.paths import is_reparse_point

    base = Path(root).expanduser()
    if not base.is_dir():
        return []
    found: list[dict] = []
    try:
        # Ordering, not filtering: nothing is hidden or refused. Plain names come
        # first because a home directory is mostly dotted -- sorting purely
        # alphabetically buries Desktop and Documents under twenty tool caches,
        # which is what the picker exists to show.
        children = sorted(
            base.iterdir(), key=lambda entry: (entry.name.startswith("."), entry.name.lower())
        )
    except OSError:
        return []
    for child in children:
        if len(found) >= _MAX_LISTED_FOLDERS:
            break
        try:
            if not child.is_dir() or is_reparse_point(child) or private_workspace(child):
                continue
            is_git = (child / ".git").exists()
        except OSError:
            continue
        found.append({"name": child.name, "path": str(child), "is_git": is_git})
    return found


_LATER_PART = re.compile(r"-(?!0*1-of-)\d+-of-\d+$", re.IGNORECASE)


def _model_files(folder) -> list[dict]:
    """The GGUF files in a folder; a model split over several files is listed once."""

    from app.core.paths import is_reparse_point

    found: list[dict] = []
    try:
        children = sorted(folder.iterdir(), key=lambda entry: entry.name.lower())
    except OSError:
        return []
    for child in children:
        if child.suffix.lower() != ".gguf" or _LATER_PART.search(child.stem):
            continue
        try:
            if is_reparse_point(child) or not child.is_file():
                continue
            size = child.stat().st_size
        except OSError:
            continue
        found.append({"name": child.name, "path": str(child), "size": size,
                      "for_pictures": "mmproj" in child.name.lower()})
    return found[:_MAX_LISTED_FOLDERS]


def _configured_roots() -> list[str]:
    from app.core.config import get_settings
    from app.core.paths import split_roots

    return [part for part in split_roots(get_settings().workspace_live_roots) if part.strip()]


def _browse_roots() -> list[str]:
    """Configured roots, or the host user's home when Neo runs outside Docker."""

    from pathlib import Path

    roots = _configured_roots()
    if roots or in_container():
        return [root for root in roots if not private_workspace(Path(root))]
    home = Path.home().expanduser().resolve()
    return [str(home)] if home.is_dir() else []


def _live_repos_by_path() -> dict[str, str]:
    """Live repositories keyed by the folder they were opened from."""

    repos, _total = store.list_repos(limit=200)
    return {repo["original_path"]: repo["id"] for repo in repos if repo.get("access") == store.LIVE}


def _host_mount() -> tuple[str, str] | None:
    """The configured root paired with the host directory it is a mount of.

    Compose bind-mounts exactly one host directory at one container path, so the
    pairing is the first configured root with ``workspace_host_root``. Any further
    roots have no host equivalent and are shown as themselves.
    """

    from app.core.config import get_settings

    host_root = (get_settings().workspace_host_root or "").rstrip("/")
    roots = _configured_roots()
    if not host_root or not roots:
        return None
    return roots[0].rstrip("/"), host_root


def _display_path(container_path: str) -> str:
    """What to show the user for a path the server knows by its container name.

    ``/workspace/Desktop`` is really ``/Users/you/Desktop``; showing the former
    makes a real home directory look like a sandbox. This is presentation only --
    the container path stays the one every request carries, so nothing here can
    widen what validation accepts.
    """

    mount = _host_mount()
    if mount is None:
        return container_path
    container_root, host_root = mount
    if container_path == container_root:
        return host_root
    if container_path.startswith(container_root + "/"):
        return host_root + container_path[len(container_root) :]
    return container_path


def _root_label(container_root: str) -> str:
    """What to call the top of the trail.

    ``Home`` when the mounted host directory is somebody's home -- detected by its
    parent being one of the account containers (``/Users``, ``/home``,
    ``C:\\Users``) rather than by comparing to this process's ``Path.home()``,
    which inside a container is the container's own home and never the user's.
    """

    from pathlib import Path

    from app.core.paths import account_containers

    mount = _host_mount()
    host_root = mount[1] if mount else container_root
    parent = Path(host_root).parent
    if any(same_path(parent, container) for container in account_containers()):
        return "Home"
    return Path(host_root).name or host_root


def _trail(target: Path, roots: list[str]) -> list[dict]:
    """The breadcrumb: root first, then one entry per level down to ``target``.

    Built server-side because only this side knows the host mapping and the
    ``Home`` label. ``path`` stays the *container* path -- it is what the client
    sends back to navigate -- while ``label`` is what the user reads.
    """

    from pathlib import Path as _Path

    containing = next(
        (root for root in roots if is_within(_Path(root).expanduser().resolve(), target)),
        None,
    )
    if containing is None:
        return [{"label": _display_path(str(target)), "path": str(target)}]

    root_path = _Path(containing).expanduser().resolve()
    trail = [{"label": _root_label(str(root_path)), "path": str(root_path)}]
    walked = root_path
    for name in target.parts[len(root_path.parts) :]:
        walked = walked / name
        trail.append({"label": name, "path": str(walked)})
    return trail


@router.get("/roots")
def list_roots() -> dict:
    """Where a folder may be opened from, and which ones were opened recently."""

    repos, _total = store.list_repos(limit=200)
    recent = [
        {"path": repo["original_path"], "name": repo["name"], "repo_id": repo["id"]}
        for repo in repos
        if repo.get("access") == store.LIVE
    ]
    return {
        "roots": _browse_roots(),
        "recent": recent[:10],
        "containerized": in_container(),
    }


@router.get("/browse")
def browse_folders(path: str | None = None, models: bool = False) -> dict:
    """List the directories under a configured root, one level at a time.

    The typed path field this replaces asked a question the user could not
    answer: inside a container the only real paths are the mounted ones, and
    nothing in the browser reveals them. The server knows them, so it lists them.

    ``can_attach`` is decided by running the real attach check against the
    current directory rather than by re-deriving the rules here. That keeps one
    source of truth -- a root reports itself as browse-only because
    ``validate_live_root`` refuses it, not because this route knows about roots.

    ``models`` also lists the model files (GGUF) here, for choosing one to import.
    """

    from pathlib import Path

    roots = _browse_roots()
    target: Path | None = None

    if path is None:
        # One root is the ordinary case, and making the user click through a
        # single-item list to reach it is a step for nothing.
        if len(roots) == 1:
            try:
                target = validate_browse_path(roots[0])
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        try:
            target = validate_browse_path(path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    attached = _live_repos_by_path()

    if target is None:
        # Either nothing is configured, or several roots are -- both are shown as
        # a list of roots rather than a directory listing.
        entries = [
            {
                "name": root,
                "path": root,
                "is_git": False,
                "attached_repo_id": attached.get(root),
            }
            for root in roots
        ]
        return {
            "path": None,
            "display_path": None,
            "trail": [],
            "parent": None,
            "roots": roots,
            "entries": entries,
            "files": [],
            "can_attach": False,
            "attach_blocked_reason": (
                "No workspace root is configured." if not roots else "Choose a workspace root."
            ),
            "containerized": in_container(),
        }

    entries = [
        {
            **folder,
            "attached_repo_id": attached.get(folder["path"]),
            "display_path": _display_path(folder["path"]),
        }
        for folder in _folders_under(str(target))
    ]

    can_attach = True
    blocked: str | None = None
    try:
        validate_live_root(str(target))
    except ValueError as exc:
        can_attach = False
        blocked = str(exc)

    # A root has no parent the browser may show: navigating above it would leave
    # the configured tree, which is the one thing this endpoint must not permit.
    at_root = any(same_path(target, Path(root).expanduser().resolve()) for root in roots)
    parent = None if at_root else str(target.parent)

    return {
        "path": str(target),
        "display_path": _display_path(str(target)),
        "trail": _trail(target, roots),
        "parent": parent,
        "roots": roots,
        "entries": entries,
        "files": _model_files(target) if models else [],
        "can_attach": can_attach,
        "attach_blocked_reason": blocked,
        "containerized": in_container(),
    }


@router.get("")
def list_repos(
    project_id: str | None = None,
    include_deleted: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict:
    repos, total = store.list_repos(
        project_id=project_id,
        include_deleted=include_deleted,
        limit=limit,
        offset=offset,
    )
    return {"repos": [WorkspaceRepo.model_validate(item) for item in repos], "total": total}


@router.get("/{repo_id}")
def read_repo(repo_id: str) -> dict:
    try:
        repo = _service().get(repo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"repo": WorkspaceRepo.model_validate(repo), "stats": _stats(repo)}


@router.get("/{repo_id}/files")
def list_repo_files(
    repo_id: str,
    q: str | None = None,
    extension: str | None = None,
    language: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    try:
        _service().get(repo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    items, total = store.list_repo_files(
        repo_id,
        q=q,
        extension=extension,
        language=language,
        limit=limit,
        offset=offset,
    )
    return {"files": [RepoFile.model_validate(item) for item in items], "total": total}


@router.get("/{repo_id}/files/{repo_file_id}")
def read_repo_file(repo_id: str, repo_file_id: str) -> dict:
    try:
        mapping, file_item = _service().get_file(repo_id, repo_file_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "repo_file": RepoFile.model_validate(mapping),
        "file": WorkspaceFile.model_validate(file_item),
    }


@router.delete("/{repo_id}", status_code=204)
def delete_repo(repo_id: str) -> None:
    try:
        _service().soft_delete(repo_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
