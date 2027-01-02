"""The words of a rich text file, which TextEdit and WordPad make when nothing else is chosen.

Only what is written is taken: fonts, colours, pictures, links behind words and everything a
writer marked as not for readers is passed over. Nothing in the file is run or followed.
"""

from __future__ import annotations

import codecs
import re

_PIECE = re.compile(
    r"\\([a-z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-f]{2})|\\([^a-z])|([{}])|[\r\n]+|(.)",
    re.IGNORECASE | re.DOTALL,
)
#: Groups that hold no words of the text.
_SKIPPED = frozenset(
    "fonttbl colortbl stylesheet listtable listoverridetable rsidtbl generator info pict object "
    "themedata colorschememapping datastore latentstyles xmlnstbl filetbl revtbl fldinst "
    "expandedcolortbl bkmkstart bkmkend header footer headerl headerr footerl footerr".split()
)
#: What a writer hid, or took out while the changes are kept to look at.
_UNSEEN = frozenset({"v", "deleted"})
_SIGNS = {
    "par": "\n", "line": "\n", "sect": "\n\n", "page": "\n\n", "row": "\n", "cell": "\t",
    "tab": "\t", "emdash": "\u2014", "endash": "\u2013", "lquote": "\u2018", "rquote": "\u2019",
    "ldblquote": "\u201c", "rdblquote": "\u201d", "bullet": "\u2022", "emspace": " ",
    "enspace": " ",
}


def is_rtf(content: bytes) -> bool:
    return content[:5] == b"{\\rtf"


def text_of(content: bytes) -> str:
    """The text, with one line for each paragraph."""

    source = content.decode("latin-1")
    page = "cp1252"
    out: list[str] = []
    waiting = bytearray()  # letters given as numbers; some are made of two
    groups: list[tuple[bool, int, frozenset[str]]] = []
    skipped, stands_for, passed = False, 1, 0
    unseen: frozenset[str] = frozenset()  # marked as hidden, or as taken out

    def settle() -> None:
        if waiting:
            out.append(waiting.decode(page, "replace"))
            waiting.clear()

    for piece in _PIECE.finditer(source):
        word, number, code, sign, brace, letter = piece.groups()
        if code:
            if passed:
                passed -= 1
            elif not skipped and not unseen:
                waiting.append(int(code, 16))
            continue
        settle()
        if brace == "{":
            groups.append((skipped, stands_for, unseen))
            passed = 0
        elif brace == "}":
            skipped, stands_for, unseen = groups.pop() if groups else (False, 1, frozenset())
            passed = 0
        elif sign:
            if sign == "*":
                skipped = True
            elif not skipped and not unseen:
                out.append({"~": "\u00a0", "_": "-", "\n": "\n", "\r": "\n"}.get(
                    sign, sign if sign in "\\{}" else ""))
        elif word:
            word = word.lower()
            if word in _SKIPPED:
                skipped = True
            elif word == "ansicpg" and number:
                page = _known(f"cp{number}") or page
            elif word in _UNSEEN:
                unseen = unseen - {word} if number == "0" else unseen | {word}
            elif word == "plain":  # back to how letters are without any mark
                unseen = frozenset()
            elif word == "uc":
                stands_for = max(0, int(number or 1))
            elif word == "u" and number:
                if not skipped and not unseen:
                    out.append(chr(int(number) % 0x10000))
                passed = stands_for  # what follows says the same for older readers
            elif not skipped and not unseen and word in _SIGNS:
                out.append(_SIGNS[word])
        elif letter:
            if passed:
                passed -= 1
            elif not skipped and not unseen:
                out.append(letter)
    settle()
    # Signs outside the first 65,536 are written as two halves.
    text = "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n")


def _known(name: str) -> str:
    try:
        return codecs.lookup(name).name
    except LookupError:
        return ""
