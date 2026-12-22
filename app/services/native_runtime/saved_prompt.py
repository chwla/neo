"""Keep what the engine has read of a new chat's instructions, so a restart need not read it again.

Every new chat starts with the same instructions, and reading them is most of the wait for a
first answer: ten seconds on a processor without a graphics card. The engine can write its
state to a file and load it again in a few hundredths of a second, so Neo keeps one such file
per model:

* saved after a new chat's instructions were read ahead (``client.prime``), when they differ
  from what the file holds, at most once per launch (they change with the date and the effort);
* loaded each time the model's engine starts. A prompt that starts differently is read as usual.

Only Neo's own instructions are kept, never a conversation or a rule the user wrote
(``WarmItem.general``). The engine is confined to its own temporary folder, so a file is moved
in for it to load and moved out again. The files are a cache: any failure means the
instructions are read as before.
"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import get_base_settings
from app.services.native_runtime.launch import HOST, LaunchConfig
from app.services.native_runtime.paths import ensure_private_dir

if TYPE_CHECKING:
    from app.services.native_runtime.supervisor import Instance

_LOG = logging.getLogger("neo.native_runtime.saved_prompt")
FILE = "start.bin"
_MIB = 1024 * 1024
#: One file is about 200 MB for a 4B model. Larger ones are not kept, nor more than this in all.
MAX_FILE_BYTES = 768 * _MIB
MAX_TOTAL_BYTES = 1536 * _MIB
#: A file no engine loaded for this long goes: its model was removed or is not used.
MAX_IDLE_SECONDS = 30 * 24 * 3600
#: Disk space that must stay free after saving.
MIN_FREE_BYTES = 4096 * _MIB
_TIMEOUT_SECONDS = 20.0


def store() -> Path:
    from app.services.isolation.roots import data_root

    return data_root() / "runtime" / "prompts"


def enabled(config: LaunchConfig) -> bool:
    return (
        bool(get_base_settings().native_saved_prompt)
        and not config.embeddings and config.parallel == 1
    )


def folder(instance: Instance) -> Path:
    """Where this instance's engine reads and writes its state: inside its own folder."""

    return instance.folder / "tmp" / "prompts"


def _name(instance: Instance) -> str:
    """The file's name: another engine build or model file never loads this one."""

    config = instance.config
    files = []
    for path in config.readable_files():
        info = path.stat()
        files.append([str(path), info.st_size, info.st_mtime_ns])
    material = json.dumps([instance.runtime_build, files, config.kv_type])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def digest(tokens: list[int]) -> str:
    return hashlib.sha256(json.dumps(tokens).encode("ascii")).hexdigest()


def _post(instance: Instance, action: str) -> dict[str, Any]:
    connection = http.client.HTTPConnection(HOST, instance.port, timeout=_TIMEOUT_SECONDS)
    try:
        connection.request(
            "POST", f"/slots/0?action={action}", body=json.dumps({"filename": FILE}),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {instance.key}"},
        )
        response = connection.getresponse()
        reply = json.loads(response.read(1_000_000) or b"{}")
        if response.status != 200:
            raise OSError(f"the engine answered {response.status}")
        return reply
    finally:
        connection.close()


def _forget(name: str) -> None:
    for path in (store() / f"{name}.json", store() / f"{name}.bin"):
        with contextlib.suppress(OSError):
            path.unlink()


def load(instance: Instance) -> None:
    """Give a just started engine the state kept for its model, if there is one."""

    if not enabled(instance.config):
        return
    try:
        name = _name(instance)
        kept, note = store() / f"{name}.bin", store() / f"{name}.json"
        if not kept.is_file():
            return
        about = json.loads(note.read_text(encoding="utf-8"))
        placed = folder(instance) / FILE
        os.replace(kept, placed)  # another Neo starting the same model now reads as usual
    except (OSError, ValueError):
        return
    started = time.perf_counter()
    try:
        restored = int(_post(instance, "restore").get("n_restored") or 0)
        if restored != int(about["tokens"]):
            raise ValueError(f"{restored} tokens restored")
        instance.saved_prompt = str(about["digest"])
        os.replace(placed, kept)
        os.utime(kept)  # the most recently used are the ones kept
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        _LOG.warning("native_saved_prompt_not_loaded id=%s error=%s", instance.id, exc)
        instance.saved_prompt = None
        with contextlib.suppress(OSError):
            placed.unlink()
        _forget(name)
        return
    _LOG.info("native_saved_prompt_loaded id=%s tokens=%s ms=%d", instance.id, restored,
              (time.perf_counter() - started) * 1000)


def keep(instance: Instance, tokens: list[int]) -> bool:
    """Save the state of an engine that has just read exactly ``tokens``."""

    mark = digest(tokens)
    if not enabled(instance.config) or instance.prompt_kept or instance.saved_prompt == mark:
        return False
    instance.prompt_kept = True  # tried once per launch, whatever comes of it
    placed = folder(instance) / FILE
    try:
        root = ensure_private_dir(store())
        if shutil.disk_usage(root).free < MIN_FREE_BYTES + MAX_FILE_BYTES:
            return False
        name = _name(instance)
        saved = int(_post(instance, "save").get("n_saved") or 0)
        if saved != len(tokens) or placed.stat().st_size > MAX_FILE_BYTES:
            return False
        if os.name != "nt":
            os.chmod(placed, 0o600)
        _forget(name)  # never a new file beside the old one's description, or the reverse
        os.replace(placed, root / f"{name}.bin")
        draft = root / f"{name}.json.part"
        draft.write_text(json.dumps({"digest": mark, "tokens": saved}), encoding="utf-8")
        os.replace(draft, root / f"{name}.json")
        _trim(root, name)
        instance.saved_prompt = mark
    except (OSError, ValueError, http.client.HTTPException) as exc:
        _LOG.warning("native_saved_prompt_not_kept id=%s error=%s", instance.id, exc)
        return False
    finally:
        with contextlib.suppress(OSError):
            placed.unlink()
    return True


def _trim(root: Path, newest: str) -> None:
    """Drop files long unused or past the limit, never the one just saved."""

    files = sorted(((path.stat(), path) for path in root.glob("*.bin")),
                   key=lambda item: item[0].st_mtime, reverse=True)
    total, now = 0, time.time()
    for info, path in files:
        total += info.st_size
        if path.stem != newest and (
            total > MAX_TOTAL_BYTES or now - info.st_mtime > MAX_IDLE_SECONDS
        ):
            _forget(path.stem)
