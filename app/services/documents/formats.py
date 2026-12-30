"""The text of a document, with a mark where each page, slide or sheet begins.

Office files are zip files of XML and are read with nothing but the standard library. A file is
somebody else's data: its size is checked before it is unpacked, and nothing in it is run,
fetched or followed.
"""

from __future__ import annotations

import io
import logging
import re
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from xml.etree import ElementTree

#: What each kind is called on the screen, and what its parts are called.
KINDS = {"pdf": "Page", "docx": "Page", "odt": "Page", "pptx": "Slide", "xlsx": "Sheet"}
#: Kinds people have that cannot be read, and what to do about it.
INSTEAD = {
    "doc": "This is Word's old format. Save it as .docx and attach that.",
    "ppt": "This is PowerPoint's old format. Save it as .pptx and attach that.",
    "xls": "This is Excel's old format. Save it as .xlsx and attach that.",
    "pages": "Export it from Pages as a PDF or Word file and attach that.",
    "numbers": "Export it from Numbers as a PDF or Excel file and attach that.",
    "key": "Export it from Keynote as a PDF or PowerPoint file and attach that.",
}

MAX_UNPACKED = 200 * 1024 * 1024
MAX_PAGES = 2_000
MAX_SECONDS = 300.0
MAX_SHEET_ROWS = 20_000

#: Fewer characters than this on a page with a picture means the page is the picture.
_SCANNED_BELOW = 25
#: Letters some fonts draw as one: "file" with one sign for "fi" is not found by its name.
_JOINED = str.maketrans({
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\ufb05": "st", "\ufb06": "st", "\u00ad": None, "\x00": None,
})
_PAGE_NUMBER = re.compile(r"^\W*\d{1,4}\W*$")


class Unreadable(ValueError):
    """The file cannot be read; the message says why, for the person."""


@dataclass
class Read:
    """What was found: the text of each part, in order, and which pages are only pictures."""

    kind: str
    parts: list[tuple[str, str]] = field(default_factory=list)
    scanned: list[int] = field(default_factory=list)
    total: int = 0
    #: Whether reading stopped before the end.
    cut: bool = False

    def text(self) -> str:
        return "\n\n".join(
            f"[{name}]\n{body}" if name else body for name, body in self.parts if body
        )


Progress = Callable[[int, int], None]


def read(kind: str, data: bytes, progress: Progress | None = None) -> Read:
    said = progress or (lambda _done, _total: None)
    if kind == "pdf":
        return _pdf(data, said)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if any(item.flag_bits & 1 for item in archive.infolist()):
                raise Unreadable("It is protected with a password.")
            if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                raise Unreadable("It is too large to read once unpacked.")
            return {"docx": _docx, "odt": _odt, "pptx": _pptx, "xlsx": _xlsx}[kind](archive)
    except zipfile.BadZipFile:
        # A protected Office file is no zip file at all but the older kind of container.
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise Unreadable("It is protected with a password, or in an older format.") from None
        raise Unreadable("The file is damaged.") from None
    except (ElementTree.ParseError, KeyError, OSError, NotImplementedError) as exc:
        raise Unreadable("The file is damaged.") from exc


# -- PDF -------------------------------------------------------------------------------------


def _pdf(data: bytes, progress: Progress) -> Read:
    from pypdf import PdfReader

    # It reports every oddity of a file, thousands of lines for some, and none is for anybody.
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise Unreadable("It is protected with a password.")
        total = len(reader.pages)
    except Unreadable:
        raise
    except Exception as exc:  # noqa: BLE001 - whatever a broken file does to the reader
        raise Unreadable("The file is damaged.") from exc

    started = time.monotonic()
    found, lines = Read("pdf", total=total), []
    for number in range(min(total, MAX_PAGES)):
        if time.monotonic() - started > MAX_SECONDS:
            break
        progress(number, total)
        try:
            page = reader.pages[number]
            raw = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - one bad page is one page
            page, raw = None, ""
        raw = re.sub(r"(\w)-\n(\w)", r"\1\2", raw.translate(_JOINED))
        lines.append([" ".join(line.split()) for line in raw.split("\n") if line.strip()])
        if sum(map(len, lines[-1])) < _SCANNED_BELOW and (page is None or _has_picture(page)):
            found.scanned.append(number)
    found.cut = len(lines) < total

    # What stands at the top or the end of most pages is no part of the text.
    edges = Counter(line for page in lines for line in {*page[:2], *page[-2:]} if len(line) < 120)
    running = {line for line, count in edges.items() if count >= max(3, len(lines) // 2)}
    for number, page in enumerate(lines):
        kept = [
            line
            for at, line in enumerate(page)
            if not (at < 2 or at >= len(page) - 2)
            or (line not in running and not _PAGE_NUMBER.match(line))
        ]
        found.parts.append((f"Page {number + 1}", "\n".join(kept)))
    return found


def _has_picture(page) -> bool:
    try:
        things = page["/Resources"]["/XObject"].get_object()
        return any(
            things[name].get_object().get("/Subtype") in ("/Image", "/Form") for name in things
        )
    except Exception:  # noqa: BLE001 - a page without any, or one that is not to be understood
        return False


# -- Office files ----------------------------------------------------------------------------


def _tag(element) -> str:
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _get(element, name: str) -> str | None:
    """An attribute by its own name, whichever namespace it is written in."""

    return next(
        (value for key, value in element.attrib.items() if key.rpartition("}")[2] == name), None
    )


def _xml(archive: zipfile.ZipFile, name: str):
    data = archive.read(name)
    if b"<!DOCTYPE" in data[:4096] or b"<!ENTITY" in data:
        raise Unreadable("The file is damaged.")  # no office program writes one
    return ElementTree.fromstring(data)


def _tidy(text: str) -> str:
    return "\n".join(" ".join(line.split()) for line in text.split("\n")).strip()


def _table(rows: Iterator[list[str]]) -> str:
    lines = []
    for row in rows:
        cells = [" ".join(cell.split()) for cell in row]
        while cells and not cells[-1]:
            cells.pop()
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _docx(archive: zipfile.ZipFile) -> Read:
    body = next(item for item in _xml(archive, "word/document.xml") if _tag(item) == "body")
    # Word notes where its pages ended when it last showed them; without that, only the breaks
    # somebody made are known.
    laid_out = any(_tag(item) == "lastRenderedPageBreak" for item in body.iter())
    pages: list[list[str]] = [[]]

    def paragraph(item) -> str:
        said: list[str] = []

        def walk(node) -> None:
            tag = _tag(node)
            if tag in ("Fallback", "del", "moveFrom"):  # said twice, or taken out
                return
            if tag == "t":
                said.append(node.text or "")
            elif tag == "tab":
                said.append("\t")
            elif tag == "br" and _get(node, "type") != "page":
                said.append("\n")
            elif tag == ("lastRenderedPageBreak" if laid_out else "br"):
                said.append("\f")
            for child in node:
                if _tag(child) not in ("pPr", "rPr"):
                    walk(child)

        walk(item)
        style = next(
            (_get(node, "val") or "" for node in item.iter() if _tag(node) == "pStyle"), ""
        )
        level = re.fullmatch(r"(?:heading|berschrift|titre|t[ií]tulo)\s*([1-6])", style, re.I)
        text = "".join(said)
        if text.strip() and (level or style.lower() == "title"):
            mark = "#" * (int(level[1]) if level else 1)
            before, _, words = text.rpartition("\f")
            text = (before + "\f" if before or "\f" in text else "") + f"{mark} {words.strip()}"
        return text

    def add(text: str) -> None:
        first, *rest = text.split("\f")
        for page in [first, *rest][:1]:
            if _tidy(page):
                pages[-1].append(_tidy(page))
        for page in rest:
            pages.append([_tidy(page)] if _tidy(page) else [])

    def blocks(parent) -> None:
        for item in parent:
            tag = _tag(item)
            if tag == "p":
                add(paragraph(item))
            elif tag == "tbl":
                add(
                    _table(
                        [
                            " ".join(
                                paragraph(p).replace("\f", " ")
                                for p in cell.iter()
                                if _tag(p) == "p"
                            )
                            for cell in row
                            if _tag(cell) == "tc"
                        ]
                        for row in item
                        if _tag(row) == "tr"
                    )
                )
            elif tag in ("sdt", "sdtContent", "customXml", "ins"):
                blocks(item)

    blocks(body)
    if len(pages) == 1:
        return Read("docx", [("", "\n".join(pages[0]))], total=1)
    parts = [(f"Page {at}", "\n".join(page)) for at, page in enumerate(pages, 1)]
    return Read("docx", parts, total=len(parts))


def _odt(archive: zipfile.ZipFile) -> Read:
    lines: list[str] = []

    def words(node) -> str:
        said = [node.text or ""]
        for child in node:
            tag = _tag(child)
            if tag == "s":
                said.append(" " * int(_get(child, "c") or 1))
            elif tag == "tab":
                said.append("\t")
            elif tag == "line-break":
                said.append("\n")
            elif tag not in ("annotation", "note-citation"):
                said.append(words(child))
            said.append(child.tail or "")
        return "".join(said)

    def blocks(parent) -> None:
        for item in parent:
            tag = _tag(item)
            if tag == "h":
                level = min(6, int(_get(item, "outline-level") or 1))
                lines.append(f"{'#' * level} {_tidy(words(item))}")
            elif tag == "p":
                lines.append(_tidy(words(item)))
            elif tag == "table":
                lines.append(
                    _table(
                        [
                            " ".join(words(p) for p in cell.iter() if _tag(p) in ("p", "h"))
                            for cell in row
                            if _tag(cell) == "table-cell"
                        ]
                        for row in item.iter()
                        if _tag(row) == "table-row"
                    )
                )
            elif tag != "tracked-changes":
                blocks(item)

    content = _xml(archive, "content.xml")
    blocks(next(item for item in content.iter() if _tag(item) == "body"))
    return Read("odt", [("", "\n".join(line for line in lines if line))], total=1)


def _linked(archive: zipfile.ZipFile, name: str) -> dict[str, str]:
    """The files another one of the package refers to, by the id it uses for them."""

    folder, _, own = name.rpartition("/")
    try:
        links = _xml(archive, f"{folder}/_rels/{own}.rels")
    except KeyError:
        return {}
    found = {}
    for link in links:
        target = _get(link, "Target") or ""
        if _get(link, "TargetMode") == "External" or not target:
            continue
        steps: list[str] = [] if target.startswith("/") else folder.split("/")
        for step in target.strip("/").split("/"):
            if step == "..":
                steps = steps[:-1]
            elif step != ".":
                steps.append(step)
        found[_get(link, "Id") or ""] = "/".join(steps)
    return found


def _pptx(archive: zipfile.ZipFile) -> Read:
    links = _linked(archive, "ppt/presentation.xml")
    shown = _xml(archive, "ppt/presentation.xml")
    order = [
        links.get(value)
        for item in shown.iter()
        if _tag(item) == "sldId"
        for key, value in item.attrib.items()
        if key.endswith("}id")
    ]

    def words(name: str) -> str:
        lines = []
        for item in _xml(archive, name).iter():
            if _tag(item) == "tbl":
                lines.append(
                    _table(
                        [
                            "".join(t.text or "" for t in cell.iter() if _tag(t) == "t")
                            for cell in row
                            if _tag(cell) == "tc"
                        ]
                        for row in item
                        if _tag(row) == "tr"
                    )
                )
            elif (
                _tag(item) == "txBody"
            ):  # the text of a table's cells is in one too: once is enough
                for paragraph in item:
                    if _tag(paragraph) == "p":
                        lines.append(
                            "".join(
                                node.text or ""
                                if _tag(node) == "t"
                                else "\n" * (_tag(node) == "br")
                                for node in paragraph.iter()
                            )
                        )
        seen = {cell for line in lines if " | " in line for cell in line.split(" | ")}
        kept = []
        for line in map(_tidy, lines):
            if line and line not in seen:
                seen.add(line)
                kept.append(line)
        return "\n".join(kept)

    parts = []
    for at, name in enumerate(filter(None, order), 1):
        text = words(name)
        spoken = next(
            (link for link in _linked(archive, name).values() if "/notesSlides/" in link), None
        )
        if spoken:
            said = "\n".join(
                line for line in words(spoken).split("\n") if not _PAGE_NUMBER.match(line)
            )
            text += f"\nSpeaker notes: {said}" if said else ""
        parts.append((f"Slide {at}", text.strip()))
    return Read("pptx", parts, total=len(parts))


def _xlsx(archive: zipfile.ZipFile) -> Read:
    names = set(archive.namelist())
    shared = []
    if "xl/sharedStrings.xml" in names:
        shared = [
            "".join(t.text or "" for t in item.iter() if _tag(t) == "t")
            for item in _xml(archive, "xl/sharedStrings.xml")
            if _tag(item) == "si"
        ]
    dates = _date_styles(archive) if "xl/styles.xml" in names else set()
    links, book = _linked(archive, "xl/workbook.xml"), _xml(archive, "xl/workbook.xml")
    from_1904 = any(
        _tag(item) == "workbookPr" and _get(item, "date1904") in ("1", "true") for item in book
    )
    found = Read("xlsx")
    for sheet in (item for item in book.iter() if _tag(item) == "sheet"):
        name = next(
            (links.get(value) for key, value in sheet.attrib.items() if key.endswith("}id")), None
        )
        if not name or name not in names:
            continue
        rows, cut = _rows(_xml(archive, name), shared, dates, from_1904)
        found.cut |= cut
        found.parts.append(
            (f"Sheet {_get(sheet, 'name') or len(found.parts) + 1}", _table(iter(rows)))
        )
    found.total = len(found.parts)
    return found


def _date_styles(archive: zipfile.ZipFile) -> set[int]:
    styles = _xml(archive, "xl/styles.xml")
    own = {
        int(_get(item, "numFmtId") or 0): _get(item, "formatCode") or ""
        for item in styles.iter()
        if _tag(item) == "numFmt"
    }

    def is_date(number: int) -> bool:
        plain = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", own.get(number, ""))
        return 14 <= number <= 22 or bool(re.search(r"[ymdh]", plain, re.I))

    used = next((item for item in styles if _tag(item) == "cellXfs"), ())
    return {at for at, item in enumerate(used) if is_date(int(_get(item, "numFmtId") or 0))}


def _rows(
    sheet, shared: list[str], dates: set[int], from_1904: bool
) -> tuple[list[list[str]], bool]:
    rows: list[list[str]] = []
    for row in (item for item in sheet.iter() if _tag(item) == "row"):
        if len(rows) >= MAX_SHEET_ROWS:
            return rows, True
        cells: list[str] = []
        for cell in row:
            letters = re.match(r"[A-Z]+", _get(cell, "r") or "")
            column = 0
            for letter in letters[0] if letters else "":
                column = column * 26 + ord(letter) - 64
            while len(cells) < min(column, 500) - 1:
                cells.append("")
            cells.append(_value(cell, shared, dates, from_1904))
        rows.append(cells)
    return rows, False


def _value(cell, shared: list[str], dates: set[int], from_1904: bool) -> str:
    kind = _get(cell, "t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter() if _tag(t) == "t")
    value = next((item.text or "" for item in cell if _tag(item) == "v"), "")
    if kind == "s":
        return shared[int(value)] if value.isdigit() and int(value) < len(shared) else ""
    if kind == "b":
        return "yes" if value == "1" else "no"
    if kind in ("str", "e") or not value:
        return value
    try:
        number = float(value)
        if int(_get(cell, "s") or 0) in dates:
            day = datetime(1904, 1, 1) if from_1904 else datetime(1899, 12, 30)
            moment = day + timedelta(days=number)
            if number < 1:
                return moment.strftime("%H:%M")
            return moment.strftime("%Y-%m-%d" if number == int(number) else "%Y-%m-%d %H:%M")
        return f"{number:.10g}" if abs(number) < 1e15 else value
    except (ValueError, OverflowError):
        return value
