"""Read-only access to the pages a completed run wrote."""

from __future__ import annotations

import re
import secrets
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote

from app.core import textio
from app.services.agent_core import store, workspace
from app.services.agent_core.types import AgentSession
from app.services.isolation import safe_fs
from app.services.repos.scanner import IGNORED_NAMES
from app.services.repos.store import COPY

MAX_BYTES = 25 * 1024 * 1024
_OUTPUT_DIRS = ("dist", "build", "out")
MIME = {
    "html": "text/html", "htm": "text/html", "css": "text/css",
    "js": "text/javascript", "mjs": "text/javascript", "json": "application/json",
    "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp", "avif": "image/avif", "ico": "image/x-icon",
    "woff": "font/woff", "woff2": "font/woff2", "ttf": "font/ttf", "otf": "font/otf",
    "mp3": "audio/mpeg", "ogg": "audio/ogg", "wav": "audio/wav", "mp4": "video/mp4",
    "webm": "video/webm", "wasm": "application/wasm", "txt": "text/plain",
    "md": "text/markdown", "csv": "text/csv", "map": "application/json",
}
_PRIVATE = re.compile(
    r"(?:^|[._-])(?:secrets?|credentials?|private[-_]?key|api[-_]?keys?|"
    r"access[-_]?token|id_rsa|id_ed25519|env)(?:[._-]|$)|"
    r"^(?:auth|passwords?|tokens?|cookies?|keys?|service[-_]?account)\.(?:json|txt|csv)$",
    re.I,
)


@dataclass(frozen=True)
class Access:
    profile_id: str
    root: Path
    identity: tuple[int, int]
    internet: bool
    expires: float


_lock = threading.Lock()
_tokens: dict[str, Access] = {}


def issue(profile_id: str, root: Path, internet: bool) -> str:
    identity = safe_fs.root_identity(root)
    with _lock:
        token = secrets.token_urlsafe(32)
        _tokens[token] = Access(profile_id, root, identity, internet, time.monotonic() + 12 * 3600)
        if len(_tokens) > 32:
            del _tokens[next(iter(_tokens))]
        return token


def revoke(profile_id: str) -> None:
    with _lock:
        for key, access in list(_tokens.items()):
            if access.profile_id == profile_id:
                del _tokens[key]


def lookup(token: str) -> Access | None:
    with _lock:
        access = _tokens.get(token)
        if access and access.expires <= time.monotonic():
            del _tokens[token]
            return None
        return access


def relative(raw: str) -> str:
    # ASGI already decoded URL escapes. A second decoding could change the path we checked.
    raw = raw.replace("\\", "/")
    if raw != raw.strip() or re.search(r"%[\da-fA-F]{2}|[\x00-\x1f]", raw):
        raise ValueError
    for part in raw.split("/"):
        if not part or part.startswith(".") or part in IGNORED_NAMES or _PRIVATE.search(part):
            raise ValueError
    return workspace.normalize_relative(raw)


def read(root: Path, path: str) -> tuple[bytes, str]:
    path = relative(path)
    media = MIME.get(PurePosixPath(path).suffix[1:].lower())
    if not media:
        raise ValueError
    for _ in range(2):
        file = workspace.resolve(root, path, must_exist=True)
        before = file.stat()
        if before.st_size > MAX_BYTES or file.resolve(strict=True) != file:
            raise ValueError
        data = safe_fs.read_file(root, path, max_bytes=MAX_BYTES)
        after = file.stat()
        if (
            before.st_ino == after.st_ino
            and before.st_mtime_ns == after.st_mtime_ns
            and before.st_size == len(data) == after.st_size
        ):
            return data, media
    raise ValueError


#: A page in a frame of its own has no storage, and only touching it stops the page's script.
#: This gives it one that lasts as long as the page is open.
_STORAGE = (
    "<script>for(const name of['localStorage','sessionStorage'])try{window[name]}catch{"
    "const all=new Map,own={getItem:k=>all.has(k+='')?all.get(k):null,"
    "setItem:(k,v)=>{all.set(k+'',v+'')},removeItem:k=>{all.delete(k+'')},"
    "clear:()=>all.clear(),key:n=>[...all.keys()][n]??null};"
    "Object.defineProperty(window,name,{value:new Proxy(own,{"
    "get:(t,k)=>k==='length'?all.size:k in t?t[k]:typeof k==='string'?all.get(k):undefined,"
    "set:(t,k,v)=>(all.set(k,v+''),true),has:(t,k)=>k in t||all.has(k),"
    "deleteProperty:(t,k)=>(all.delete(k),true),ownKeys:()=>[...all.keys()],"
    "getOwnPropertyDescriptor:(t,k)=>all.has(k)?"
    "{value:all.get(k),writable:true,enumerable:true,configurable:true}:undefined})})}</script>"
)
_BUILD = re.compile(r"^(?:\.?/)?src/[^?#]+\.(?:jsx|tsx?|vue)(?:[?#]|$)", re.I)
_REMOTE = re.compile(r"(?:https?:)?//", re.I)
_CSS_REMOTE = re.compile(r"""(?:url\(|@import)\s*['"]?(?:https?:)?//""", re.I)
# Skip other quoted values, including inline event handlers containing HTML.
_ATTRIBUTE = re.compile(
    r"""(\s(?:src|href)\s*=\s*)("/(?!/)[^"]*"|'/(?!/)[^']*'|/(?!/))|"[^"]*"|'[^']*'""",
    re.I,
)


class Document(HTMLParser):
    def __init__(self, data: bytes, prefix: str = "") -> None:
        super().__init__()
        self.source = data.decode(textio.detect_encoding(data))
        self.prefix = prefix
        self.internet = False
        self.build = False
        self._line = 1
        self._start = self._cursor = 0
        self._parts: list[str] = []
        self._opened = False
        try:
            self.feed(self.source)
            self.close()
        except AssertionError as exc:
            raise ValueError from exc

    def handle_data(self, data: str) -> None:
        if _CSS_REMOTE.search(data):
            self.internet = True

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        rewrite = False
        # Before the page's first script: inside its head, or ahead of whatever comes first.
        first = not self._opened and tag != "html"
        self._opened = self._opened or first
        for key, value in attrs:
            if not value:
                continue
            value = value.strip()
            if key in {"href", "src"}:
                if value.startswith("/") and not value.startswith("//"):
                    rewrite = True
                if (key == "src" or tag == "link") and _REMOTE.match(value):
                    self.internet = True
                if tag == "script" and key == "src" and _BUILD.search(unquote(value)):
                    self.build = True
            elif key in {"srcset", "poster"} and _REMOTE.search(value):
                self.internet = True
            elif key == "style" and _CSS_REMOTE.search(value):
                self.internet = True
        if not (rewrite or first) or not self.prefix:
            return
        # Splice only the start tag, preserving scripts, whitespace and character references.
        line, column = self.getpos()
        while self._line < line:
            self._start = self.source.index("\n", self._start) + 1
            self._line += 1
        start = self._start + column
        raw = self.get_starttag_text()
        self._parts.append(self.source[self._cursor:start])
        shown = _ATTRIBUTE.sub(self._rewrite, raw) if rewrite else raw
        if first:
            shown = shown + _STORAGE if tag == "head" else _STORAGE + shown
        self._parts.append(shown)
        self._cursor = start + len(raw)

    def _rewrite(self, match: re.Match[str]) -> str:
        return match[1] + match[2].replace("/", self.prefix, 1) if match[1] else match[0]

    def rendered(self) -> str:
        return "".join([*self._parts, self.source[self._cursor:]])


def render(data: bytes, token: str, path: str, *, framed: bool) -> bytes:
    prefix = f"/api/pages/{token}/"
    # A built site's absolute assets live alongside its index inside the output folder.
    parent = PurePosixPath(path).parent
    if parent.name in _OUTPUT_DIRS:
        prefix += quote(parent.as_posix()) + "/"
    html = Document(data, prefix).rendered()
    if framed:
        # Key events inside the sandbox do not reach the chat's Escape handler.
        html += (
            "<script>addEventListener('keydown',e=>{if(e.isTrusted && e.key==='Escape')"
            "parent.postMessage('neo-page-escape','*')},true)</script>"
        )
    return html.encode("utf-8")


@lru_cache(maxsize=256)
def _needs_build(root: Path, path: str, _changed: int, _size: int) -> bool:
    return Document(read(root, path)[0]).build


def _opens(root: Path, path: str) -> bool:
    """Whether a browser can show it as it is. A chat asks for every turn, so it is remembered."""

    state = workspace.resolve(root, path, must_exist=True).stat()
    return not _needs_build(root, path, state.st_mtime_ns, state.st_size)


def _ready(root: Path, name: str) -> str | None:
    try:
        path = relative(name)
        if _opens(root, path):
            return path
    except (ValueError, OSError, RuntimeError):
        return None
    for folder in _OUTPUT_DIRS:
        built = (PurePosixPath(path).parent / folder / "index.html").as_posix()
        try:
            if _opens(root, built):
                return built
        except (ValueError, OSError, RuntimeError):
            continue
    return None


def choices(session: AgentSession, summary: dict, calls: list[dict]) -> list[str]:
    if summary["mode"] == "private_scoped" or not session.repo_id:
        return []
    if session.executor != "neo":
        # External engines record a per-run snapshot even in a managed copy.
        paths = [row["relative_path"] for row in store.list_file_snapshots(session.id)]
    elif summary["mode"] in {"write_back", COPY} and calls:
        # The managed diff spans the whole import, including earlier turns in this chat.
        paths = []
        for call in calls:
            if call["tool_name"] in {"write_file", "edit_file"} and call["status"] == "ok":
                try:
                    paths.append(workspace.normalize_relative(str(call["arguments"].get("path"))))
                except workspace.WorkspaceError:
                    continue
    else:
        paths = [row["path"] for row in summary["deliverable"] + summary["blocked"]]
    names = [p for p in paths if p.lower().endswith((".html", ".htm"))]
    if not names:
        return []
    try:
        root = workspace.repo_root(session.repo_id)
    except (ValueError, OSError, RuntimeError):
        return []
    files: dict[str, None] = {}
    for name in dict.fromkeys(names):
        page = _ready(root, name)
        if page:
            files[page] = None

    def priority(path: str) -> float:
        return path.count("/") if PurePosixPath(path).name.lower() == "index.html" else float("inf")

    return sorted(files, key=priority)
