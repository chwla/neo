"""Neo's built-in SearXNG installs itself, on every platform, without touching Neo's packages.

* The commit Neo installs is the one the Docker image bakes in.
* The download is unpacked whole or not at all, without the development-only folders, and
  without file names Windows cannot hold (SearXNG's tree has some).
* SearXNG's packages go into its own folder with ``pip --target``, never Neo's environment,
  and that folder comes after Neo's on the import path.
* Neo installs it on first start when it is missing, unless told not to, and boots it after.
* SearXNG imports on Windows, which needs a stand-in for the Unix-only ``pwd`` module.
* An environment without pip (one made by ``uv sync``) still installs it: pip runs from the
  wheel inside Python's ``ensurepip``, else uv does it; Neo's environment gains nothing.
* A failed automatic install is written down; later starts wait an hour, four hours, then a
  day before trying again, unless the environment changed; an explicit install always runs.
* The installer runs without a terminal and under a time limit, and is stopped with whatever
  it started; only the last lines of its output are kept, redacted before any log; a failure
  is a category with a fixed message, so no secret it printed reaches the log, the status, the
  record or the error. Packages are swapped in whole, an interrupted swap is settled, and one
  process installs at a time, the installer holding the lock as long as it runs.
"""

import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.search import searxng_embedded, searxng_install

ROOT = Path(__file__).resolve().parents[2]


def archive(commit, files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, text in files.items():
            zipped.writestr(f"searxng-{commit}/{name}", text)
    return buffer.getvalue()


def fake_run(argv, **_kwargs):
    """Stands in for the installer: fills its --target folder and succeeds."""
    target = Path(argv[argv.index("--target") + 1])
    target.mkdir(parents=True, exist_ok=True)
    (target / "installed").write_text("")
    return 0, []


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class InstallChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def download(self, files):
        payload = archive(searxng_install.SEARXNG_COMMIT, files)
        return patch.object(searxng_install.urllib.request, "urlopen",
                            return_value=Response(payload))

    def test_the_image_and_a_local_install_use_the_same_commit(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        pinned = re.search(r"ARG SEARXNG_COMMIT=([0-9a-f]{40})", dockerfile).group(1)
        self.assertEqual(pinned, searxng_install.SEARXNG_COMMIT)

    def test_download_unpacks_only_what_runs(self):
        files = {
            "searx/webapp.py": "app = None\n",
            "requirements.txt": "flask==3.1.3\n",
            "utils/templates/etc/searxng.conf:socket": "unix only\n",
            "docs/index.rst": "docs\n",
            "searx/odd:name.py": "never written\n",
        }
        (self.source / ".deps" / "kept").mkdir(parents=True)  # packages already installed
        with self.download(files):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertTrue((self.source / "searx" / "webapp.py").is_file())
        self.assertFalse((self.source / "utils").exists())
        self.assertFalse((self.source / "docs").exists())
        self.assertFalse(any(":" in p.name for p in self.source.rglob("*")))
        self.assertEqual((self.source / searxng_install.MARKER).read_text(),
                         searxng_install.SEARXNG_COMMIT)
        self.assertTrue((self.source / "searx" / "version_frozen.py").is_file())
        self.assertTrue((self.source / ".deps" / "kept").is_dir())
        self.assertFalse(self.source.with_name("searxng.download").exists())

    def test_a_broken_download_leaves_no_tree_behind(self):
        with self.download({"README.md": "not searxng\n"}), self.assertRaises(RuntimeError):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertFalse(self.source.exists())
        self.assertFalse(searxng_install.source_present())

    def test_packages_go_into_their_own_folder(self):
        # Neo's Python has pip here; InstallerChecks covers environments without it.
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()), \
                patch.object(searxng_install, "_run", side_effect=fake_run) as run:
            searxng_install.install_packages(log=lambda _: None)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], [sys.executable, "-m", "pip", "install"])
        # Installed beside, then swapped in whole as .deps.
        self.assertEqual(command[command.index("--target") + 1],
                         str(self.source / ".deps.partial"))
        self.assertTrue((self.source / ".deps" / "installed").exists())
        self.assertFalse((self.source / ".deps.partial").exists())
        self.assertEqual(command[command.index("-r") + 1], str(self.source / "requirements.txt"))

    def test_its_folder_comes_after_neos_own(self):
        (self.source / ".deps").mkdir(parents=True)
        deps = str(self.source / ".deps")
        self.addCleanup(lambda: deps in sys.path and sys.path.remove(deps))
        searxng_install.add_deps_to_path()
        self.assertEqual(sys.path[-1], deps)
        self.assertLess(sys.path.index(sys.prefix) if sys.prefix in sys.path else -1,
                        sys.path.index(deps))

    def test_what_counts_as_installed(self):
        self.assertTrue(searxng_install.needs_install())
        (self.source / "searx").mkdir(parents=True)
        (self.source / "searx" / "webapp.py").write_text("")
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=None):
            self.assertTrue(searxng_install.needs_install())
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()):
            self.assertFalse(searxng_install.needs_install())

    def test_background_install_boots_it_and_never_raises(self):
        with patch.object(searxng_install, "install") as install, \
                patch.object(searxng_embedded, "warm_up") as warm, \
                patch.object(searxng_embedded, "reset_for_tests") as reset:
            searxng_install.install_in_background().join(5)
        install.assert_called_once()
        reset.assert_called_once()
        warm.assert_called_once()
        with patch.object(searxng_install, "install", side_effect=OSError("offline")), \
                patch.object(searxng_embedded, "warm_up") as warm:
            searxng_install.install_in_background().join(5)
        warm.assert_not_called()


class InstallerChecks(unittest.TestCase):
    """Which tool installs SearXNG's packages, in environments with and without pip."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def no_pip(self):
        real = searxng_install.importlib.util.find_spec
        return patch.object(searxng_install.importlib.util, "find_spec",
                            side_effect=lambda name, *a: None if name == "pip" else real(name, *a))

    def test_pip_is_used_when_neos_python_has_it(self):
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()):
            self.assertEqual(searxng_install.installer(), ("pip", [sys.executable, "-m", "pip"]))

    def test_without_pip_it_runs_from_the_bundled_wheel(self):
        wheel = Path(self.temp.name) / "pip-99.0-py3-none-any.whl"
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=wheel):
            name, command = searxng_install.installer()
        self.assertEqual(name, "bundled pip")
        self.assertEqual(command, [sys.executable, str(wheel / "pip")])

    def test_without_pip_or_a_bundled_wheel_uv_installs_it(self):
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=None), \
                patch.dict(searxng_install.os.environ, {"UV": "/opt/uv/bin/uv"}):
            self.assertEqual(searxng_install.installer(), ("uv", ["/opt/uv/bin/uv", "pip"]))
            with patch.object(searxng_install, "_run", side_effect=fake_run) as run:
                searxng_install.install_packages(log=lambda _: None)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["/opt/uv/bin/uv", "pip", "install"])
        self.assertEqual(command[command.index("--python") + 1], sys.executable)
        self.assertEqual(command[command.index("--target") + 1],
                         str(self.source / ".deps.partial"))
        self.assertTrue((self.source / ".deps" / "installed").exists())
        self.assertNotIn("--disable-pip-version-check", command)  # not a uv option

    def test_with_no_installer_at_all_the_error_says_what_is_missing(self):
        env = {k: v for k, v in searxng_install.os.environ.items() if k != "UV"}
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=None), \
                patch.dict(searxng_install.os.environ, env, clear=True), \
                patch.object(searxng_install.shutil, "which", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "no pip.*uv was not found"):
            searxng_install.installer()

    def test_the_bundled_wheel_really_runs_pip(self):
        wheel = searxng_install._bundled_pip()
        if wheel is None:
            self.skipTest("platform: this Python has no ensurepip wheel")
        result = subprocess.run([sys.executable, str(wheel / "pip"), "--version"],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(wheel), result.stdout)

    def test_a_failing_installer_is_reported_by_category_and_its_tail_logged(self):
        logged = []
        with patch.object(searxng_install, "_run", return_value=(
                1, ["Collecting flask", "ERROR: No matching distribution found for flask"])), \
                self.assertRaises(searxng_install.InstallError) as caught:
            searxng_install.install_packages(log=logged.append)
        self.assertEqual(caught.exception.category, "network")
        self.assertIn("internet connection", str(caught.exception))
        self.assertIn("exit 1", str(caught.exception))
        self.assertNotIn("No matching", str(caught.exception))
        self.assertTrue(any("No matching" in line for line in logged))


class RetryChecks(unittest.TestCase):
    """A failed automatic install is not repeated on every start."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.record = Path(self.temp.name) / "searxng.install-failed.json"
        searxng_install.state.update(status="idle", error="")
        self.addCleanup(searxng_install.state.update, status="idle", error="")
        self.now = 1_800_000_000.0
        clock = patch.object(searxng_install.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def fail_once(self):
        with patch.object(searxng_install, "fetch_source",
                          side_effect=searxng_install.InstallError("network")), \
                self.assertRaises(RuntimeError):
            searxng_install.install()

    def automatic_start(self):
        with patch.object(searxng_install, "install") as install, \
                patch.object(searxng_embedded, "warm_up"), \
                patch.object(searxng_embedded, "reset_for_tests"):
            thread = searxng_install.install_in_background(automatic=True)
            if thread is not None:
                thread.join(5)
        return install.called

    def test_a_failure_is_written_down_and_success_clears_it(self):
        self.fail_once()
        record = json.loads(self.record.read_text())
        self.assertEqual(record["failures"], 1)
        self.assertEqual(record["commit"], searxng_install.SEARXNG_COMMIT)
        self.assertEqual(record["python"], sys.executable)
        self.assertIn("internet connection", record["error"])
        self.assertEqual(record["category"], "network")
        with patch.object(searxng_install, "fetch_source"), \
                patch.object(searxng_install, "install_packages"):
            searxng_install.install()
        self.assertFalse(self.record.exists())
        self.assertEqual(searxng_install.state["status"], "installed")

    def test_starts_wait_an_hour_then_four_then_a_day(self):
        waits = []
        for _ in range(4):
            self.fail_once()
            due = searxng_install.next_automatic_attempt()
            waits.append(round(due - self.now))
            self.assertFalse(self.automatic_start())
            self.now = due + 1
            self.assertTrue(self.automatic_start())
        self.assertEqual(waits, [3600, 4 * 3600, 24 * 3600, 24 * 3600])

    def test_a_skipped_start_reports_the_recorded_error(self):
        self.fail_once()
        searxng_install.state.update(status="idle", error="")
        self.assertFalse(self.automatic_start())
        self.assertEqual(searxng_install.state["status"], "failed")
        self.assertIn("internet connection", searxng_install.state["error"])
        self.assertEqual(searxng_install.state["category"], "network")
        self.assertIsNotNone(searxng_install.state["next_attempt"])

    def test_a_changed_environment_tries_again_at_once(self):
        self.fail_once()
        with patch.object(searxng_install.sys, "executable", "/elsewhere/python"):
            self.assertTrue(self.automatic_start())
        record = json.loads(self.record.read_text())
        record["commit"] = "0" * 40
        self.record.write_text(json.dumps(record))
        self.assertTrue(self.automatic_start())

    def test_an_explicit_install_ignores_the_delay(self):
        self.fail_once()
        self.assertIsNotNone(searxng_install.next_automatic_attempt())
        with patch.object(searxng_install, "fetch_source") as fetch, \
                patch.object(searxng_install, "install_packages"):
            searxng_install.install()
        fetch.assert_called_once()

    def test_an_unreadable_record_or_a_clock_set_back_does_not_block(self):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        self.record.write_text("{not json")
        self.assertIsNone(searxng_install.next_automatic_attempt())
        self.record.unlink()
        self.fail_once()
        self.now -= 7200  # the clock went back two hours
        self.assertIsNone(searxng_install.next_automatic_attempt())

    def test_offline_download_says_so(self):
        offline = searxng_install.urllib.error.URLError(OSError(8, "nodename nor servname"))
        with patch.object(searxng_install.urllib.request, "urlopen", side_effect=offline), \
                self.assertRaisesRegex(RuntimeError, "Could not download SearXNG.*internet"):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertFalse(self.source.exists())

    def test_boot_explains_a_failed_install(self):
        (self.source / "searx").mkdir(parents=True)
        (self.source / "searx" / "webapp.py").write_text("")
        searxng_install.state.update(status="failed", error="Installing failed (exit 1): boom")
        searxng_embedded.reset_for_tests()
        self.addCleanup(searxng_embedded.reset_for_tests)
        with patch.object(searxng_install, "packages_present", return_value=False):
            self.assertIsNone(searxng_embedded._boot())
        self.assertIn("could not be installed: Installing failed (exit 1): boom",
                      searxng_embedded._BOOT_ERROR)
        self.assertIn("setup_searxng.py", searxng_embedded._BOOT_ERROR)

    def test_health_does_not_call_a_tree_without_its_packages_available(self):
        from app.api.routes import health

        with patch.object(health, "source_available", return_value=True), \
                patch.object(searxng_install, "packages_present", return_value=False):
            self.assertFalse(health._search_available("searxng", ""))
        with patch.object(health, "source_available", return_value=True), \
                patch.object(searxng_install, "packages_present", return_value=True):
            self.assertTrue(health._search_available("searxng", ""))


class StartupChecks(unittest.TestCase):
    def run_startup(self, *, provider="searxng", missing=True, auto=True):
        from app import main

        settings = SimpleNamespace(web_search_provider=provider, searxng_auto_install=auto)
        with patch.object(main, "get_settings", return_value=settings), \
                patch.object(searxng_install, "needs_install", return_value=missing), \
                patch.object(searxng_install, "install_in_background") as install, \
                patch.object(main.threading, "Thread") as thread:
            main._warm_embedded_searxng()
        return install.called, thread.called

    def test_first_start_installs_it(self):
        self.assertEqual(self.run_startup(), (True, False))

    def test_installed_it_is_only_warmed(self):
        self.assertEqual(self.run_startup(missing=False), (False, True))

    def test_auto_install_can_be_turned_off(self):
        self.assertEqual(self.run_startup(auto=False), (False, False))

    def test_another_provider_installs_nothing(self):
        self.assertEqual(self.run_startup(provider="duckduckgo"), (False, False))


class WindowsChecks(unittest.TestCase):
    def test_pwd_stand_in_on_windows_only(self):
        modules = {k: v for k, v in sys.modules.items() if k != "pwd"}
        with patch.dict(sys.modules, modules, clear=True), \
                patch.object(searxng_embedded.os, "name", "nt"):
            searxng_embedded._windows_compat()
            entry = sys.modules["pwd"].getpwuid(0)
            self.assertTrue(entry.pw_name)
            self.assertEqual(entry.pw_uid, 0)
        with patch.dict(sys.modules, modules, clear=True), \
                patch.object(searxng_embedded.os, "name", "posix"):
            searxng_embedded._windows_compat()
            self.assertNotIn("pwd", sys.modules)


"""Neo's built-in SearXNG installs itself, on every platform, without touching Neo's packages.

* The commit Neo installs is the one the Docker image bakes in.
* The download is unpacked whole or not at all, without the development-only folders, and
  without file names Windows cannot hold (SearXNG's tree has some).
* SearXNG's packages go into its own folder with ``pip --target``, never Neo's environment,
  and that folder comes after Neo's on the import path.
* Neo installs it on first start when it is missing, unless told not to, and boots it after.
* SearXNG imports on Windows, which needs a stand-in for the Unix-only ``pwd`` module.
* An environment without pip (one made by ``uv sync``) still installs it: pip runs from the
  wheel inside Python's ``ensurepip``, else uv does it; Neo's environment gains nothing.
* A failed automatic install is written down; later starts wait an hour, four hours, then a
  day before trying again, unless the environment changed; an explicit install always runs.
* The installer runs without a terminal and under a time limit, and is stopped with whatever
  it started; only the last lines of its output are kept, redacted before any log; a failure
  is a category with a fixed message, so no secret it printed reaches the log, the status, the
  record or the error. Packages are swapped in whole, an interrupted swap is settled, and one
  process installs at a time, the installer holding the lock as long as it runs.
"""

import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services.search import searxng_embedded, searxng_install

ROOT = Path(__file__).resolve().parents[2]


def archive(commit, files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, text in files.items():
            zipped.writestr(f"searxng-{commit}/{name}", text)
    return buffer.getvalue()


def fake_run(argv, **_kwargs):
    """Stands in for the installer: fills its --target folder and succeeds."""
    target = Path(argv[argv.index("--target") + 1])
    target.mkdir(parents=True, exist_ok=True)
    (target / "installed").write_text("")
    return 0, []


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class InstallChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def download(self, files):
        payload = archive(searxng_install.SEARXNG_COMMIT, files)
        return patch.object(searxng_install.urllib.request, "urlopen",
                            return_value=Response(payload))

    def test_the_image_and_a_local_install_use_the_same_commit(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        pinned = re.search(r"ARG SEARXNG_COMMIT=([0-9a-f]{40})", dockerfile).group(1)
        self.assertEqual(pinned, searxng_install.SEARXNG_COMMIT)

    def test_download_unpacks_only_what_runs(self):
        files = {
            "searx/webapp.py": "app = None\n",
            "requirements.txt": "flask==3.1.3\n",
            "utils/templates/etc/searxng.conf:socket": "unix only\n",
            "docs/index.rst": "docs\n",
            "searx/odd:name.py": "never written\n",
        }
        (self.source / ".deps" / "kept").mkdir(parents=True)  # packages already installed
        with self.download(files):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertTrue((self.source / "searx" / "webapp.py").is_file())
        self.assertFalse((self.source / "utils").exists())
        self.assertFalse((self.source / "docs").exists())
        self.assertFalse(any(":" in p.name for p in self.source.rglob("*")))
        self.assertEqual((self.source / searxng_install.MARKER).read_text(),
                         searxng_install.SEARXNG_COMMIT)
        self.assertTrue((self.source / "searx" / "version_frozen.py").is_file())
        self.assertTrue((self.source / ".deps" / "kept").is_dir())
        self.assertFalse(self.source.with_name("searxng.download").exists())

    def test_a_broken_download_leaves_no_tree_behind(self):
        with self.download({"README.md": "not searxng\n"}), self.assertRaises(RuntimeError):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertFalse(self.source.exists())
        self.assertFalse(searxng_install.source_present())

    def test_packages_go_into_their_own_folder(self):
        # Neo's Python has pip here; InstallerChecks covers environments without it.
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()), \
                patch.object(searxng_install, "_run", side_effect=fake_run) as run:
            searxng_install.install_packages(log=lambda _: None)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], [sys.executable, "-m", "pip", "install"])
        # Installed beside, then swapped in whole as .deps.
        self.assertEqual(command[command.index("--target") + 1],
                         str(self.source / ".deps.partial"))
        self.assertTrue((self.source / ".deps" / "installed").exists())
        self.assertFalse((self.source / ".deps.partial").exists())
        self.assertEqual(command[command.index("-r") + 1], str(self.source / "requirements.txt"))

    def test_its_folder_comes_after_neos_own(self):
        (self.source / ".deps").mkdir(parents=True)
        deps = str(self.source / ".deps")
        self.addCleanup(lambda: deps in sys.path and sys.path.remove(deps))
        searxng_install.add_deps_to_path()
        self.assertEqual(sys.path[-1], deps)
        self.assertLess(sys.path.index(sys.prefix) if sys.prefix in sys.path else -1,
                        sys.path.index(deps))

    def test_what_counts_as_installed(self):
        self.assertTrue(searxng_install.needs_install())
        (self.source / "searx").mkdir(parents=True)
        (self.source / "searx" / "webapp.py").write_text("")
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=None):
            self.assertTrue(searxng_install.needs_install())
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()):
            self.assertFalse(searxng_install.needs_install())

    def test_background_install_boots_it_and_never_raises(self):
        with patch.object(searxng_install, "install") as install, \
                patch.object(searxng_embedded, "warm_up") as warm, \
                patch.object(searxng_embedded, "reset_for_tests") as reset:
            searxng_install.install_in_background().join(5)
        install.assert_called_once()
        reset.assert_called_once()
        warm.assert_called_once()
        with patch.object(searxng_install, "install", side_effect=OSError("offline")), \
                patch.object(searxng_embedded, "warm_up") as warm:
            searxng_install.install_in_background().join(5)
        warm.assert_not_called()


class InstallerChecks(unittest.TestCase):
    """Which tool installs SearXNG's packages, in environments with and without pip."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)

    def no_pip(self):
        real = searxng_install.importlib.util.find_spec
        return patch.object(searxng_install.importlib.util, "find_spec",
                            side_effect=lambda name, *a: None if name == "pip" else real(name, *a))

    def test_pip_is_used_when_neos_python_has_it(self):
        with patch.object(searxng_install.importlib.util, "find_spec", return_value=object()):
            self.assertEqual(searxng_install.installer(), ("pip", [sys.executable, "-m", "pip"]))

    def test_without_pip_it_runs_from_the_bundled_wheel(self):
        wheel = Path(self.temp.name) / "pip-99.0-py3-none-any.whl"
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=wheel):
            name, command = searxng_install.installer()
        self.assertEqual(name, "bundled pip")
        self.assertEqual(command, [sys.executable, str(wheel / "pip")])

    def test_without_pip_or_a_bundled_wheel_uv_installs_it(self):
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=None), \
                patch.dict(searxng_install.os.environ, {"UV": "/opt/uv/bin/uv"}):
            self.assertEqual(searxng_install.installer(), ("uv", ["/opt/uv/bin/uv", "pip"]))
            with patch.object(searxng_install, "_run", side_effect=fake_run) as run:
                searxng_install.install_packages(log=lambda _: None)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["/opt/uv/bin/uv", "pip", "install"])
        self.assertEqual(command[command.index("--python") + 1], sys.executable)
        self.assertEqual(command[command.index("--target") + 1],
                         str(self.source / ".deps.partial"))
        self.assertTrue((self.source / ".deps" / "installed").exists())
        self.assertNotIn("--disable-pip-version-check", command)  # not a uv option

    def test_with_no_installer_at_all_the_error_says_what_is_missing(self):
        env = {k: v for k, v in searxng_install.os.environ.items() if k != "UV"}
        with self.no_pip(), patch.object(searxng_install, "_bundled_pip", return_value=None), \
                patch.dict(searxng_install.os.environ, env, clear=True), \
                patch.object(searxng_install.shutil, "which", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "no pip.*uv was not found"):
            searxng_install.installer()

    def test_the_bundled_wheel_really_runs_pip(self):
        wheel = searxng_install._bundled_pip()
        if wheel is None:
            self.skipTest("platform: this Python has no ensurepip wheel")
        result = subprocess.run([sys.executable, str(wheel / "pip"), "--version"],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(wheel), result.stdout)

    def test_a_failing_installer_is_reported_by_category_and_its_tail_logged(self):
        logged = []
        with patch.object(searxng_install, "_run", return_value=(
                1, ["Collecting flask", "ERROR: No matching distribution found for flask"])), \
                self.assertRaises(searxng_install.InstallError) as caught:
            searxng_install.install_packages(log=logged.append)
        self.assertEqual(caught.exception.category, "network")
        self.assertIn("internet connection", str(caught.exception))
        self.assertIn("exit 1", str(caught.exception))
        self.assertNotIn("No matching", str(caught.exception))
        self.assertTrue(any("No matching" in line for line in logged))


class RetryChecks(unittest.TestCase):
    """A failed automatic install is not repeated on every start."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.record = Path(self.temp.name) / "searxng.install-failed.json"
        searxng_install.state.update(status="idle", error="")
        self.addCleanup(searxng_install.state.update, status="idle", error="")
        self.now = 1_800_000_000.0
        clock = patch.object(searxng_install.time, "time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def fail_once(self):
        with patch.object(searxng_install, "fetch_source",
                          side_effect=searxng_install.InstallError("network")), \
                self.assertRaises(RuntimeError):
            searxng_install.install()

    def automatic_start(self):
        with patch.object(searxng_install, "install") as install, \
                patch.object(searxng_embedded, "warm_up"), \
                patch.object(searxng_embedded, "reset_for_tests"):
            thread = searxng_install.install_in_background(automatic=True)
            if thread is not None:
                thread.join(5)
        return install.called

    def test_a_failure_is_written_down_and_success_clears_it(self):
        self.fail_once()
        record = json.loads(self.record.read_text())
        self.assertEqual(record["failures"], 1)
        self.assertEqual(record["commit"], searxng_install.SEARXNG_COMMIT)
        self.assertEqual(record["python"], sys.executable)
        self.assertIn("internet connection", record["error"])
        self.assertEqual(record["category"], "network")
        with patch.object(searxng_install, "fetch_source"), \
                patch.object(searxng_install, "install_packages"):
            searxng_install.install()
        self.assertFalse(self.record.exists())
        self.assertEqual(searxng_install.state["status"], "installed")

    def test_starts_wait_an_hour_then_four_then_a_day(self):
        waits = []
        for _ in range(4):
            self.fail_once()
            due = searxng_install.next_automatic_attempt()
            waits.append(round(due - self.now))
            self.assertFalse(self.automatic_start())
            self.now = due + 1
            self.assertTrue(self.automatic_start())
        self.assertEqual(waits, [3600, 4 * 3600, 24 * 3600, 24 * 3600])

    def test_a_skipped_start_reports_the_recorded_error(self):
        self.fail_once()
        searxng_install.state.update(status="idle", error="")
        self.assertFalse(self.automatic_start())
        self.assertEqual(searxng_install.state["status"], "failed")
        self.assertIn("internet connection", searxng_install.state["error"])
        self.assertEqual(searxng_install.state["category"], "network")
        self.assertIsNotNone(searxng_install.state["next_attempt"])

    def test_a_changed_environment_tries_again_at_once(self):
        self.fail_once()
        with patch.object(searxng_install.sys, "executable", "/elsewhere/python"):
            self.assertTrue(self.automatic_start())
        record = json.loads(self.record.read_text())
        record["commit"] = "0" * 40
        self.record.write_text(json.dumps(record))
        self.assertTrue(self.automatic_start())

    def test_an_explicit_install_ignores_the_delay(self):
        self.fail_once()
        self.assertIsNotNone(searxng_install.next_automatic_attempt())
        with patch.object(searxng_install, "fetch_source") as fetch, \
                patch.object(searxng_install, "install_packages"):
            searxng_install.install()
        fetch.assert_called_once()

    def test_an_unreadable_record_or_a_clock_set_back_does_not_block(self):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        self.record.write_text("{not json")
        self.assertIsNone(searxng_install.next_automatic_attempt())
        self.record.unlink()
        self.fail_once()
        self.now -= 7200  # the clock went back two hours
        self.assertIsNone(searxng_install.next_automatic_attempt())

    def test_offline_download_says_so(self):
        offline = searxng_install.urllib.error.URLError(OSError(8, "nodename nor servname"))
        with patch.object(searxng_install.urllib.request, "urlopen", side_effect=offline), \
                self.assertRaisesRegex(RuntimeError, "Could not download SearXNG.*internet"):
            searxng_install.fetch_source(log=lambda _: None)
        self.assertFalse(self.source.exists())

    def test_boot_explains_a_failed_install(self):
        (self.source / "searx").mkdir(parents=True)
        (self.source / "searx" / "webapp.py").write_text("")
        searxng_install.state.update(status="failed", error="Installing failed (exit 1): boom")
        searxng_embedded.reset_for_tests()
        self.addCleanup(searxng_embedded.reset_for_tests)
        with patch.object(searxng_install, "packages_present", return_value=False):
            self.assertIsNone(searxng_embedded._boot())
        self.assertIn("could not be installed: Installing failed (exit 1): boom",
                      searxng_embedded._BOOT_ERROR)
        self.assertIn("setup_searxng.py", searxng_embedded._BOOT_ERROR)

    def test_health_does_not_call_a_tree_without_its_packages_available(self):
        from app.api.routes import health

        with patch.object(health, "source_available", return_value=True), \
                patch.object(searxng_install, "packages_present", return_value=False):
            self.assertFalse(health._search_available("searxng", ""))
        with patch.object(health, "source_available", return_value=True), \
                patch.object(searxng_install, "packages_present", return_value=True):
            self.assertTrue(health._search_available("searxng", ""))


class StartupChecks(unittest.TestCase):
    def run_startup(self, *, provider="searxng", missing=True, auto=True):
        from app import main

        settings = SimpleNamespace(web_search_provider=provider, searxng_auto_install=auto)
        with patch.object(main, "get_settings", return_value=settings), \
                patch.object(searxng_install, "needs_install", return_value=missing), \
                patch.object(searxng_install, "install_in_background") as install, \
                patch.object(main.threading, "Thread") as thread:
            main._warm_embedded_searxng()
        return install.called, thread.called

    def test_first_start_installs_it(self):
        self.assertEqual(self.run_startup(), (True, False))

    def test_installed_it_is_only_warmed(self):
        self.assertEqual(self.run_startup(missing=False), (False, True))

    def test_auto_install_can_be_turned_off(self):
        self.assertEqual(self.run_startup(auto=False), (False, False))

    def test_another_provider_installs_nothing(self):
        self.assertEqual(self.run_startup(provider="duckduckgo"), (False, False))


class WindowsChecks(unittest.TestCase):
    def test_pwd_stand_in_on_windows_only(self):
        modules = {k: v for k, v in sys.modules.items() if k != "pwd"}
        with patch.dict(sys.modules, modules, clear=True), \
                patch.object(searxng_embedded.os, "name", "nt"):
            searxng_embedded._windows_compat()
            entry = sys.modules["pwd"].getpwuid(0)
            self.assertTrue(entry.pw_name)
            self.assertEqual(entry.pw_uid, 0)
        with patch.dict(sys.modules, modules, clear=True), \
                patch.object(searxng_embedded.os, "name", "posix"):
            searxng_embedded._windows_compat()
            self.assertNotIn("pwd", sys.modules)


FAKE_SECRET = "FAKE-S3CRET-neo-tests-7319"
FAKE_INDEX = f"https://neo-test-user:{FAKE_SECRET}@127.0.0.1:9/simple"


class HardeningChecks(unittest.TestCase):
    """S1-F: the installer as a real child process (a stub script standing in for pip)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "searxng"
        (self.source / "searx").mkdir(parents=True)
        (self.source / "searx" / "webapp.py").write_text("")
        (self.source / "requirements.txt").write_text("flask\n")
        patcher = patch.object(searxng_embedded, "_source_dir", return_value=self.source)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.record = Path(self.temp.name) / "searxng.install-failed.json"
        searxng_install.state.update(status="idle", error="", category="", next_attempt=None)
        self.addCleanup(searxng_install.state.update, status="idle", error="", category="",
                        next_attempt=None)
        self.pids = Path(self.temp.name) / "pids"
        self.pids.mkdir()

    def stub(self, body):
        script = Path(self.temp.name) / "stub_pip.py"
        script.write_text(textwrap.dedent(f"""
            import os, sys, time, pathlib
            pathlib.Path({str(self.pids)!r}, str(os.getpid())).write_text("")
            argv = sys.argv[1:]
            target = argv[argv.index("--target") + 1] if "--target" in argv else None
        """) + textwrap.dedent(body))
        return patch.object(searxng_install, "installer",
                            return_value=("pip", [sys.executable, str(script)]))

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                               text=True, check=False).stdout.strip()
        return bool(state) and not state.startswith("Z")

    def sinks(self, logs):
        record = self.record.read_text() if self.record.exists() else ""
        return "\n".join([*logs, record, json.dumps(searxng_install.state)])

    def test_a_hanging_installer_is_stopped_with_its_children_at_the_time_limit(self):
        with self.stub("""
                import subprocess
                subprocess.Popen([sys.executable, "-c", "import time, os, pathlib; pathlib.Path("
                                  + repr(sys.argv[0]) + ").with_name('pids').joinpath(str(os.getpid())).write_text(''); time.sleep(600)"])
                time.sleep(600)
                """), patch.object(searxng_install, "INSTALL_TIMEOUT", 2.0), \
                patch.object(searxng_install, "packages_present", return_value=False):
            started = time.monotonic()
            with self.assertRaises(searxng_install.InstallError) as caught:
                searxng_install.install()
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(caught.exception.category, "timeout")
        time.sleep(0.5)
        pids = [int(p.name) for p in self.pids.iterdir()]
        self.assertEqual(len(pids), 2, "the stub and its child should both have started")
        self.assertFalse([pid for pid in pids if self.alive(pid)], "installer processes left")
        self.assertEqual(json.loads(self.record.read_text())["category"], "timeout")
        self.assertFalse((self.source / ".deps.partial").exists())

    def test_credentials_the_installer_prints_reach_no_sink(self):
        logs = []
        handler = logging.Handler()
        handler.emit = lambda record: logs.append(record.getMessage())
        logging.getLogger(searxng_install.__name__).addHandler(handler)
        self.addCleanup(logging.getLogger(searxng_install.__name__).removeHandler, handler)
        with patch.dict(os.environ, {"PIP_INDEX_URL": FAKE_INDEX}), self.stub("""
                print("Looking in indexes:", os.environ["PIP_INDEX_URL"])
                print("WARNING: Retrying after connection broken by", os.environ["PIP_INDEX_URL"])
                print("token=" + os.environ["PIP_INDEX_URL"].split(":")[2].split("@")[0])
                print("ERROR: Could not find a version that satisfies the requirement flask")
                sys.exit(1)
                """), patch.object(searxng_install, "packages_present", return_value=False), \
                self.assertRaises(searxng_install.InstallError) as caught:
            searxng_install.install(log=logs.append)
        everything = self.sinks(logs) + str(caught.exception)
        self.assertNotIn(FAKE_SECRET, everything)
        self.assertNotIn("neo-test-user:", everything)
        self.assertEqual(caught.exception.category, "network")
        self.assertTrue(any("Looking in indexes" in line for line in logs), "tail not logged")

    def test_output_is_bounded_however_much_the_installer_prints(self):
        with self.stub("""
                line = "x" * 5000
                for _ in range(20000):
                    print(line)
                sys.exit(2)
                """):
            code, tail = searxng_install._run(
                [sys.executable, str(Path(self.temp.name) / "stub_pip.py"), "--target", "t"],
                timeout=60)
        self.assertEqual(code, 2)
        self.assertLessEqual(len(tail), searxng_install.TAIL_LINES)
        self.assertTrue(all(len(line) <= searxng_install.LINE_CHARS for line in tail))

    def test_the_installer_cannot_wait_for_an_answer(self):
        with self.stub("""
                got = sys.stdin.read()
                ok = got == "" and os.environ.get("PIP_NO_INPUT") == "1" \
                    and os.environ.get("GIT_TERMINAL_PROMPT") == "0" and "--no-input" in argv
                if ok:
                    pathlib.Path(target, "installed").parent.mkdir(parents=True, exist_ok=True)
                    pathlib.Path(target, "installed").write_text("")
                sys.exit(0 if ok else 3)
                """), patch.object(searxng_install, "INSTALL_TIMEOUT", 20.0):
            searxng_install.install_packages(log=lambda _: None)
        self.assertTrue((self.source / ".deps" / "installed").exists())

    def test_a_failed_install_keeps_the_previous_packages(self):
        (self.source / ".deps").mkdir()
        (self.source / ".deps" / "previous").write_text("")
        with self.stub("""
                pathlib.Path(target).mkdir(parents=True, exist_ok=True)
                pathlib.Path(target, "half").write_text("")
                sys.exit(1)
                """), self.assertRaises(searxng_install.InstallError):
            searxng_install.install_packages(log=lambda _: None)
        self.assertTrue((self.source / ".deps" / "previous").exists())
        self.assertFalse((self.source / ".deps" / "half").exists())
        self.assertFalse((self.source / ".deps.partial").exists())

    def test_a_swap_interrupted_halfway_is_settled_on_the_next_install(self):
        # As a kill between the two renames leaves it: no .deps, the old one beside a new one.
        (self.source / ".deps.old").mkdir()
        (self.source / ".deps.old" / "previous").write_text("")
        (self.source / ".deps.partial").mkdir()
        (self.source / ".deps.partial" / "maybe-half").write_text("")
        with patch.object(searxng_install, "packages_present", return_value=True):
            searxng_install.install()
        self.assertTrue((self.source / ".deps" / "previous").exists())
        self.assertFalse((self.source / ".deps.old").exists())
        self.assertFalse((self.source / ".deps.partial").exists())

    def test_a_second_install_at_once_waits_its_turn_and_records_nothing(self):
        with searxng_install._install_lock(), \
                patch.object(searxng_install, "packages_present", return_value=False), \
                self.assertRaises(searxng_install.InstallError) as caught:
            searxng_install.install()
        self.assertEqual(caught.exception.category, "busy")
        self.assertFalse(self.record.exists())
        self.assertEqual(searxng_install.state["status"], "installing")

    def test_an_installer_left_running_by_a_killed_neo_still_holds_the_lock(self):
        lock = self.source.with_name(self.source.name + ".install.lock")
        orphan = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
            import fcntl, os, sys, time
            fd = os.open({str(lock)!r}, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            child = os.fork()
            if child == 0:
                time.sleep(30)   # the installer, still holding the inherited lock
                os._exit(0)
            print(child, flush=True)
            os._exit(0)          # Neo, killed
            """)], stdout=subprocess.PIPE, text=True)
        child = int(orphan.stdout.readline())
        orphan.wait(10)
        self.addCleanup(lambda: self.alive(child) and os.kill(child, signal.SIGKILL))
        with self.assertRaises(searxng_install.InstallError) as caught, \
                searxng_install._install_lock():
            pass
        self.assertEqual(caught.exception.category, "busy")
        os.kill(child, signal.SIGKILL)
        time.sleep(0.3)
        with searxng_install._install_lock() as descriptor:
            self.assertIsNotNone(descriptor)

    def test_a_start_after_someone_else_installed_it_forgets_the_failure(self):
        self.record.write_text(json.dumps({**searxng_install._environment(), "failures": 1,
                                           "last_failure": time.time(), "error": "x",
                                           "category": "network"}))
        with patch.object(searxng_install, "packages_present", return_value=True):
            self.assertIsNone(searxng_install.install_in_background(automatic=True))
        self.assertFalse(self.record.exists())
        self.assertEqual(searxng_install.state["status"], "installed")

    def test_after_a_timeout_an_explicit_retry_recovers(self):
        with self.stub("time.sleep(600)"), patch.object(searxng_install, "INSTALL_TIMEOUT", 1.0), \
                patch.object(searxng_install, "packages_present", return_value=False), \
                self.assertRaises(searxng_install.InstallError):
            searxng_install.install()
        self.assertTrue(self.record.exists())
        with self.stub("""
                pathlib.Path(target).mkdir(parents=True, exist_ok=True)
                pathlib.Path(target, "installed").write_text("")
                """), patch.object(searxng_install, "packages_present", return_value=False):
            searxng_install.install()
        self.assertFalse(self.record.exists())
        self.assertTrue((self.source / ".deps" / "installed").exists())

    def test_redaction_covers_urls_environment_and_neos_patterns(self):
        with patch.dict(os.environ, {"UV_INDEX_URL": FAKE_INDEX, "MY_TOKEN": "abcdef123456"}):
            text = searxng_install.redact(
                f"{FAKE_INDEX} and https://u:p4ss@example.org/x and abcdef123456 password=hunter22")
        for secret in (FAKE_SECRET, "p4ss@", "abcdef123456", "hunter22"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
