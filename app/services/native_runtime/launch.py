"""The one place the engine's command line is built.

Every launch is loopback-only on a port Neo chose, with a per-launch key read from an
owner-only file (never on the command line, where any local user could read it), the
web interface, slot endpoints and network downloads off, and cross-origin requests
from web pages refused. Upstream flag renames are absorbed here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

HOST = "127.0.0.1"
#: Copies of the state kept for each prompt by a model with sliding or recurrent layers,
#: which can only go back to one of those. Upstream keeps 32, of up to 320 MB each. With 2,
#: the whole conversation is read again after every web answer (measured on b12977).
CHECKPOINTS = 3


@dataclass(frozen=True)
class LaunchConfig:
    model: Path
    ctx: int
    batch: int = 512
    ubatch: int = 512
    #: Prompt-cache RAM in MiB. Upstream's default is 8 GiB per model, which on a
    #: 16 GB machine is half of everything; Neo always sets it.
    cache_ram_mib: int = 1024
    parallel: int = 1
    threads: int | None = None
    mmproj: Path | None = None
    embeddings: bool = False
    #: ``gpu`` uses whatever accelerator the engine finds; ``cpu`` uses none.
    device: str = "gpu"
    #: Precision of the context's key/value cache: ``f16``, or ``q8_0`` for half the memory.
    kv_type: str = "f16"
    #: On the processor: a second copy of the weights, arranged for it.
    repack: bool = True
    #: The other files of a split model. The engine opens them itself, next to ``model``.
    parts: tuple[Path, ...] = ()

    def key(self) -> str:
        """Identifies the configuration: an instance is reused only for the same one."""

        raw = json.dumps({k: str(v) for k, v in asdict(self).items()}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def readable_files(self) -> list[Path]:
        return [p for p in (self.model, *self.parts, self.mmproj) if p is not None]


def server_args(
    config: LaunchConfig, *, port: int, key_file: Path, prompts: Path | None = None
) -> list[str]:
    args = [
        "-m", str(config.model),
        "--host", HOST,
        "--port", str(port),
        "--api-key-file", str(key_file),
        "--no-webui",
        "--no-slots",
        "--offline",
        "--cors-origins", "localhost",
        "--no-cors-credentials",
        "-c", str(config.ctx),
        "-np", str(config.parallel),
        "-b", str(config.batch),
        "-ub", str(config.ubatch),
        "--cache-ram", str(config.cache_ram_mib),
        "--ctx-checkpoints", str(CHECKPOINTS),
        "-fa", "auto",
        "--reasoning-format", "deepseek",
    ]
    if config.device == "cpu":
        args += ["--device", "none"]
    if not config.repack:
        args += ["--no-repack"]
    if config.kv_type != "f16":
        args += ["-ctk", config.kv_type, "-ctv", config.kv_type]
    if config.threads:
        args += ["-t", str(config.threads)]
    if config.mmproj is not None:
        args += ["--mmproj", str(config.mmproj)]
    if config.embeddings:
        args += ["--embeddings"]
    if prompts is not None:
        args += ["--slot-save-path", str(prompts)]  # ``saved_prompt``
    return args
