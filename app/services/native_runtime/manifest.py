"""The pinned engine build: which archive each platform gets and the digest it must have.

``data/runtime_manifest.json`` names one upstream llama.cpp release, the nightly build it
points at, and for every platform package the release asset, its size and its sha256
(GitHub's published asset digest, checked against the build's signed provenance when the
pin was chosen). Changing the pin is a reviewed edit of that file, nothing else.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_MANIFEST = Path(__file__).with_name("data") / "runtime_manifest.json"
DOWNLOAD_HOST = "github.com"
#: Hosts GitHub sends a release download to. Any other redirect target is refused.
REDIRECT_HOSTS = frozenset(
    {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
)


@dataclass(frozen=True)
class Package:
    name: str
    os: str
    arch: str
    accelerators: tuple[str, ...]
    min_os: str
    asset: str
    size: int
    sha256: str
    #: Where this package has actually been run and checked; empty means not yet.
    validated: str

    @property
    def is_zip(self) -> bool:
        return self.asset.endswith(".zip")

    @property
    def server_name(self) -> str:
        return "llama-server.exe" if self.os == "windows" else "llama-server"


@dataclass(frozen=True)
class Manifest:
    repository: str
    release: str
    build: str
    commit: str
    packages: dict[str, Package]

    def url(self, package: Package) -> str:
        return f"https://{DOWNLOAD_HOST}/{self.repository}/releases/download/{self.build}/{package.asset}"

    def install_id(self, package: Package) -> str:
        """The folder name one installed build of one package lives under."""

        return f"{self.build}-{package.name}"


@lru_cache
def load() -> Manifest:
    raw = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    upstream = raw["upstream"]
    packages = {
        name: Package(
            name=name,
            os=entry["os"],
            arch=entry["arch"],
            accelerators=tuple(entry["accelerators"]),
            min_os=entry.get("min_os", ""),
            asset=entry["asset"],
            size=int(entry["size"]),
            sha256=entry["sha256"].lower(),
            validated=entry.get("validated", ""),
        )
        for name, entry in raw["packages"].items()
    }
    return Manifest(
        repository=upstream["repository"],
        release=upstream["release"],
        build=upstream["build"],
        commit=upstream["commit"],
        packages=packages,
    )
