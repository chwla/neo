"""The links in a message: what the person asks about a web page is answered from the page.

A page is kept like an attached document, so a long one, a question after it and the line
under the answer work the same way. Opened is only what the person's own request is about:
not the links in pasted text or code, not one they ask whether it is safe, and nothing on
this computer or its network.
"""

from __future__ import annotations

import contextvars
import ipaddress
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urlparse

from app.core.config import get_settings
from app.services.disclosure.labels import Label, Labeled
from app.services.files import store
from app.services.files.service import WorkspaceFilesService

#: Who made the file, in the file's row.
WEB_PAGE = "web_page"
_MOST_LINKS = 3
#: With more words of their own around it, a message is pasted text and not a question.
_MOST_OWN_WORDS = 120
#: Less text than this is the frame of a page that only a browser fills.
_LITTLE_TEXT = 200

_LINK = re.compile(r"(?<![\w@/])(?:https?://|www\.)[^\s<>\"'`|\\^{}]+", re.I)
_CODE = re.compile(r"```.*?(?:```|\Z)|`[^`\n]+`", re.S)
#: "Is this link safe?": opening it would tell its owner that somebody looks.
_IS_IT_SAFE = re.compile(
    r"\b(?:safe|unsafe|scams?|phishing|malware|virus|spam|legit\w*|trust\w*|suspicious|hacked|"
    r"dangerous|fraud\w*|fake)\b",
    re.I,
)
#: "Remind me to open ...": something is to be done with the link.
_ORDER = re.compile(
    r"^(?:(?:hi|hey|hello|neo|ok|so|please|can you|could you|would you|i want you to)[\s,]+)*"
    r"(?:add|schedule|remind|book|save|remember|bookmark|send|e-?mail|post|open|play|install|"
    r"clone|deploy|put|store|share|forward|note)\b",
    re.I,
)
#: "Don't open the link", "without opening anything"
_LEAVE_IT = re.compile(
    r"\b(?:do\s+not|don['\u2019]?t|never|without|no\s+need\s+to|instead\s+of)\s+(?:\w+\s+){0,2}?"
    r"(?:open|visit|click|follow|load|fetch|access)(?:ing)?\b", re.I,
)
_PROGRAMMING = re.compile(
    r"\b(?:scripts?|functions?|code|curl|endpoints?|apis?|snippets?|regex|readme|html|css|"
    r"selenium|scrap\w+|webhooks?|redirect|git)\b",
    re.I,
)
_ABOUT_THE_TEXT = re.compile(r"\b(?:summar\w+|explain|says?|read|article|page about)\b", re.I)


def links(prompt: str) -> list[str]:
    """The links of a message outside code, in their order."""

    found = (_trimmed(one.group()) for one in _LINK.finditer(_CODE.sub(" ", prompt)))
    return list(dict.fromkeys(one if "://" in one else f"https://{one}" for one in found))


def own_words(prompt: str) -> str:
    return " ".join(_LINK.sub(" ", _CODE.sub(" ", prompt)).split()).strip(" :-")


def to_open(prompt: str) -> list[str]:
    """The pages this message is about, if it is about any."""

    found, said = links(prompt), own_words(prompt)
    if not found or len(said.split()) > _MOST_OWN_WORDS or _IS_IT_SAFE.search(said):
        return []
    if _ORDER.match(said) or _LEAVE_IT.search(said) or "```" in prompt:
        return []
    if _PROGRAMMING.search(said) and not _ABOUT_THE_TEXT.search(said):
        return []
    return found[:_MOST_LINKS]


def asks_if_safe(prompt: str) -> bool:
    return bool(links(prompt) and _IS_IT_SAFE.search(own_words(prompt)))


def _trimmed(link: str) -> str:
    """Without the full stop after it, and without a bracket that was opened before it."""

    while link and (link[-1] in ".,;:!?*_…”’»" or link[-1] in ")]" and not _opened(link)):
        link = link[:-1]
    return link


def _opened(link: str) -> bool:
    opening, closing = ("(", ")") if link[-1] == ")" else ("[", "]")
    return link.count(opening) >= link.count(closing)


def host(link: str) -> str:
    return (urlparse(link).hostname or link).removeprefix("www.")


def is_page(item: dict | None) -> bool:
    return bool(item) and item.get("source_type") == WEB_PAGE


def without_pages(file_ids: list[str]) -> list[str]:
    """The files of a message that were attached. Its pages are opened again."""

    return [one for one in file_ids if not is_page(store.get_file(one))]


def open_pages(found: list[str], source: Label) -> Iterator[str]:
    """Open the pages, with a status every second, which is also how Stop gets through.

    Returns the id of each page that was read, and for the others why not.
    """

    files: list[str] = []
    problems: dict[str, str] = {}
    pool = ThreadPoolExecutor(len(found), thread_name_prefix="neo-links")
    try:
        running = {
            link: pool.submit(contextvars.copy_context().run, _read, link, source)
            for link in found
        }
        yield f"Opening {', '.join(dict.fromkeys(map(host, found)))}"
        while wait(running.values(), timeout=1.0).not_done:
            yield f"Opening {', '.join(dict.fromkeys(map(host, found)))}"
        for link, task in running.items():
            file_id, problem = task.result()
            if file_id:
                files.append(file_id)
            else:
                problems[link] = problem
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return files, problems


def _read(link: str, source: Label) -> tuple[str, str]:
    from app.services.search.content import WebPageFetcher

    if _at_home(link):
        return "", "It is on this computer or its own network, and Neo opens only public pages."
    settings = get_settings()
    page = WebPageFetcher(
        timeout_seconds=settings.research_fetch_timeout_seconds,
        user_agent=settings.research_fetch_user_agent,
        read_documents=True,
        truncate_oversized=True,
    ).fetch(Labeled(link, source))
    text = page.text.strip()
    if not page.fetched or not text:
        return "", _why_not(page.error or "", page.http_status)
    title = " ".join((page.title or "").split())[:120]
    title = title if title and "://" not in title else host(link)
    by = " · ".join(
        one for one in (
            page.site_name, page.author, page.published_date and f"published {page.published_date}"
        ) if one
    )  # fmt: skip
    head = "\n".join(one for one in (title, by) if one)
    item = WorkspaceFilesService().import_bytes(
        original_filename=f"{title.replace('/', ' ')}.txt",
        content=f"{head}\n\n{text}".strip().encode(),
        mime_type="text/plain",
        source_type=WEB_PAGE,
    )
    about = {**(item.get("metadata") or {}), "url": page.url or link, "title": title}
    if page.truncated:
        about["truncated"] = True
    if len(text) < _LITTLE_TEXT:
        about["little"] = True
    store.update_file(item["id"], {"metadata_json": about})
    return item["id"], ""


def _at_home(link: str) -> bool:
    name = (urlparse(link).hostname or "").lower()
    if "." not in name and ":" not in name:
        return True
    if name.endswith((".local", ".localhost", ".internal", ".lan", ".intranet")):
        return True
    try:
        return not ipaddress.ip_address(name).is_global
    except ValueError:
        return False


def _why_not(error: str, status: int | None) -> str:
    if status in (401, 403, 407, 429, 451) or status == 999:
        return "The site did not let Neo read it. It may ask for a sign-in or refuse programs."
    if status in (404, 410):
        return "There is no page at this address."
    if status and status >= 500:
        return "The site has a problem of its own at the moment."
    low = error.lower()
    if "content type" in low:
        return "It is not a page with text."
    if "maximum size" in low:
        return "It is too large."
    if "no readable text" in low:
        return "No text could be read on it. Such pages only show in a browser."
    if "timed out" in low:
        return "The site did not answer in time."
    if "approval" in low:
        return "The address was not typed in this message, so Neo did not open it."
    return "It could not be reached. The address may be wrong, or there is no internet connection."
