"""Install Neo's built-in engine (llama.cpp's llama-server) ahead of time.

Neo can install it from Settings. Run this instead to do it up front, offline from an
archive you downloaded yourself, or to inspect or roll back an install:

    python scripts/setup_native_runtime.py                       # download and install
    python scripts/setup_native_runtime.py --from-file ARCHIVE   # install a downloaded archive
    python scripts/setup_native_runtime.py --status
    python scripts/setup_native_runtime.py --rollback

The archive must be the exact release asset Neo pins (data/runtime_manifest.json): its
sha256 is checked either way. The engine goes into Neo's app-data folder, never into
Neo's own environment.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.native_runtime import installer, manifest  # noqa: E402
from app.services.native_runtime.service import runtime_status  # noqa: E402


def _print_progress(progress: installer.Progress) -> None:
    if progress.total:
        print(f"{progress.stage}: {progress.done * 100 // progress.total}%", flush=True)
    else:
        print(f"{progress.stage} {progress.message}".rstrip(), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Neo's built-in engine.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--from-file", type=Path, help="install this downloaded release archive")
    group.add_argument("--status", action="store_true", help="show what is installed")
    group.add_argument("--rollback", action="store_true", help="go back to the previous build")
    parser.add_argument("--package", help="a manifest package name (default: this machine's)")
    args = parser.parse_args()

    if args.status:
        print(json.dumps(runtime_status(), indent=2))
        return 0
    try:
        if args.rollback:
            current = installer.rollback()
            print(f"Now using {current['install_id']}.")
            return 0
        package = None
        if args.package:
            package = manifest.load().packages.get(args.package)
            if package is None:
                print(f"There is no engine package called {args.package}.")
                return 2
        current = installer.install(package, source_file=args.from_file, progress=_print_progress)
    except installer.InstallError as exc:
        print(f"Not installed: {exc}")
        return 1
    print(f"Installed {current['install_id']}. Restart Neo if it is running.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
