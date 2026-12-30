"""Running a vendor's own program with its own sign-in, held by its own sandbox.

Neo used to put each engine inside Neo's sandbox. That sandbox denies the engine its
sign-in, so Neo had to read the token and hand it over -- which the vendors do not
allow, and which only ever worked on macOS. Here the program runs as the person
installed it and signs in as it always does. Neo reads no token, keeps none and passes
none on.

What holds the commands a model runs is the sandbox each program brings. Neither is
strict enough by default: a command under Codex's ``workspace-write`` can read the whole
disk, Codex's sign-in file included. So every run states what it needs:

* a command may read and write the project, and read what the system needs to run it;
* it may not read the person's other files, any sign-in, or Neo's storage;
* it has no network, so nothing it reads can be sent anywhere;
* the program refuses to start when its sandbox cannot.

Sandboxes do not nest, so this is instead of Neo's, never inside it.

Antigravity is the exception. Its sandbox can be left by the command it holds, so it is not
relied on: the whole program runs behind a barrier of Neo's (``held``), signs in through the
Mac's keychain as it always does, and may start no other program at all. It reads and edits
the project and runs nothing. Only macOS has such a barrier, so only there does it run.
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import re
import signal
import subprocess
import sys
from pathlib import Path

from app.core.config import get_settings
from app.services import isolation
from app.services.computer import bridge
from app.services.external_agents import detect
from app.services.isolation.policy import RunPolicy, build_profile
from app.services.isolation.roots import overlaps_protected, roots

_LOG = logging.getLogger(__name__)

#: Bumped when a change here alters what a run may do, so that an engine checked under
#: the old rules is checked again.
RULES_VERSION = 1

#: Engines with a sandbox of their own that Neo has checked.
SUPPORTED = frozenset({"claude_code", "codex", "antigravity"})

#: Claude Code's file tools are not inside its sandbox, and it has none on Windows. There
#: it may read and edit the project and run nothing.
_NO_SHELL = ("Bash", "PowerShell", "Monitor")


#: What an engine's sandbox makes in a project and leaves there empty.
_LEFT_BEHIND = (".claude", ".codex", ".agents")


def supports(executor: str) -> bool:
    if executor == "antigravity" and sys.platform != "darwin":
        return False
    return executor in SUPPORTED


def runs_commands(executor: str) -> bool:
    """Whether a task that has to build or test something can be done with it here."""

    return executor != "antigravity" and not (
        executor == "claude_code" and sys.platform == "win32"
    )


def _private_places() -> list[str]:
    """What no command may read, whichever engine runs it."""

    home = Path.home()
    names = (".claude", ".claude.json", ".codex", ".gemini", ".cursor", ".antigravity")
    places = [home / name for name in names]
    places += [home / "Library" / "Keychains", home / ".local" / "share" / "keyrings"]
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        if os.environ.get(name):
            places.append(Path(os.environ[name]).expanduser())
    for spec in detect.SPECS.values():  # and where the person told Neo that it is
        if where := str(getattr(get_settings(), spec.home_setting or "", "") or "").strip():
            places.append(Path(where).expanduser())
    places.append(roots().data_root)
    return sorted({str(place) for place in places})


def claude_settings(workspace: Path, *, read_only: bool) -> dict:
    private = _private_places()
    # The project may itself be inside Neo's storage, where Neo keeps the ones it cloned.
    files: dict = {"denyRead": private, "allowRead": [str(workspace)]}
    if read_only:
        files["denyWrite"] = [str(workspace)]
    return {
        "sandbox": {
            "enabled": sys.platform != "win32",
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
            "filesystem": files,
            "network": {"allowedDomains": [], "strictAllowlist": True},
        },
        "permissions": {
            "blockReadsOutsideWorkingDirectories": True,
            "deny": [
                f"Read(/{place}/**)"
                for place in private
                if not workspace.is_relative_to(place)
            ],
        },
    }


def claude_arguments(workspace: Path, folder: Path, *, read_only: bool) -> list[str]:
    """Claude Code's extra arguments. Only these settings count: not the person's hooks,
    plugins and servers, which would run outside the sandbox."""

    target = folder / "claude-settings.json"
    target.write_text(json.dumps(claude_settings(workspace, read_only=read_only)), "utf-8")
    return ["--settings", str(target), "--setting-sources", "", "--strict-mcp-config"]


def claude_blocked_tools() -> list[str]:
    return list(_NO_SHELL) if sys.platform == "win32" else []


def _program_folders() -> list[str]:
    """Where the programs a project needs are installed: git, Python, Node and the like.

    Codex's ``:minimal`` covers the system's own folders only. A folder in the person's home
    counts when it is one a tool manager uses, never the home folder or anything else in it.
    """

    home = Path.home()
    fixed = [
        "/opt/homebrew", "/usr/local", "/opt/local", "/snap", "/nix/store",
        "/Library/Developer", "/Library/Frameworks", "/Applications/Xcode.app",
    ]
    managed = [
        ".nvm", ".pyenv", ".rbenv", ".asdf", ".volta", ".bun", ".deno", ".cargo/bin", ".rustup",
        ".local/bin", ".local/share/uv", ".local/share/mise", ".local/share/fnm", "go/bin",
    ]
    if sys.platform == "win32":
        fixed = [os.environ.get(name, "") for name in ("ProgramFiles", "ProgramFiles(x86)")]
        managed += ["AppData/Local/Programs", "AppData/Roaming/npm", "scoop"]
    folders = [Path(name) for name in fixed if name] + [home / name for name in managed]
    return [str(folder) for folder in folders if folder.is_dir()]


def codex_arguments(*, read_only: bool) -> list[str]:
    """Codex's extra arguments: a profile that names what may be read, in place of
    ``workspace-write``, which only limits what may be written."""

    rules = ['":minimal"="read"']
    rules += [f'{json.dumps(folder)}="read"' for folder in _program_folders()]
    rules.append('":workspace_roots"={"."="' + ("read" if read_only else "write") + '"}')
    return [
        "--ignore-user-config",
        "-c",
        'default_permissions="neo"',
        "-c",
        "permissions.neo.filesystem={" + ", ".join(rules) + "}",
        "-c",
        "permissions.neo.network={enabled=false}",
    ]


#: The Mac's own tool for the keychain, which Antigravity asks for its sign-in.
_KEYCHAIN_TOOL = "/usr/bin/security"
#: Which kind of keychain a preferences file names: the usual one, in a file.
_KEYCHAIN_KIND = "{87191ca3-0fc9-11d4-849a-000502b52122}"


def _login_keychain() -> Path:
    return Path.home() / "Library" / "Keychains" / "login.keychain-db"


def antigravity_rules(home: Path, *, read_only: bool) -> dict:
    """What Antigravity itself is told, on top of the barrier around it.

    Reading and writing are allowed by the rules and refused by the barrier outside the
    project: a rule that would have to ask ends the whole run without a word, while the
    barrier's refusal is an error the model can go on from.
    """

    own = home / ".gemini"
    private = [home / "Library", home / "rules.json", home / "barrier.sb", own / "config"]
    # Not the whole home: what its tools want to be told lies in a folder there, which it reads.
    private += [own / "antigravity-cli" / name for name in ("cache", "conversations", "log")]
    refused = ["command(*)", "read_url(*)", "execute_url(*)", "mcp(*)", f"write_file({home})"]
    refused += [f"read_file({one})" for one in private]
    if read_only:
        refused.append("write_file(*)")
    return {
        "enableTerminalSandbox": True,
        "permissions": {"allow": ["read_file(*)", "write_file(*)"], "deny": refused},
    }


def antigravity_arguments(home: Path, *, read_only: bool) -> list[str]:
    """Antigravity's extra arguments, and the home of its own that this conversation gets.

    The home holds its transcripts and nothing of the person's. For the sign-in it only
    says which keychain to ask, and that there is one to ask.
    """

    preferences = home / "Library" / "Preferences"
    preferences.mkdir(parents=True, exist_ok=True)
    keychain = {
        "DbName": str(_login_keychain()), "GUID": _KEYCHAIN_KIND, "SubserviceType": 6,
    }
    (preferences / "com.apple.security.plist").write_bytes(
        plistlib.dumps({"DLDBSearchList": [keychain], "DefaultKeychain": keychain})
    )
    (home / ".gemini").mkdir(mode=0o700, exist_ok=True)
    (home / ".gemini" / "antigravity-unified-session").touch(mode=0o600)
    (home / "tmp").mkdir(mode=0o700, exist_ok=True)
    rules = home / "rules.json"
    rules.write_text(json.dumps(antigravity_rules(home, read_only=read_only)), "utf-8")
    return ["--no-server", "--settings", str(rules), "--mode",
            "plan" if read_only else "accept-edits"]


#: What Antigravity calls a file with a sign-in in it.
_SIGN_IN_FILE = "[Oo][Aa][Uu][Tt][Hh][^/]*$"


def forget_sign_in(home: Path) -> None:
    """Whatever a run may have left of a sign-in, in spite of the barrier. By its name: Neo
    does not look into such a file."""

    for path in home.glob(".gemini/**/*"):
        if re.search(_SIGN_IN_FILE, path.name) and (path.is_file() or path.is_symlink()):
            _LOG.warning("antigravity_left_a_sign_in_file: removed")
            path.unlink(missing_ok=True)


def _quoted(path: Path | str) -> str:
    return json.dumps(str(path), ensure_ascii=False)


def antigravity_barrier(
    program: Path, workspace: Path, home: Path, *, read_only: bool
) -> str:
    """Neo's usual profile, made narrower: one program, one project, no other file of anyone,
    nothing on this computer to talk to."""

    program, workspace, home = program.resolve(), workspace.resolve(), home.resolve()
    usual = build_profile(RunPolicy(
        workspace=workspace, thread_state=home, read_only_workspace=read_only,
    ))
    above = {parent for path in (program, workspace, home, _login_keychain())
             for parent in path.parents}
    people = ["/Users", "/Volumes", "/private/tmp", "/private/var/folders", str(Path.home())]
    return usual + "\n".join([
        ";; No program but itself, and the tool that holds its sign-in.",
        "(deny process-exec*)",
        f"(allow process-exec* (literal {_quoted(program)}) (literal {_quoted(_KEYCHAIN_TOOL)}))",
        ";; Nobody's files but the project's.",
        "(deny file-read* " + " ".join(f"(subpath {_quoted(one)})" for one in people) + ")",
        f"(allow file-read* (literal {_quoted(program)}) (subpath {_quoted(workspace)}) "
        f"(subpath {_quoted(home)}))",
        "(allow file-read-metadata "
        + " ".join(f"(literal {_quoted(one)})" for one in sorted(above)) + ")",
        ";; The keychain is for its tool alone. The program, and so the model, cannot open it.",
        f"(allow file-read* (require-all (literal {_quoted(_login_keychain())}) "
        f"(process-path {_quoted(_KEYCHAIN_TOOL)})))",
        ";; Neo, a local model, a browser's back door: nothing on this computer answers.",
        '(deny network-outbound (remote ip "localhost:*"))',
        ";; It renews its sign-in and may not change the keychain. It would then leave the new",
        ";; one in a file here. Neo keeps nobody's sign-in, so there is no such file.",
        f'(deny file-write* (require-all (subpath {_quoted(home)}) (regex #"{_SIGN_IN_FILE}")))',
    ]) + "\n"


def antigravity_door(home: Path, port: int, secret: str, tools: tuple[str, ...]) -> Path:
    """For one run: Antigravity may use these tools of Neo's, which listen on this port. The
    barrier and the rules are written anew, and closed, before the next run. Gives the file
    that holds the secret."""

    with (home / "barrier.sb").open("a", encoding="utf-8") as barrier:
        barrier.write(
            ";; One door, for this run: the tools of Neo that use the person's apps.\n"
            f'(allow network-outbound (remote ip "localhost:{int(port)}"))\n'
        )
    rules = json.loads((home / "rules.json").read_text("utf-8"))
    allowed = rules["permissions"]
    allowed["deny"].remove("mcp(*)")
    allowed["allow"] += [f"mcp(neo/{name})" for name in tools]
    (home / "rules.json").write_text(json.dumps(rules), "utf-8")
    servers = home / ".gemini" / "config" / "mcp_config.json"
    servers.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    servers.unlink(missing_ok=True)
    servers.touch(mode=0o600)
    servers.write_text(json.dumps({"mcpServers": {"neo": {
        "url": f"http://127.0.0.1:{int(port)}/mcp",
        "headers": {"Authorization": f"Bearer {secret}"},
        # Known from the start. It would otherwise read about each one in a file first.
        "tools": {name: {"eager": True} for name in tools},
        # A step may wait for the person's yes. By itself it gives up after three minutes.
        "timeoutSeconds": bridge.ANSWER_SECONDS,
    }}}), "utf-8")
    return servers


def held(
    executor: str, argv: list[str], *, workspace: Path, home: Path, read_only: bool
) -> list[str]:
    """The command that really starts. If the barrier cannot be put up, nothing starts."""

    if executor != "antigravity":
        return argv
    barrier = home / "barrier.sb"
    barrier.write_text(
        antigravity_barrier(Path(argv[0]), workspace, home, read_only=read_only), "utf-8"
    )
    return [isolation.SANDBOX_EXEC, "-f", str(barrier), *argv]


def environment(executor: str, home: Path | None = None) -> dict[str, str]:
    """What a run's environment needs besides the usual. Codex's commands cannot read the
    person's Git settings, and Git stops when it finds settings it may not read."""

    if executor == "codex":
        return {"GIT_CONFIG_GLOBAL": os.devnull}
    if executor == "antigravity" and home is not None:
        return {"HOME": str(home), "TMPDIR": str(home / "tmp")}
    return {}


def _descendants(pid: int) -> list[int]:
    """Everything a process started. Engines give a command its own process group, so
    ending the engine's group alone leaves the command running."""

    try:
        listing = subprocess.run(
            ["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found: list[int] = []
    waiting = [pid]
    while waiting:
        for child in children.get(waiting.pop(), []):
            if child not in found:
                found.append(child)
                waiting.append(child)
    return found


def stop_tree(pid: int) -> None:
    """End a run and everything it started."""

    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False
        )
        return
    for member in [*reversed(_descendants(pid)), pid]:
        try:
            os.kill(member, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            continue


def _remove_if_empty(folder: Path) -> None:
    """Remove a folder that holds nothing but empty folders. A file in it stays, and so
    does everything around it."""

    if folder.is_symlink() or not folder.is_dir():
        return
    inside = sorted(folder.rglob("*"), key=lambda path: len(path.parts), reverse=True)
    if any(path.is_symlink() or not path.is_dir() for path in inside):
        return
    for path in [*inside, folder]:
        try:
            path.rmdir()
        except OSError:
            return


def run(
    argv: list[str],
    *,
    workspace: Path,
    env: dict[str, str],
    profile_id: str,
    timeout: float,
    stdin_text: str | None,
    on_line,
    is_cancelled=None,
    is_waiting=None,
    home: Path | None = None,
) -> isolation.RunResult:
    """Start the program and follow it to the end. ``home``: the one Neo gave it."""

    refusal = overlaps_protected(workspace, roots(), profile_id=profile_id)
    if refusal is not None:
        raise isolation.IsolationRefused(
            f"This folder cannot be opened by an agent: {refusal}. Pick a project "
            "folder outside Neo's own storage."
        )
    new = [workspace / name for name in _LEFT_BEHIND if not (workspace / name).exists()]
    try:
        return isolation.follow(
            argv,
            cwd=str(workspace),
            env=env,
            timeout=timeout,
            stdin_text=stdin_text,
            on_line=on_line,
            is_cancelled=is_cancelled,
            is_waiting=is_waiting,
            stop_tree=stop_tree,
        )
    finally:
        for folder in new:
            _remove_if_empty(folder)
        if home is not None:
            forget_sign_in(home)


__all__ = [
    "RULES_VERSION",
    "antigravity_arguments",
    "antigravity_barrier",
    "antigravity_door",
    "antigravity_rules",
    "claude_arguments",
    "claude_blocked_tools",
    "claude_settings",
    "codex_arguments",
    "environment",
    "forget_sign_in",
    "held",
    "run",
    "runs_commands",
    "stop_tree",
    "supports",
]
