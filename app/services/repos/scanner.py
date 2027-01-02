from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path

from app.core.paths import is_reparse_point
from app.services.files.safety import extension_for, is_preview_supported
from app.services.repos.safety import ensure_inside

IGNORED_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".cache",
    "coverage",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".idea",
    ".vscode",
}
IGNORED_NAMES = {".DS_Store", ".env", ".env.local", ".env.production"}
IGNORED_PATTERNS = {
    "*.pyc",
    "*.pyo",
    "*.class",
    "*.o",
    "*.obj",
    "*.exe",
    "*.dll",
    "*.so",
    "*.dylib",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.gif",
    "*.webp",
    "*.ico",
    "*.pdf",
    "*.zip",
    "*.tar",
    "*.gz",
    "*.7z",
    "*.mp4",
    "*.mov",
    "*.mp3",
    "*.wav",
}


@dataclass(frozen=True)
class ScannedFile:
    source_path: Path
    relative_path: str
    content: bytes


@dataclass(frozen=True)
class ScanResult:
    files: list[ScannedFile]
    total_bytes: int
    ignored_files: int
    ignored_dirs: int
    unsupported_files: int
    #: Files too large for the list, and whether it ended before the folder did.
    large_files: int = 0
    more: bool = False
    #: Folders that this user may not open.
    unread_dirs: int = 0


#: How many names are looked at for a list that need not be whole. A home folder has millions.
MAX_LOOKED_AT = 50_000


def scan_repo(
    root: Path, *, max_files: int, max_total_bytes: int, max_file_bytes: int, whole: bool = True
) -> ScanResult:
    """The text files of a folder.

    A copy has to be ``whole``, so a folder that is too large for one is refused. A folder that is
    worked in where it is only gets a list to browse: that takes what fits, and the folder is
    connected whatever its size."""

    root = root.resolve()
    files: list[ScannedFile] = []
    total_bytes = ignored_files = ignored_dirs = unsupported_files = large_files = looked_at = 0

    unread: list[str] = []

    def found(more: bool = False) -> ScanResult:
        return ScanResult(
            files, total_bytes, ignored_files, ignored_dirs, unsupported_files, large_files, more,
            len(unread),
        )

    def not_opened(problem: OSError) -> None:
        name = os.path.relpath(problem.filename or root, root)
        if whole:
            # A copy without it would look complete.
            what = "This folder" if name == "." else f"The folder {Path(name).as_posix()}"
            raise ValueError(
                f"{what} could not be opened, so the copy would not be whole. Check who may open "
                "it, or let Neo work in the folder itself."
            ) from problem
        unread.append(name)

    for current, directories, filenames in os.walk(root, onerror=not_opened, followlinks=False):
        directories.sort()
        filenames.sort()
        looked_at += len(directories) + len(filenames)
        if not whole and looked_at > MAX_LOOKED_AT:
            return found(more=True)
        current_path = Path(current)
        kept_dirs = []
        for name in directories:
            path = current_path / name
            if (
                name in IGNORED_DIRS
                or (name.startswith(".") and name != ".neo")
                # A junction is a directory that is not a symlink; both lead out.
                or is_reparse_point(path)
            ):
                ignored_dirs += 1
            else:
                kept_dirs.append(name)
        directories[:] = kept_dirs
        for name in filenames:
            source = current_path / name
            relative_parent = current_path.relative_to(root).as_posix()
            if relative_parent == ".neo" and name != "rules.json":
                ignored_files += 1
                continue
            if (
                name in IGNORED_NAMES
                or name.startswith(".")
                or any(fnmatch.fnmatch(name.lower(), pattern) for pattern in IGNORED_PATTERNS)
                or is_reparse_point(source)
            ):
                ignored_files += 1
                continue
            if not is_preview_supported(name):
                unsupported_files += 1
                continue
            safe_source = ensure_inside(root, source)
            relative = safe_source.relative_to(root).as_posix()
            try:
                size = safe_source.stat().st_size
                if size == 0:
                    ignored_files += 1
                    continue
                if size > max_file_bytes:
                    if whole:
                        raise ValueError(
                            f"{relative} is larger than {_size(max_file_bytes)}, which is too "
                            "large for this kind of copy."
                        )
                    large_files += 1
                    continue
                content = safe_source.read_bytes()
            except OSError:
                if whole:
                    raise
                unsupported_files += 1  # gone by now, or not for this user to read
                continue
            if b"\x00" in content[:8192]:
                unsupported_files += 1
                continue
            if len(files) + 1 > max_files or total_bytes + size > max_total_bytes:
                if whole:
                    raise ValueError(
                        f"This folder has more than {max_files} text files or "
                        f"{_size(max_total_bytes)} of text, which is too much for this kind of "
                        "copy. Choose a folder inside it, or let Neo work in the folder itself."
                    )
                return found(more=True)
            files.append(ScannedFile(safe_source, relative, content))
            total_bytes += size
    return found()


def _size(count: int) -> str:
    return f"{count / (1024 * 1024):g} MB"


def language_for(path: str) -> str | None:
    extension = extension_for(path)
    return {
        "py": "Python",
        "js": "JavaScript",
        "jsx": "JavaScript React",
        "ts": "TypeScript",
        "tsx": "TypeScript React",
        "md": "Markdown",
        "json": "JSON",
        "yaml": "YAML",
        "yml": "YAML",
        "toml": "TOML",
        "html": "HTML",
        "css": "CSS",
        "sql": "SQL",
        "sh": "Shell",
        "ps1": "PowerShell",
        "go": "Go",
        "rs": "Rust",
        "java": "Java",
        "c": "C",
        "h": "C",
        "cpp": "C++",
        "hpp": "C++",
        "cs": "C#",
        "rb": "Ruby",
        "php": "PHP",
        "swift": "Swift",
        "kt": "Kotlin",
        "dart": "Dart",
        "vue": "Vue",
        "svelte": "Svelte",
        "scss": "CSS",
        "csv": "CSV",
        "txt": "Text",
    }.get(extension)
