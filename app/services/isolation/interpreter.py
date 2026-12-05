"""Which Python starts Neo's own code inside the sandbox.

Two pieces of Neo's own Python run under a run's profile: the attestation probe
(:mod:`attest`) and the helper that makes reviewed workspace writes
(:mod:`fs_ops`). Both need the standard library and nothing else.

Both used to start with ``sys.executable``, which fails whenever that interpreter
sits inside a folder the profile protects. By default Neo keeps its data beside
the checkout, which makes the data root the install folder. Every child of the data
root is private by default, ``.venv`` included, so ``sandbox-exec`` could not even
execute the interpreter: ``execvp() ... Operation not permitted``, and every
isolated run on such a Mac was refused.

The answer is not to open Neo's install folder to runs. A virtual environment is
a thin layer over a base installation that lives elsewhere (Homebrew, python.org,
pyenv, uv, conda), and that base runs the standard library just as well. So this
module chooses an interpreter the policy already allows; it never changes the
policy. When none qualifies, the caller refuses the run, as for any failed
attestation.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from pathlib import Path

from app.core.paths import is_within, path_key


class InterpreterUnavailable(RuntimeError):
    """No Python that Neo knows of can be started under the sandbox."""


def _candidates() -> list[tuple[Path, tuple[Path, ...]]]:
    """Each interpreter worth trying, with the folders it reads while starting.

    The running interpreter comes first, so nothing changes where it already
    works. In a virtual environment that interpreter also reads the environment's
    ``pyvenv.cfg``, so the environment's folder must be readable too. Then comes the
    base installation the environment was made from, whose standard library is
    under ``sys.base_prefix``.
    """

    prefix = Path(sys.prefix)
    base_prefix = Path(sys.base_prefix)
    found: list[tuple[Path, tuple[Path, ...]]] = []
    if sys.executable:
        found.append((Path(sys.executable), (prefix, base_prefix)))
        found.append((Path(os.path.realpath(sys.executable)), (base_prefix,)))
    base = getattr(sys, "_base_executable", None)
    if base:
        found.append((Path(base), (base_prefix,)))
        found.append((Path(os.path.realpath(base)), (base_prefix,)))
    return found


def _blocked_by(path: Path, protected: tuple[Path, ...]) -> Path | None:
    """The protected root that would deny reading ``path``, if any.

    Seatbelt checks the canonical path, but a lookup through a symlink in a denied
    folder is refused too, so both spellings are checked.
    """

    variants = [path.absolute()]
    try:
        variants.append(path.resolve())
    except OSError:
        pass
    for variant in variants:
        for root in protected:
            if is_within(root, variant):
                return root
    return None


def sandbox_python(protected: Iterable[Path] | None = None) -> str:
    """A Python executable that a run's profile lets start and import its stdlib.

    ``protected`` is the run's protected-roots list (``roots().protected()`` when
    omitted). Raises :class:`InterpreterUnavailable` when every candidate is
    inside one of them.
    """

    if protected is None:
        from app.services.isolation.roots import roots

        protected = roots().protected()
    blocked_roots = tuple(protected)
    refused: list[str] = []
    seen: set[str] = set()
    for executable, reads in _candidates():
        key = path_key(executable)
        if key in seen:
            continue
        seen.add(key)
        if not (executable.is_file() and os.access(executable, os.X_OK)):
            continue
        blocked = None
        for path in (executable, *reads):
            blocked = _blocked_by(path, blocked_roots)
            if blocked is not None:
                break
        if blocked is None:
            return str(executable)
        refused.append(f"{executable} (inside {blocked})")
    raise InterpreterUnavailable(
        "no Python that the sandbox can start was found ("
        + ("; ".join(refused) or "no interpreter on disk")
        + "). Neo's sandbox protects the folder Neo keeps its data in, so start Neo "
        "with a Python installed outside that folder, or set NEO_DATA_DIR to a "
        "separate folder."
    )


__all__ = ["InterpreterUnavailable", "sandbox_python"]
