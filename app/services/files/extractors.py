from __future__ import annotations

import codecs
import re

from app.services.files import rtf
from app.services.files.safety import NEVER_READ, extension_for, is_image, is_preview_supported

#: Signs that are in no text, though some logs have colours (escape) and page breaks.
_NO_TEXT = re.compile(r"[\x00-\x07\x0b\x0e-\x1a\x1c-\x1f]")
_PRIVATE_KEY = re.compile(rb"\s*-----BEGIN [A-Z ]*PRIVATE KEY")

#: "env.py" and "env.ts" are parts of a program, and the example is there to be read.
_NOT_THE_ENV = frozenset({
    "env.example", "py", "js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts", "go", "rs", "rb",
    "php", "java", "kt", "swift", "dart", "c", "h", "cpp", "hpp", "cs", "md", "html", "vue",
})

A_KEY = "This looks like a key or saved passwords, so Neo does not read it."


def extract_text(filename: str, content: bytes, max_chars: int) -> tuple[str | None, dict]:
    if is_image(filename):
        # There is no text to extract, but the file is very much previewable --
        # as pixels. Saying so is what stops the Files page reporting "Preview is
        # not supported" for something it can simply show.
        return None, {"preview_supported": True, "preview_kind": "image", "truncated": False}
    if _is_a_key(filename, content):
        return None, {"preview_supported": False, "truncated": False, "problem": A_KEY}
    found = _written(filename, content)
    if found is None:
        binary = {"binary_detected": True} if b"\x00" in content[:8192] else {}
        return None, {"preview_supported": False, **binary, "truncated": False}
    text, encoding = found
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    original_chars = len(text)
    truncated = original_chars > max_chars
    if truncated:
        text = text[:max_chars]
    return text, {
        "preview_supported": True,
        "encoding": encoding,
        "truncated": truncated,
        "extracted_chars": len(text),
        "original_chars_estimate": original_chars,
    }


def _is_a_key(filename: str, content: bytes) -> bool:
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        # What ">" writes in Windows PowerShell. Half of it is zeros, and it is text all the same.
        content = content[:8192].decode("utf-16", "ignore").encode()
    if b"\x00" in content[:8192]:
        return False
    name = filename.lower().lstrip(".")
    return (
        extension_for(filename) in NEVER_READ
        or bool(_PRIVATE_KEY.match(content.removeprefix(codecs.BOM_UTF8)))
        or name.split(".")[0] == "env" and extension_for(filename) not in _NOT_THE_ENV
    )


def _written(filename: str, content: bytes) -> tuple[str, str] | None:
    """The text and how it was written down, or None for what is no text.

    What is inside decides, because people have text under every name. The name only helps with
    old files, whose letters beyond the plain ones could be anything.
    """

    if rtf.is_rtf(content):
        return rtf.text_of(content), "rtf"
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return content.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            return None
    if b"\x00" in content[:8192]:
        return None
    by_name = is_preview_supported(filename)
    for encoding in ("utf-8", *(("cp1252", "latin-1") if by_name else ())):
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not by_name and _NO_TEXT.search(text):
            return None
        return text, encoding
    return None
