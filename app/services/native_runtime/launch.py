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

    def key(self) -> str:
        """Identifies the configuration: an instance is reused only for the same one."""

        raw = json.dumps({k: str(v) for k, v in asdict(self).items()}, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def readable_files(self) -> list[Path]:
        return [p for p in (self.model, self.mmproj) if p is not None]


def server_args(config: LaunchConfig, *, port: int, key_file: Path) -> list[str]:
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
        "-fa", "auto",
        "--reasoning-format", "deepseek",
    ]
    if config.threads:
        args += ["-t", str(config.threads)]
    if config.mmproj is not None:
        args += ["--mmproj", str(config.mmproj)]
    if config.embeddings:
        args += ["--embeddings"]
    return args
