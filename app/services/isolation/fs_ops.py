"""Run reviewed workspace writes through the anchored helper and tooling policy."""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
from pathlib import Path

from app.core.config import active_profile_storage_dir
from app.services import isolation
from app.services.isolation import fs_helper, safe_fs
from app.services.isolation.interpreter import InterpreterUnavailable, sandbox_python


class FSOperationRefused(safe_fs.UnsafePath):
    """The reviewed version changed or the confined operation could not finish."""

    def __init__(self, message: str, *, reason: str = "", detail: str = "") -> None:
        super().__init__(message)
        self.reason = reason
        self.detail = detail


#: Everything the confined helper runs: these two modules, and nothing else of Neo's.
#: Their source is handed to the helper rather than imported from Neo's install
#: folder, because that folder is private to every sandboxed run whenever Neo keeps
#: its data beside the checkout, which is the default. Importing from it there failed
#: every write ("confined helper did not return a result"), and a run has no reason
#: to read Neo's code or its virtual environment anyway.
_HELPER_MODULES = (fs_helper, safe_fs)

#: The helper's entry point. It runs under ``-I -S``, so only the standard library
#: is on ``sys.path``; the packages above the two modules are empty stand-ins, not
#: Neo's real ``__init__`` files, and any other ``app`` import fails, which fails the
#: write closed.
_HELPER_START = """\
import importlib.abc, importlib.util, json, sys
sources = json.loads(sys.argv.pop(1))
class Sources(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name not in sources:
            return None
        return importlib.util.spec_from_loader(name, self, is_package=sources[name] is None)
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        source = sources[module.__name__]
        if source is not None:
            filename = "<neo>/" + module.__name__.replace(".", "/") + ".py"
            exec(compile(source, filename, "exec"), module.__dict__)
sys.meta_path.insert(0, Sources())
from app.services.isolation.fs_helper import main
raise SystemExit(main())
"""


@functools.cache
def _helper_sources() -> str:
    """The helper modules' source, keyed by module name, as one JSON argument."""

    sources: dict[str, str | None] = {}
    for module in _HELPER_MODULES:
        parts = module.__name__.split(".")
        for depth in range(1, len(parts)):
            sources.setdefault(".".join(parts[:depth]), None)
        loader = getattr(module, "__loader__", None)
        source = loader.get_source(module.__name__) if loader is not None else None
        if not source:
            raise FSOperationRefused(
                f"the source of {module.__name__} is not available", reason="untouched"
            )
        sources[module.__name__] = source
    return json.dumps(sources, sort_keys=True)


def _profile_id() -> str:
    storage = active_profile_storage_dir.get()
    return Path(storage).name if storage else ""


def apply(
    root: str | os.PathLike[str],
    relative: str,
    *,
    replacement: bytes | None,
    expected: bytes | None,
    permission_mode: int | None = None,
    exact: bool = False,
    temporary: str | None = None,
    expected_mode: int | None = None,
    identity: tuple[int, int] | None = None,
) -> None:
    """Write or delete only the exact file version the caller inspected.

    macOS uses the Seatbelt launcher. Other platforms have no validated tooling
    backend yet and retain the anchored operation, as the rollout plan specifies.
    A macOS launch that starts but fails attestation never falls back to a direct
    write.
    """

    target_root = Path(root)
    if not target_root.is_absolute():
        raise FSOperationRefused("workspace root is not absolute", reason="untouched")
    try:
        root_dev, root_ino = safe_fs.root_identity(target_root)
    except OSError as exc:
        if not exact:
            raise
        raise FSOperationRefused(str(exc), reason="untouched") from exc
    if identity is not None and identity != (root_dev, root_ino):
        raise FSOperationRefused("The folder has been replaced.", reason="untouched")
    if replacement is not None and len(replacement) > fs_helper.MAX_DATA_BYTES:
        raise FSOperationRefused("reviewed write is too large", reason="untouched")
    request = {
        "operation": "write" if replacement is not None else "delete",
        "relative": relative,
        "root_dev": root_dev,
        "root_ino": root_ino,
        "expect_exists": expected is not None,
        "expected_sha256": hashlib.sha256(expected).hexdigest()
        if expected is not None else None,
        "data_b64": base64.b64encode(replacement).decode("ascii")
        if replacement is not None else None,
        "permission_mode": permission_mode,
    }

    if temporary is not None and (not exact or not safe_fs.valid_temporary(temporary)):
        raise FSOperationRefused("Invalid temporary name.", reason="untouched")
    if exact:
        request.update(exact=True, expected_mode=expected_mode, temporary=temporary)

    if isolation.status()["supported"]:
        try:
            python = sandbox_python()
            result = isolation.run(
                [python, "-I", "-S", "-B", "-c", _HELPER_START, _helper_sources()],
                cwd=str(target_root),
                env={"PATH": os.defpath, "HOME": str(target_root)},
                purpose="fs_helper",
                profile_id=_profile_id(),
                workspace=str(target_root),
                timeout=45,
                stdin_text=json.dumps(request, sort_keys=True),
            )
        except InterpreterUnavailable as exc:
            if exact:
                raise FSOperationRefused(str(exc), reason="untouched") from exc
            # The attestation would refuse the same way; never a direct write.
            raise isolation.IsolationRefused(
                f"Neo did not start this run because its isolation self-check could not "
                f"start: {exc}"
            ) from exc
        except (isolation.IsolationRefused, isolation.IsolationUnavailable) as exc:
            if not exact:
                raise
            raise FSOperationRefused(str(exc), reason="untouched") from exc
        if result.quarantined:
            raise FSOperationRefused("confined helper cleanup failed")
        try:
            response = json.loads((result.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError, TypeError):
            raise FSOperationRefused("confined helper did not return a result") from None
        if not isinstance(response, dict) or (result.exit_code != 0 and response.get("ok")):
            raise FSOperationRefused("confined helper refused: failed")
        source = "confined helper"
    else:
        response = fs_helper.apply_request(target_root, request)
        source = "anchored operation"
    if response.get("ok") is not True:
        reason = response.get("reason") or "failed"
        if exact and reason == "invalid_request":
            reason = "untouched"
        raise FSOperationRefused(
            f"{source} refused: {reason}", reason=reason, detail=response.get("detail", ""),
        )


__all__ = ["FSOperationRefused", "apply"]
