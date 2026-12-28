"""Build what a release offers for download: Neo with its interface already built.

    python scripts/build_release.py OUT [--dist FOLDER]

Writes neo.tar.gz, neo.tar.gz.sha256, install.sh and install.ps1 into OUT. Only committed files
go in, so nothing private from the working folder can. --dist takes an interface built before
instead of running npm.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: What running Neo needs; the rest of the repository stays out.
SHIPPED = ["app", "docker/searxng/settings.yml", "scripts/setup_searxng.py",
           "scripts/setup_native_runtime.py", "pyproject.toml", "uv.lock", "README.md", "LICENSE",
           "NOTICE", "THIRD_PARTY_NOTICES.md"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--dist", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    def git(*words: str) -> bytes:
        done = subprocess.run(["git", "-C", str(ROOT), *words], check=True, capture_output=True)
        return done.stdout

    stamp = int(git("log", "-1", "--format=%ct"))
    with tempfile.TemporaryDirectory() as scratch:
        dist = args.dist
        if dist is None:
            tree = Path(scratch) / "tree"
            with tarfile.open(fileobj=io.BytesIO(git("archive", "HEAD", "frontend"))) as source:
                source.extractall(tree, filter="data")
            npm = shutil.which("npm") or "npm"
            for command in ("ci", "run build"):
                subprocess.run([npm, *command.split()], cwd=tree / "frontend", check=True)
            dist = tree / "frontend" / "dist"
        if not (dist / "index.html").is_file():
            raise SystemExit(f"{dist} holds no built interface")

        def plain(entry: tarfile.TarInfo) -> tarfile.TarInfo:
            # The same bytes for the same commit, and no trace of who built it.
            entry.uid = entry.gid = 0
            entry.uname = entry.gname = ""
            entry.mtime = stamp
            return entry

        packed = args.out / "neo.tar.gz"
        plain_tar = Path(scratch) / "neo.tar"
        plain_tar.write_bytes(git("archive", "--prefix=neo/", "HEAD", *SHIPPED))
        with tarfile.open(plain_tar, "a") as target:
            for file in sorted(p for p in dist.rglob("*") if p.is_file()):
                name = f"neo/frontend/dist/{file.relative_to(dist).as_posix()}"
                target.add(file, name, filter=plain)
        with packed.open("wb") as raw, gzip.GzipFile("", "wb", 9, raw, mtime=stamp) as squeezed:
            squeezed.write(plain_tar.read_bytes())
    digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    (args.out / "neo.tar.gz.sha256").write_text(f"{digest}  neo.tar.gz\n", encoding="ascii")
    for name in ("install.sh", "install.ps1"):
        (args.out / name).write_bytes(git("show", f"HEAD:{name}"))
    print(f"{packed} ({packed.stat().st_size / 1e6:.1f} MB) {digest}")


if __name__ == "__main__":
    main()
