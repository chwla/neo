"""The built-in engine, checked without a model or an engine download.

- Off by default: an installation that never turns it on starts nothing and creates
  nothing for it.
- The installer, against a fixture archive: the pinned fingerprint is enforced, an archive
  that escapes its folder is refused, and only the server, its libraries and licence
  files are kept, each recorded by hash.
- The supervisor and Neo's client, against a fake server (fake_llama_server.py): an
  instance starts, answers a chat and a streamed chat, and stops.
- What Neo saves of a new chat's instructions: a confined engine loads it at its next start,
  and the file handling works on every system.
- The sandbox on this runner's operating system: what Neo says it gets, and probes run
  inside the confined engine (Linux Landlock, macOS Seatbelt) or a low-integrity program
  (Windows) that show it is enforced. The protection is printed for the run's record.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
HERE = Path(__file__).resolve().parent
FAKE_SERVER = HERE / "fake_llama_server.py"
ROOT = Path(tempfile.mkdtemp(prefix="neo-native-check-"))

# Neo's data and the engine's home live in a throwaway folder, before Neo is imported.
for _name in [name for name in os.environ if name.upper().startswith("NEO_")]:
    del os.environ[_name]
os.environ.update({
    "NEO_DATA_DIR": str(ROOT / "data"),
    "NEO_DATABASE_URL": f"sqlite:///{(ROOT / 'data' / 'neo_memory.db').as_posix()}",
    "NEO_LLM_CONFIG_PATH": str(ROOT / "data" / "neo_llms.json"),
    "NEO_NATIVE_HOME": str(ROOT / "home"),
    "OLLAMA_BASE_URL": "http://127.0.0.1:9",
})

from app.core import config  # noqa: E402

config.Settings.model_config["env_file"] = None
config.get_settings.cache_clear()


@contextlib.contextmanager
def settings(**values: str):
    names = {f"NEO_{name.upper()}": str(value) for name, value in values.items()}
    saved = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    config.get_settings.cache_clear()
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        config.get_settings.cache_clear()


def _fake_interpreter() -> str:
    """A Python the confined engine is allowed to run.

    Engine sandboxes let it read the system's folders, not the user's home or a tool
    cache, so the runner's own Python may be out of reach. The fake needs no packages.
    """

    base = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
    if LINUX:
        system = ("/usr/", "/lib/", "/lib64/", "/bin/", "/sbin/")
        if not base.startswith(system) and os.path.exists("/usr/bin/python3"):
            return "/usr/bin/python3"
    elif sys.platform == "darwin":
        if Path(base).is_relative_to(Path.home()) and os.path.exists("/usr/bin/python3"):
            return "/usr/bin/python3"
    return base


def fake_runtime(folder: Path) -> Path:
    """A ``llama-server`` in ``folder`` that runs the fake engine (POSIX)."""

    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_llama_server.py"
    shutil.copyfile(FAKE_SERVER, script)
    server = folder / "llama-server"
    server.write_text(f'#!/bin/sh\nexec "{_fake_interpreter()}" -I "{script}" "$@"\n',
                      encoding="utf-8")
    server.chmod(server.stat().st_mode | stat.S_IXUSR)
    return server


def model_file(path: Path, **spec) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


# --------------------------------------------------------------------------- off by default


class OffByDefault(unittest.TestCase):
    def test_an_installation_that_never_turns_it_on_starts_and_creates_nothing(self):
        from app.services.native_runtime import supervisor
        from app.services.native_runtime.paths import native_home
        from app.services.native_runtime.service import runtime_status

        self.assertFalse(config.get_settings().native_runtime_enabled)
        home = native_home()
        supervisor.reap_orphans()  # what every Neo start runs
        status = runtime_status()
        self.assertFalse(status["enabled"])
        self.assertEqual(supervisor.supervisor().status(), [])
        self.assertFalse(home.exists(), f"{home} was created with the engine off")


# --------------------------------------------------------------------------- installer


def _archive(package, members: dict[str, bytes], modes: dict[str, int]) -> bytes:
    """``members`` under one top folder, as the upstream packages are laid out."""

    buffer = io.BytesIO()
    if package.is_zip:
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = modes.get(name, 0o644)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class InstallerAgainstAFixtureArchive(unittest.TestCase):
    def setUp(self):
        import hashlib

        from app.services.native_runtime import installer

        self.installer = installer
        self.home = Path(tempfile.mkdtemp(prefix="home-", dir=ROOT))
        self.enterContext(settings(native_home=self.home))
        try:
            real = installer.choose_package()
        except installer.InstallError as exc:
            self.skipTest(f"platform: {exc}")
        problems = installer.host.preflight(real)
        if problems:
            # Said to the user the same way; a runner image without them cannot install.
            self.skipTest(f"platform: {' '.join(problems)}")
        library = {"windows": "ggml-base.dll", "darwin": "libggml-base.dylib"}.get(
            real.os, "libggml-base.so")
        top = "llama-b12977/"
        # Answers the installer's start-up check like the pinned build.
        server = (b"#!/bin/sh\ncase \"$1\" in\n"
                  b"  --version) echo \"version: 1.1.1-dev (build 12977, commit 1579b0254)\" >&2 ;;\n"
                  b"  --list-devices) echo \"Available devices:\" ;;\n"
                  b"  *) exit 2 ;;\nesac\n")
        self.wanted = {real.server_name, "LICENSE", library}
        self.members = {
            top + real.server_name: server,
            top + "LICENSE": b"MIT License\n",
            top + library: b"library",
            # Present upstream, never kept: other tools, their libraries, anything else.
            top + "llama-cli": b"another tool",
            top + "libllama-cli-impl.so": b"another tool's library",
            top + "ggml-rpc-server": b"rpc",
            top + "README.md": b"not needed",
        }
        self.modes = {top + real.server_name: 0o755, top + "llama-cli": 0o755}
        data = _archive(real, self.members, self.modes)
        self.archive = Path(tempfile.mkdtemp(dir=ROOT)) / real.asset
        self.archive.write_bytes(data)
        self.package = dataclasses.replace(real, size=len(data),
                                           sha256=hashlib.sha256(data).hexdigest())
        if WINDOWS:
            # A script cannot pose as an .exe; Windows device sessions run the real
            # engine's start-up check.
            self.enterContext(patch.object(installer, "smoke_test",
                                           return_value={"version": "fake", "devices": []}))

    def _install(self, package=None, source=None):
        return self.installer.install(package or self.package, source_file=source or self.archive)

    def _nothing_installed(self):
        from app.services.native_runtime.paths import runtime_root

        self.assertFalse(self.installer.read_current().get("install_id"))
        root = runtime_root()
        left = [p.name for p in root.iterdir()] if root.exists() else []
        self.assertTrue(set(left) <= {".staging", "current.json"}, left)
        staging = root / ".staging"
        self.assertFalse(staging.exists() and any(staging.iterdir()), "staging left behind")

    def test_an_archive_that_does_not_match_the_pin_is_refused(self):
        data = bytearray(self.archive.read_bytes())
        data[len(data) // 2] ^= 0xFF
        other = self.archive.with_name("other-" + self.archive.name)
        other.write_bytes(bytes(data))
        with self.assertRaisesRegex(self.installer.InstallError, "fingerprint"):
            self._install(source=other)
        self._nothing_installed()

    def test_an_archive_that_leaves_its_folder_is_refused(self):
        import hashlib

        escaping = {**self.members, "llama-b12977/../../escaped.txt": b"outside"}
        data = _archive(self.package, escaping, self.modes)
        path = self.archive.with_name("escaping-" + self.archive.name)
        path.write_bytes(data)
        package = dataclasses.replace(self.package, size=len(data),
                                      sha256=hashlib.sha256(data).hexdigest())
        with self.assertRaisesRegex(self.installer.InstallError, "unsafe path"):
            self._install(package, path)
        self._nothing_installed()
        self.assertFalse(any(ROOT.rglob("escaped.txt")))

    def test_only_the_server_its_libraries_and_licences_are_kept_each_by_hash(self):
        current = self._install()
        folder = self.installer.install_dir(current["install_id"])
        kept = {p.name for p in folder.iterdir()} - {self.installer.RECORD}
        self.assertEqual(kept, self.wanted)
        record = self.installer.read_record(folder)
        self.assertEqual(set(record["files"]), self.wanted)
        self.assertEqual(record["archive_sha256"], self.package.sha256)
        self.assertEqual(self.installer.verify_install(folder)[0], True)
        (folder / "LICENSE").write_bytes(b"changed")
        ok, why = self.installer.verify_install(folder)
        self.assertFalse(ok)
        self.assertTrue(why)


# --------------------------------------------------------------------------- supervisor, client


@unittest.skipIf(WINDOWS, "platform: the Windows launch is checked in Windows device sessions")
class SupervisorAndClientAgainstAFakeServer(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="home-", dir=ROOT))
        server = fake_runtime(self.home.parent / f"runtime-{self.home.name}")
        self.enterContext(settings(native_home=self.home, native_runtime_path=server,
                                   native_sandbox="false", native_runtime_enabled="true"))

    def tearDown(self):
        from app.services.native_runtime import supervisor

        supervisor.supervisor().stop_all()

    def test_a_model_starts_answers_and_streams(self):
        from app.services.llm import LLMMessage
        from app.services.local_models import store
        from app.services.native_runtime import supervisor
        from app.services.native_runtime.client import NativeClient

        with store.staging() as staged:
            path = model_file(staged / "check.json", reply="Hello from the fake engine.")
            store.register(staged, {
                "id": "check-fake", "name": "Check fake", "mmproj": None, "source": "imported",
                "verified_source": False, "architecture": "llama", "kind": "chat",
                "context_length": 8192, "kv_bytes_per_token": None, "has_chat_template": True,
                "capabilities": {"source": "detected", "tools": "untested",
                                 "json_schema": True, "vision": False},
                "file": store.file_record(path, store.sha256_of(path)),
            })
        client = NativeClient("check-fake", timeout=30, num_predict=64)
        messages = [LLMMessage(role="user", content="Say hello.")]
        result = client.chat_with_metadata(messages)
        self.assertEqual(result.content.strip(), "Hello from the fake engine.")
        events = list(client.chat_stream(messages))
        streamed = "".join(e["content"] for e in events if e.get("type") == "chunk")
        self.assertEqual(streamed.strip(), "Hello from the fake engine.")
        self.assertGreater(sum(e.get("type") == "chunk" for e in events), 1)  # a piece at a time
        running = supervisor.supervisor().status()
        self.assertEqual(len(running), 1)
        self.assertEqual(running[0]["state"], "ready")
        supervisor.supervisor().stop_all()
        self.assertEqual(supervisor.supervisor().status(), [])


# --------------------------------------------------------------------------- saved instructions


def _register(name: str, **spec) -> None:
    from app.services.local_models import store

    with store.staging() as staged:
        path = model_file(staged / f"{name}.json", **spec)
        store.register(staged, {
            "id": name, "name": name, "mmproj": None, "source": "imported",
            "verified_source": False, "architecture": "llama", "kind": "chat",
            "context_length": 8192, "kv_bytes_per_token": None, "has_chat_template": True,
            "capabilities": {"source": "detected", "tools": "untested",
                             "json_schema": True, "vision": False},
            "file": store.file_record(path, store.sha256_of(path)),
        })


@unittest.skipIf(WINDOWS, "platform: the Windows launch is checked in Windows device sessions")
class SavedInstructionsInAConfinedEngine(unittest.TestCase):
    def test_the_next_start_has_already_read_a_new_chats_instructions(self):
        from app.services.llm import LLMMessage
        from app.services.native_runtime import saved_prompt, supervisor
        from app.services.native_runtime.client import NativeClient

        work = Path(tempfile.mkdtemp(prefix="saved-", dir=ROOT))
        server = fake_runtime(work / "runtime")
        rules = LLMMessage(role="system", content="You are Neo. Answer plainly.")
        asked = [rules, LLMMessage(role="user", content="Say hello.")]
        with settings(native_home=work / "home", native_runtime_path=server,
                      native_sandbox="true", native_runtime_enabled="true"):
            _register("saved-fake")
            try:
                NativeClient("saved-fake", timeout=30, num_predict=64).prime([rules], keep=True)
                self.assertEqual(len(list(saved_prompt.store().glob("*.bin"))), 1)
                supervisor.supervisor().stop_all()
                again = NativeClient("saved-fake", timeout=30, num_predict=64)
                cached = again.chat_with_metadata(asked).cached_tokens or 0
            finally:
                supervisor.supervisor().stop_all()
        # "<system>" and the words of the instructions, which only the first engine read.
        self.assertGreaterEqual(cached, 5)


class SavedInstructionsFiles(unittest.TestCase):
    """The file handling alone, on every system: a small server stands in for the engine."""

    def setUp(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from types import SimpleNamespace

        from app.services.native_runtime import saved_prompt
        from app.services.native_runtime.launch import LaunchConfig

        self.saved_prompt = saved_prompt
        self.work = Path(tempfile.mkdtemp(prefix="files-", dir=ROOT))
        self.enterContext(patch.object(saved_prompt, "store", lambda: self.work / "store"))
        self.enterContext(patch.object(saved_prompt, "MIN_FREE_BYTES", 0))
        self.enterContext(patch.object(saved_prompt, "MAX_FILE_BYTES", 1024))
        test = self

        class Engine(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = saved_prompt.folder(test.instance) / saved_prompt.FILE
                if self.path.endswith("save"):
                    path.write_bytes(b"state")
                    reply = {"n_saved": 3}
                else:
                    reply = {"n_restored": 3 if path.read_bytes() == b"state" else 0}
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        class Server(ThreadingHTTPServer):
            def server_bind(self) -> None:  # no DNS lookup of the address's name
                import socketserver

                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = self.server_address[:2]

        server = Server(("127.0.0.1", 0), Engine)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        model = model_file(self.work / "model.json")

        def launched(number: int) -> SimpleNamespace:
            folder = self.work / f"instance-{number}"
            (folder / "tmp" / "prompts").mkdir(parents=True)
            return SimpleNamespace(
                id=str(number), config=LaunchConfig(model=model, ctx=2048), folder=folder,
                port=server.server_port, key="key", runtime_build="b1", saved_prompt=None,
                prompt_kept=False)

        self.launched = launched
        self.instance = launched(1)

    def test_a_saved_start_is_loaded_again_and_a_damaged_one_is_dropped(self):
        self.assertTrue(self.saved_prompt.keep(self.instance, [1, 2, 3]))
        store = self.work / "store"
        self.assertEqual(sorted(p.suffix for p in store.iterdir()), [".bin", ".json"])
        for number in (2, 3):  # loading leaves it in place for the launch after
            self.instance = self.launched(number)
            self.saved_prompt.load(self.instance)
            self.assertEqual(self.instance.saved_prompt, self.saved_prompt.digest([1, 2, 3]))
        next(store.glob("*.bin")).write_bytes(b"damaged")
        self.instance = self.launched(4)
        self.saved_prompt.load(self.instance)
        self.assertIsNone(self.instance.saved_prompt)
        self.assertEqual(list(store.iterdir()), [])


# --------------------------------------------------------------------------- sandbox


def _record(protection) -> None:
    fields = protection if isinstance(protection, dict) else dataclasses.asdict(protection)
    print(f"\nnative-runtime protection on {sys.platform}: {json.dumps(fields)}", flush=True)


@unittest.skipIf(WINDOWS, "platform: Windows is checked by LowIntegrityOnWindows")
class EngineSandboxOnThisSystem(unittest.TestCase):
    def test_the_confined_engine_reads_writes_and_connects_only_where_allowed(self):
        from app.services.isolation.roots import data_root
        from app.services.native_runtime import sandbox, supervisor
        from app.services.native_runtime.launch import LaunchConfig

        work = Path(tempfile.mkdtemp(prefix="sandbox-", dir=ROOT))
        home = work / "home"
        server = fake_runtime(work / "runtime")
        with settings(native_home=home, native_runtime_path=server, native_sandbox="true"):
            expected = sandbox.protection()
            _record(expected)
            data = data_root()
            data.mkdir(parents=True, exist_ok=True)
            secret = data / "native-check-secret.txt"
            secret.write_text("memories")
            models = data / "native-check-models"
            models.mkdir(exist_ok=True)
            sibling = models / "other-model.gguf"
            sibling.write_text("not this one")
            outside = work / "outside.txt"
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            # Short: macOS limits a Unix socket's path to 104 bytes.
            unix_dir = Path(tempfile.mkdtemp(prefix="s", dir="/tmp"))
            unix = socket.socket(socket.AF_UNIX)
            unix.bind(str(unix_dir / "s.sock"))
            unix.listen(1)
            accepted: list = []

            def accept(sock) -> None:
                with contextlib.suppress(OSError):  # closed at the end, unconnected
                    accepted.append(sock.accept())

            for each in (listener, unix):
                threading.Thread(target=accept, args=(each,), daemon=True).start()
            model = model_file(
                models / "model.json",
                probe_read=[str(secret), str(sibling)],
                probe_write=[str(outside)],
                probe_connect=listener.getsockname()[1],
                probe_unix=str(unix_dir / "s.sock"),
            )
            sup = supervisor.Supervisor()
            try:
                instance = sup.ensure(LaunchConfig(model=model, ctx=2048))
                obtained = instance.protection
                _record(obtained)
                import http.client

                connection = http.client.HTTPConnection("127.0.0.1", instance.port, timeout=10)
                connection.request("GET", "/probe",
                                   headers={"Authorization": f"Bearer {instance.key}"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)  # it binds and serves on its own port
                probe = json.loads(response.read())
                connection.close()
            finally:
                sup.stop_all()
                listener.close()
                unix.close()
                shutil.rmtree(unix_dir, ignore_errors=True)
                secret.unlink()
        print(f"probes from inside the engine: {json.dumps(probe)}", flush=True)
        self.assertEqual(obtained.sandbox, expected.sandbox, obtained)
        self.assertEqual(obtained.level, expected.level, obtained)
        if obtained.level == "basic":
            # Honest about it, with the reason, rather than enforced.
            self.assertTrue(obtained.reason)
            return
        self.assertTrue(probe["read"][str(secret)].startswith("denied"), probe)
        self.assertTrue(probe["write"][str(outside)].startswith("denied"), probe)
        self.assertFalse(outside.exists())
        self.assertTrue(probe["unix"].startswith("denied"), probe)
        if obtained.sandbox == "landlock":
            self.assertTrue(probe["read"][str(sibling)].startswith("denied"), probe)
        if obtained.level == "full":
            self.assertTrue(probe["connect"].startswith("denied"), probe)
            self.assertEqual(accepted, [])


@unittest.skipUnless(WINDOWS, "platform: low integrity is Windows only")
class LowIntegrityOnWindows(unittest.TestCase):
    def test_a_low_integrity_program_cannot_write_your_files_but_can_write_its_own(self):
        from app.core.processes import ProcessTree
        from app.services.native_runtime import integrity, sandbox

        with settings(native_sandbox="true"):
            _record(sandbox.protection())
            self.assertEqual(sandbox.protection().sandbox, "low-integrity")
        work = Path(tempfile.mkdtemp(prefix="low-", dir=ROOT))
        own = work / "engine-tmp"
        own.mkdir()
        integrity.label_low(own)
        normal = work / "normal.txt"
        script = (
            "import json,sys\n"
            "out={}\n"
            "for name,path in (('normal',sys.argv[1]),('own',sys.argv[2])):\n"
            "    try:\n"
            "        open(path,'w').write('x'); out[name]='ok'\n"
            "    except OSError as e:\n"
            "        out[name]=f'denied:{e.errno}'\n"
            "print(json.dumps(out))\n"
            "sys.stdin.readline()\n"
        )
        tree = ProcessTree(
            [sys.executable, "-I", "-c", script, str(normal), str(own / "w.txt")],
            before_resume=integrity.lower, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True,
        )
        try:
            level = integrity.level(tree.process.pid)
            out, err = tree.process.communicate("\n", timeout=60)
        finally:
            tree.close()
        print(f"low-integrity probes: {out.strip()} (integrity RID {level:#x})", flush=True)
        self.assertEqual(level, integrity.LOW_RID)
        result = json.loads(out)
        self.assertTrue(result["normal"].startswith("denied"), err)
        self.assertFalse(normal.exists())
        self.assertEqual(result["own"], "ok")


def tearDownModule():
    shutil.rmtree(ROOT, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
