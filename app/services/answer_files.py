"""An answer as a file people can hand on: a Word document, or its tables for Excel.

Written with what Python brings along. Both kinds are zip files of XML, and only the few parts
that such a file needs are in them.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from xml.sax.saxutils import escape, quoteattr

WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
EXCEL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

#: What XML cannot hold at all. Word refuses a whole document for one of them.
_NO_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_RIGHT_TO_LEFT = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")


def _xml(text: str) -> str:
    return escape(_NO_XML.sub("", text))


# --- reading the answer ------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    url: str = ""


@dataclass(frozen=True)
class Block:
    """``kind``: "text", "heading", "item", "code", "quote", "line" or "table"."""

    kind: str
    text: str = ""
    level: int = 0
    ordered: bool = False
    #: Items with the same number are counted together.
    series: int = 0
    first: int = 1
    rows: list[list[str]] = field(default_factory=list)


_FENCE = re.compile(r"^\s*(`{3,}|~{3,})[^`]*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_LINE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_RULE_CELL = re.compile(r"^:?-+:?$")


def _cells(line: str) -> list[str]:
    text = line.strip().removeprefix("|")
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", text)]


def _table_at(lines: list[str], index: int) -> bool:
    if "|" not in lines[index] or index + 1 >= len(lines):
        return False
    rule = lines[index + 1]
    return "|" in rule and "-" in rule and all(
        _RULE_CELL.match(re.sub(r"\s", "", cell)) for cell in _cells(rule)
    )


def blocks(markdown: str) -> Iterator[Block]:
    """The answer piece by piece, read the way the page shows it."""

    lines = (markdown or "").splitlines()
    index = series = 0
    counting: dict[int, int] = {}  # depth of a list -> its series
    depths: list[int] = []
    while index < len(lines):
        line = lines[index]
        if fence := _FENCE.match(line):
            mark, inside = fence[1], []
            index += 1
            while index < len(lines) and not re.match(
                rf"^\s*{re.escape(mark[0])}{{{len(mark)},}}\s*$", lines[index]
            ):
                inside.append(lines[index])
                index += 1
            index += 1
            yield Block("code", "\n".join(inside))
            continue
        item = None if _LINE.match(line) else _ITEM.match(line)
        if item is None and line.strip() and not line.startswith((" ", "\t")):
            counting, depths = {}, []
        if item is not None:
            indent = len(item[1].replace("\t", "    "))
            depths = [depth for depth in depths if depth < indent] + [indent]
            level, ordered = len(depths) - 1, item[2][0].isdigit()
            first = int(item[2][:-1]) if ordered else 1
            counting = {depth: one for depth, one in counting.items() if depth <= level}
            if level not in counting or (ordered and first == 1):
                series += 1
                counting[level] = series
            yield Block(
                "item", item[3], level=min(level, 8), ordered=ordered,
                series=counting[level], first=first,
            )  # fmt: skip
        elif _table_at(lines, index):
            head = _cells(line)
            rows = [head]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                row = _cells(lines[index])
                rows.append((row + [""] * len(head))[: len(head)])
                index += 1
            yield Block("table", rows=rows)
            continue
        elif heading := _HEADING.match(line):
            yield Block("heading", heading[2], level=len(heading[1]))
        elif _LINE.match(line):
            yield Block("line")
        elif line.lstrip().startswith(">"):
            yield Block("quote", line.lstrip()[1:].strip())
        elif line.strip():
            yield Block("text", line.strip())
        index += 1


_INLINE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\[(?P<label>[^\]\n]+)\]\((?P<href>(?:https?://|mailto:)[^)\s]+)\)"
    r"|(?P<url>https?://[^\s<>\"]{1,2000})"
    r"|\*\*\*(?P<both>[^*\n]+)\*\*\*"
    r"|\*\*(?P<bold>(?:[^*\n]|\*[^*\n]+\*)+?)\*\*"
    r"|(?<!\*)\*(?P<italic>[^*\s][^*\n]*)\*",
    re.I,
)


def runs(text: str, *, bold: bool = False, italic: bool = False) -> Iterator[Run]:
    """A line in its pieces: bold, italic, code and links."""

    at = 0
    for found in _INLINE.finditer(text):
        if found.start() > at:
            yield Run(text[at : found.start()], bold, italic)
        at = found.end()
        if found["code"]:
            yield Run(found["code"], bold, italic, code=True)
        elif found["label"]:
            for run in runs(found["label"], bold=bold, italic=italic):
                yield Run(run.text, run.bold, run.italic, run.code, found["href"])
        elif found["url"]:
            url = found["url"].rstrip(".,:;!?*_")
            while url.endswith(")") and url.count("(") < url.count(")"):
                url = url[:-1]
            yield Run(url, bold, italic, url=url)
            at = found.start() + len(url)
            if at < found.end():
                yield Run(text[at : found.end()], bold, italic)
                at = found.end()
        elif found["both"]:
            yield Run(found["both"], True, True)
        elif found["bold"]:
            yield from runs(found["bold"], bold=True, italic=italic)
        else:
            yield from runs(found["italic"], bold=bold, italic=True)
    if at < len(text):
        yield Run(text[at:], bold, italic)


def plain(text: str) -> str:
    return "".join(run.text for run in runs(text))


# --- Word --------------------------------------------------------------------------------

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
_LINKS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WORD_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml"
_EXCEL_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"


def _zip(parts: dict[str, str]) -> bytes:
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w", zipfile.ZIP_DEFLATED) as file:
        for name, text in parts.items():
            file.writestr(name, _HEAD + text)
    return made.getvalue()


def _types(parts: dict[str, str]) -> str:
    listed = "".join(
        f'<Override PartName="/{name}" ContentType="{kind}+xml"/>' for name, kind in parts.items()
    )
    return (
        f'<Types xmlns="{_TYPES}"><Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{listed}</Types>'
    )


def _relations(links: list[tuple[str, str, bool]]) -> str:
    listed = "".join(
        f'<Relationship Id="rId{number}" Type="{_OFFICE}/{kind}" Target={quoteattr(target)}'
        f'{" TargetMode=" + quoteattr("External") if outside else ""}/>'
        for number, (kind, target, outside) in enumerate(links, 1)
    )
    return f'<Relationships xmlns="{_LINKS}">{listed}</Relationships>'


def _style(name: str, title: str, paragraph: str, letters: str, kind: str = "paragraph") -> str:
    return (
        f'<w:style w:type="{kind}" w:styleId="{name}"><w:name w:val="{title}"/>'
        f"{'<w:basedOn w:val=' + quoteattr('Normal') + '/>' if kind == 'paragraph' else ''}"
        f"{f'<w:pPr>{paragraph}</w:pPr>' if paragraph else ''}"
        f"{f'<w:rPr>{letters}</w:rPr>' if letters else ''}</w:style>"
    )


def _size(half_points: int) -> str:
    return f'<w:sz w:val="{half_points}"/><w:szCs w:val="{half_points}"/>'


_MONO = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/>'
_STYLES = (
    f"<w:styles {_W}><w:docDefaults><w:rPrDefault><w:rPr>"
    '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
    f"{_size(22)}</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>"
    '<w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    "</w:docDefaults>"
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    "</w:style>"
    + "".join(
        _style(
            f"Heading{level}", f"heading {level}",
            '<w:keepNext/><w:spacing w:before="240" w:after="80"/>'
            f'<w:outlineLvl w:val="{level - 1}"/>',
            f"<w:b/>{_size(size)}",
        )
        for level, size in enumerate((34, 28, 25, 23, 22, 22), 1)
    )
    + _style("Quote", "Quote", '<w:ind w:left="480"/>', '<w:i/><w:color w:val="555555"/>')
    + _style(
        "Code", "Code",
        '<w:shd w:val="clear" w:color="auto" w:fill="F3F3F3"/><w:spacing w:after="0"/>',
        f"{_MONO}{_size(19)}",
    )
    + _style(
        "Hyperlink", "Hyperlink", "",
        '<w:color w:val="0563C1"/><w:u w:val="single"/>', "character",
    )
    + "</w:styles>"
)  # fmt: skip


def _numbering(series: dict[int, tuple[int, int]]) -> str:
    """Bullets, and a count of its own for each numbered list (``series``: level and first)."""

    def kind(number: int, form: str, sign: str, begins: tuple[int, int] = (0, 1)) -> str:
        levels = "".join(
            f'<w:lvl w:ilvl="{level}"><w:start w:val="{begins[1] if level == begins[0] else 1}"/>'
            f'<w:numFmt w:val="{form}"/><w:lvlText w:val="{sign.format(level + 1)}"/>'
            f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{(level + 1) * 420}" w:hanging="320"/>'
            "</w:pPr></w:lvl>"
            for level in range(9)
        )
        return f'<w:abstractNum w:abstractNumId="{number}">{levels}</w:abstractNum>'

    kinds = kind(0, "bullet", "•") + "".join(
        kind(number, "decimal", "%{}.", begins) for number, begins in series.items()
    )
    used = "".join(
        f'<w:num w:numId="{number + 1}"><w:abstractNumId w:val="{number}"/></w:num>'
        for number in (0, *series)
    )
    return f"<w:numbering {_W}>{kinds}{used}</w:numbering>"


_LINE_ACROSS = (
    '<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="BBBBBB"/>'
    "</w:pBdr></w:pPr></w:p>"
)
_PAGE = (
    '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1300" w:right="1300" '
    'w:bottom="1300" w:left="1300" w:header="700" w:footer="700" w:gutter="0"/></w:sectPr>'
)


def word(markdown: str) -> bytes:
    """The whole answer as a Word document."""

    links = [("styles", "styles.xml", False), ("numbering", "numbering.xml", False)]
    counted: dict[int, tuple[int, int]] = {}

    def letters(run: Run, rtl: bool) -> str:
        look = (
            ('<w:rStyle w:val="Hyperlink"/>' if run.url else "") + (_MONO if run.code else "")
            + ("<w:b/><w:bCs/>" if run.bold else "") + ("<w:i/><w:iCs/>" if run.italic else "")
            + ("<w:rtl/>" if rtl else "")
        )  # fmt: skip
        said = (
            f"<w:r>{f'<w:rPr>{look}</w:rPr>' if look else ''}"
            f'<w:t xml:space="preserve">{_xml(run.text)}</w:t></w:r>'
        )
        if not run.url:
            return said
        target = ("hyperlink", _NO_XML.sub("", run.url), True)
        if target not in links:
            links.append(target)
        return f'<w:hyperlink r:id="rId{links.index(target) + 1}">{said}</w:hyperlink>'

    def paragraph(
        text: str, look: str = "", after: int | None = None, *,
        bold: bool = False, as_it_is: bool = False,
    ) -> str:  # fmt: skip
        """``look`` comes first: Word refuses a paragraph whose parts are in another order."""

        rtl = bool(_RIGHT_TO_LEFT.search(text[:80]))
        pieces = [Run(text)] if as_it_is else runs(text, bold=bold)
        look += "<w:bidi/>" if rtl else ""
        look += f'<w:spacing w:after="{after}"/>' if after is not None else ""
        return (
            f"<w:p>{f'<w:pPr>{look}</w:pPr>' if look else ''}"
            f"{''.join(letters(run, rtl) for run in pieces)}</w:p>"
        )

    body = []
    for block in blocks(markdown):
        if block.kind == "heading":
            body.append(paragraph(block.text, f'<w:pStyle w:val="Heading{block.level}"/>'))
        elif block.kind == "item":
            number = 1
            if block.ordered:
                counted.setdefault(block.series, (block.level, block.first))
                number = block.series + 1
            body.append(paragraph(
                block.text,
                f'<w:numPr><w:ilvl w:val="{block.level}"/><w:numId w:val="{number}"/></w:numPr>',
                after=40,
            ))  # fmt: skip
        elif block.kind == "code":
            body += [
                paragraph(line.replace("\t", "    "), '<w:pStyle w:val="Code"/>', as_it_is=True)
                for line in block.text.split("\n")
            ]
            body.append("<w:p/>")
        elif block.kind == "quote":
            body.append(paragraph(block.text, '<w:pStyle w:val="Quote"/>'))
        elif block.kind == "line":
            body.append(_LINE_ACROSS)
        elif block.kind == "table":
            body.append(_word_table(block.rows, paragraph))
        else:
            body.append(paragraph(block.text))
    return _zip({
        "[Content_Types].xml": _types({
            "word/document.xml": f"{_WORD_TYPE}.document.main",
            "word/styles.xml": f"{_WORD_TYPE}.styles",
            "word/numbering.xml": f"{_WORD_TYPE}.numbering",
        }),
        "_rels/.rels": _relations([("officeDocument", "word/document.xml", False)]),
        "word/document.xml": f"<w:document {_W} {_R}><w:body>{''.join(body) or '<w:p/>'}{_PAGE}"
        "</w:body></w:document>",
        "word/styles.xml": _STYLES,
        "word/numbering.xml": _numbering(counted),
        "word/_rels/document.xml.rels": _relations(links),
    })  # fmt: skip


def _word_table(rows: list[list[str]], paragraph) -> str:
    sides = "".join(
        f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="BBBBBB"/>'
        for side in ("top", "left", "bottom", "right", "insideH", "insideV")
    )
    look = (
        f'<w:tblPr><w:tblW w:w="0" w:type="auto"/><w:tblBorders>{sides}</w:tblBorders>'
        '<w:tblCellMar><w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/>'
        "</w:tblCellMar></w:tblPr>"
    )
    grid = f"<w:tblGrid>{'<w:gridCol/>' * len(rows[0])}</w:tblGrid>"
    lines = []
    for number, row in enumerate(rows):
        cells = "".join(
            f"<w:tc><w:tcPr/>{paragraph(cell, after=40, bold=number == 0)}</w:tc>" for cell in row
        )
        top = "<w:trPr><w:tblHeader/></w:trPr>" if number == 0 else ""
        lines.append(f"<w:tr>{top}{cells}</w:tr>")
    return f"<w:tbl>{look}{grid}{''.join(lines)}</w:tbl><w:p/>"


# --- Excel -------------------------------------------------------------------------------

_S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
_MONEY = "₹$€£¥"
_NUMBER = re.compile(
    rf"(?P<minus>[-−])?\s?(?P<sign>[{_MONEY}])?\s?"
    r"(?P<whole>0|[1-9]\d{0,14}|[1-9]\d{0,2}(?:,\d{2,3})*,\d{3})"
    r"(?P<rest>\.\d{1,6})?\s?(?P<after>[%€])?"
)
#: Half the world writes 1.234,50. Where one cell does, no comma or point is certain.
_COMMA_IS_A_POINT = re.compile(r"\d,\d{1,2}(?!\d|,\d)")
_MOST_LETTERS = 32_000


def _tables(markdown: str) -> list[tuple[str, list[list[str]]]]:
    """Every table with what it is called: the heading or the bold line above it."""

    found, above = [], ""
    for block in blocks(markdown):
        if block.kind == "table":
            found.append((above, [[plain(cell) for cell in row] for row in block.rows]))
            above = ""
        elif block.kind == "heading" or re.fullmatch(r"\*\*[^*]+\*\*:?", block.text):
            above = plain(block.text).strip(" :")
    return found


def _sheet_names(titles: list[str]) -> list[str]:
    names: list[str] = []
    for number, title in enumerate(titles, 1):
        name = re.sub(r"[\[\]:*?/\\]", " ", _NO_XML.sub("", title))
        name = " ".join(name.split()).strip("'")[:31].strip() or f"Table {number}"
        if name.casefold() in {one.casefold() for one in names} or name.casefold() == "history":
            name = f"{name[:26].strip()} {number}"
        names.append(name)
    return names


def _column(number: int) -> str:
    letters = ""
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


class _Looks:
    """The number formats in use. 0 is plain, 1 the bold first row."""

    def __init__(self) -> None:
        self.formats: list[str] = []

    def of(self, form: str) -> int:
        if form not in self.formats:
            self.formats.append(form)
        return self.formats.index(form) + 2

    def xml(self) -> str:
        forms = "".join(
            f'<numFmt numFmtId="{number}" formatCode={quoteattr(form)}/>'
            for number, form in enumerate(self.formats, 164)
        )
        looks = "".join(
            f'<xf numFmtId="{number}" fontId="0" fillId="0" borderId="0" xfId="0" '
            'applyNumberFormat="1"/>'
            for number in range(164, 164 + len(self.formats))
        )
        font = '<sz val="11"/><name val="Calibri"/>'
        wrap = '<alignment vertical="top" wrapText="1"/>'
        forms = f'<numFmts count="{len(self.formats)}">{forms}</numFmts>' if forms else ""
        first = "".join(
            f'<xf numFmtId="0" fontId="{number}" fillId="0" borderId="0" xfId="0" '
            f'applyFont="1" applyAlignment="1">{wrap}</xf>'
            for number in (0, 1)
        )
        return (
            f'<styleSheet {_S}>{forms}<fonts count="2"><font>{font}</font><font><b/>{font}</font>'
            '</fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill>'
            '<patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/>'
            '<right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs count="{len(self.formats) + 2}">{first}{looks}</cellXfs></styleSheet>'
        )


def _number(text: str, commas: bool) -> tuple[str, str] | None:
    """A cell Excel can count with, and how it is shown; ``None`` for everything else."""

    found = _NUMBER.fullmatch(text.strip())
    if found is None:
        return None
    grouped, rest = "," in found["whole"], found["rest"] or ""
    if not commas and (grouped or rest):
        return None
    if len(rest) == 4 and not grouped and found["whole"] != "0":
        return None  # 1.234 is a good thousand to one reader and a bit over one to the next
    value = found["whole"].replace(",", "") + (found["rest"] or "")
    decimals = len(found["rest"] or ".") - 1
    form = ("#,##0" if grouped else "0") + ("." + "0" * decimals if decimals else "")
    if found["after"] == "%":
        places = decimals + 2
        digits = value.replace(".", "").rjust(places + 1, "0")
        value = f"{digits[:-places]}.{digits[-places:]}"
        form += "%"
    elif found["after"]:
        form += f' "{found["after"]}"'
    if found["sign"]:
        form = f'"{found["sign"]}"{form}'
    return ("-" if found["minus"] else "") + value, form


_SHEET = (
    f'<worksheet {_S}><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" '
    'topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
    "<cols>{columns}</cols><sheetData>{rows}</sheetData></worksheet>"
)


def _sheet(rows: list[list[str]], looks: _Looks) -> str:
    commas = not any(_COMMA_IS_A_POINT.search(cell) for row in rows for cell in row)
    lines = []
    for at, row in enumerate(rows, 1):
        cells = []
        for column, cell in enumerate(row, 1):
            place = f"{_column(column)}{at}"
            number = _number(cell, commas) if at > 1 else None
            if number:
                value, form = number
                cells.append(f'<c r="{place}" s="{looks.of(form)}"><v>{value}</v></c>')
            elif cell:
                cells.append(
                    f'<c r="{place}" s="{int(at == 1)}" t="inlineStr"><is>'
                    f'<t xml:space="preserve">{_xml(cell[:_MOST_LETTERS])}</t></is></c>'
                )
        lines.append(f'<row r="{at}">{"".join(cells)}</row>')
    widest = (max(len(row[column]) for row in rows) for column in range(len(rows[0])))
    columns = "".join(
        f'<col min="{at}" max="{at}" width="{min(60, max(10, most + 3))}" customWidth="1"/>'
        for at, most in enumerate(widest, 1)
    )
    return _SHEET.replace("{columns}", columns).replace("{rows}", "".join(lines))


def excel(markdown: str) -> bytes | None:
    """The tables of the answer, each on a sheet of its own; ``None`` where there is none.

    Text stays text: nothing in a table ever becomes a formula.
    """

    tables = _tables(markdown)
    if not tables:
        return None
    looks = _Looks()
    names = _sheet_names([title for title, _ in tables])
    sheets = {
        f"worksheets/sheet{at}.xml": _sheet(rows, looks) for at, (_, rows) in enumerate(tables, 1)
    }
    listed = "".join(
        f'<sheet name={quoteattr(name)} sheetId="{at}" r:id="rId{at}"/>'
        for at, name in enumerate(names, 1)
    )
    return _zip({
        "[Content_Types].xml": _types({
            "xl/workbook.xml": f"{_EXCEL_TYPE}.sheet.main",
            "xl/styles.xml": f"{_EXCEL_TYPE}.styles",
            **{f"xl/{name}": f"{_EXCEL_TYPE}.worksheet" for name in sheets},
        }),
        "_rels/.rels": _relations([("officeDocument", "xl/workbook.xml", False)]),
        "xl/workbook.xml": f"<workbook {_S} {_R}><sheets>{listed}</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": _relations(
            [*(("worksheet", name, False) for name in sheets), ("styles", "styles.xml", False)]
        ),
        "xl/styles.xml": looks.xml(),
        **{f"xl/{name}": sheet for name, sheet in sheets.items()},
    })  # fmt: skip


def named(title: str) -> str:
    """A file name every system takes, from the title of a chat."""

    name = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", " ", _NO_XML.sub("", title))
    name = " ".join(name.split())[:80].strip(" .")
    if not name or re.fullmatch(r"(?:con|prn|aux|nul|com\d|lpt\d)(?:\..*)?", name, re.I):
        return "Answer"
    return name
