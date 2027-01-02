"""Install Neo the way a person does, into a throwaway folder, then start, update and stop it.

    python .github/scripts/check_installer.py [--dist FOLDER]

Builds the release from the committed files, runs install.sh or install.ps1 against it, and
checks: the interface is served, a second start finds the first, a port somebody else holds is
avoided, an update keeps the data, a damaged download changes nothing, and stopping works. The
same for the Neo with an icon and no terminal, whose server ends when the icon's program does.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = os.name == "nt"
PORT = 8471


def get(port: int, path: str = "/", body: dict | None = None) -> str:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data,
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return reply.read().decode("utf-8", "replace")


class Installed:
    def __init__(self, home: Path, release: Path) -> None:
        self.home, self.release = home, release
        self.env = {**os.environ, "NEO_INSTALL_ROOT": str(home), "NEO_INSTALL_FROM": str(release),
                    "NEO_PORT": str(PORT), "PYTHONUNBUFFERED": "1"}
        self.env.pop("NEO_DATA_DIR", None)

    def install(self) -> subprocess.CompletedProcess:
        # On Windows as the README has it: the script's text goes straight to PowerShell.
        command = (["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                    f"Get-Content -Raw -LiteralPath '{self.release / 'install.ps1'}' | iex"]
                   if WINDOWS else ["sh", str(self.release / "install.sh")])
        done = subprocess.run(command, env=self.env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=900)
        print(done.stdout + done.stderr, flush=True)
        return done

    def versions(self) -> list[str]:
        return sorted(p.name for p in self.home.glob("app-*"))

    def entry(self) -> str:
        return str(self.home / ("neo.cmd" if WINDOWS else "neo"))

    def told(self, *words: str) -> str:
        """What Neo says to words that start nothing."""
        done = subprocess.run([self.entry(), *words], env=self.env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                              timeout=60)
        return done.stdout + done.stderr

    def start(self) -> tuple[subprocess.Popen, str]:
        options = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS
                   else {"start_new_session": True})
        process = subprocess.Popen([self.entry(), "--no-browser"], env=self.env, text=True,
                                   encoding="utf-8", errors="replace",
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, **options)
        said = ""
        while "http://" not in said:
            line = process.stdout.readline()
            if not line:
                raise AssertionError(f"Neo did not start: {said}")
            said += line
        return process, said

    def start_with_icon(self) -> subprocess.Popen:
        """As the entry in the Start menu or among the applications does."""

        command = ([str(self.home / "app" / ".venv" / "Scripts" / "pythonw.exe"), "-m", "app.desk",
                    "--data", str(self.home / "data")]
                   if WINDOWS else [str(self.home / "neo"), "app"])
        return subprocess.Popen([*command, "--no-browser"], env=self.env, stdin=subprocess.DEVNULL,
                                cwd=self.home / "app" if WINDOWS else None)


def check_icon(neo: Installed) -> None:
    process, note = neo.start_with_icon(), neo.home / "data" / "neo-desk.json"
    log = neo.home / "data" / "logs" / "neo.log"
    try:
        for _ in range(240):
            if note.exists() or process.poll() is not None:
                break
            time.sleep(0.25)
        assert note.exists() and process.poll() is None, (
            process.poll(), log.read_text("utf-8", "replace") if log.exists() else "no log")
        port = json.loads(note.read_text())["port"]
        assert "<title>Neo" in get(port) and "kept" in get(port, "/api/account-profiles")
        assert neo.start_with_icon().wait(30) == 0, "a second start did not find the first"
        assert process.poll() is None
    finally:
        process.kill() if WINDOWS else process.terminate()
        process.wait(60)
    wait_until_closed(port)


def stop(process: subprocess.Popen, port: int) -> None:
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        process.send_signal(signal.SIGINT)
    process.wait(60)
    # On Windows the process waited for is neo.cmd: the Neo it started ends a moment later.
    wait_until_closed(port)


def wait_until_closed(port: int) -> None:
    for _ in range(40):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return
        time.sleep(0.25)
    raise AssertionError("Neo still answers after it was stopped")


def main() -> None:
    # Windows writes to a log in a code page without every letter these programs print.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    dist = sys.argv[sys.argv.index("--dist") + 1:][:1] if "--dist" in sys.argv else []
    # A space, an accent and a letter no Western code page has: all are in people's names.
    work = Path(tempfile.mkdtemp(prefix="neo installér ł "))
    try:
        release, home = work / "release", work / "Neo"
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_release.py"), str(release),
                        *(["--dist", *dist] if dist else [])],
                       check=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        neo = Installed(home, release)
        assert neo.install().returncode == 0 and len(neo.versions()) == 1, "the install failed"

        # Files Neo reads beside its code: without this one the built-in search never starts.
        app = home / neo.versions()[0]
        subprocess.run(
            [str(app / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")), "-c",
             "from app.services.search.searxng_embedded import _settings_path as path; "
             "assert path().is_file(), path()"],
            cwd=app, env={**neo.env, "NEO_DATA_DIR": str(work / "check")}, check=True)

        for words, said in ((["--version"], "Neo 0."), (["--help"], "neo ask"),
                            (["app", "--help"], "neo ask"), (["strat"], 'not know "strat"')):
            assert said in neo.told(*words), (words, neo.told(*words))

        first, _ = neo.start()
        page = get(PORT)
        script = re.search(r'/assets/[^"]+\.js', page)
        assert "<title>Neo" in page and script and get(PORT, script[0]), "the interface is missing"
        get(PORT, "/api/account-profiles", {"username": "kept", "password": "correct horse staple"})
        second, said = neo.start()
        assert second.wait(30) == 0 and "already running" in said, said

        # An update while Neo runs: the running one goes on, the data stays.
        # However many come, the files of the one that runs stay until it is closed.
        for count in (2, 3):
            done = neo.install()
            assert done.returncode == 0 and len(neo.versions()) == count, neo.versions()
            assert "still running" in done.stdout, done.stdout
        assert app.is_dir() and "alive" in get(PORT, "/api/health/live")
        stop(first, PORT)
        updated, _ = neo.start()
        assert "kept" in get(PORT, "/api/account-profiles"), "the profile was lost in the update"
        stop(updated, PORT)
        check_icon(neo)

        with socket.socket() as other:
            if not WINDOWS:  # as a server binds: the Neo just stopped leaves the port in TIME_WAIT
                other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", PORT))
            other.listen()
            moved, said = neo.start()
            assert f":{PORT + 1}" in said and "<title>Neo" in get(PORT + 1), said
            stop(moved, PORT + 1)

        packed, before = release / "neo.tar.gz", neo.versions()
        packed.write_bytes(packed.read_bytes()[:-100])
        damaged = neo.install()
        assert "damaged" in damaged.stdout + damaged.stderr and neo.versions() == before
        again, _ = neo.start()
        stop(again, PORT)
        print("Installer: installed, started, updated with its data kept, and stopped.")
    finally:
        time.sleep(1 if WINDOWS else 0)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
