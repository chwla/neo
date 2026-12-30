"""Reading text in pictures with what the computer itself offers. Nothing leaves it.

macOS and Windows both read text in pictures out of the box; on Linux Neo uses ``tesseract``
where the person has installed it. Nothing is downloaded: where none of them is there, a scan
stays a picture and Neo says so.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

_DATA = Path(__file__).parent / "data"
#: A page takes well under a second to a few seconds. This is for one that never ends.
_PAGE_SECONDS = 90.0


class CannotRead(RuntimeError):
    """This computer has nothing that reads pictures of text."""


def _powershell() -> str | None:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    own = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(own) if own.exists() else None


def _command() -> list[str] | None:
    if sys.platform == "darwin":
        return ["/usr/bin/osascript", "-l", "JavaScript", str(_DATA / "ocr_mac.js")]
    if sys.platform == "win32" and (program := _powershell()):
        return [program, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                str(_DATA / "ocr_windows.ps1")]
    return None


def available() -> bool:
    return _command() is not None or shutil.which("tesseract") is not None


def pages(file: Path, numbers: list[int], should_stop: Callable[[], bool]) -> Iterator[str]:
    """The text of these pages of a PDF, one after another."""

    if (command := _command()) is not None:
        yield from _lines([*command, str(file), *map(str, numbers)], should_stop)
        return
    from pypdf import PdfReader

    reader = PdfReader(file)
    for number in numbers:
        if should_stop():
            return
        yield "\n".join(_tesseract(picture) for picture in _pictures(reader.pages[number]))


def picture(file: Path, should_stop: Callable[[], bool] = lambda: False) -> str:
    """The text in a photo or a scan."""

    if (command := _command()) is not None:
        with tempfile.TemporaryDirectory(prefix="neo-read-") as folder:
            upright = Path(folder) / "picture.png"
            upright.write_bytes(_upright(file))
            return next(_lines([*command, str(upright)], should_stop), "")
    return _tesseract(_upright(file))


def _upright(file: Path) -> bytes:
    """The picture as it is meant to be seen: a phone notes how it was held beside the pixels."""

    from PIL import Image, ImageOps

    with Image.open(file) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
    image.thumbnail((4000, 4000))
    out = io.BytesIO()
    image.save(out, "PNG", compress_level=1)
    return out.getvalue()


def _pictures(page) -> list[bytes]:
    from PIL import Image

    found = []
    for item in page.images:
        try:
            image = item.image or Image.open(io.BytesIO(item.data))
            if min(image.size) < 200:  # a logo or a line
                continue
            image = image.convert("RGB").rotate(-int(page.get("/Rotate", 0) or 0), expand=True)
            out = io.BytesIO()
            image.save(out, "PNG", compress_level=1)
            found.append(out.getvalue())
        except Exception:  # noqa: BLE001 - one picture that cannot be opened is one picture
            continue
    return found


def _lines(command: list[str], should_stop: Callable[[], bool]) -> Iterator[str]:
    """Each line the reader prints is one page; it is stopped when it hangs or is not needed."""

    hidden = {"creationflags": 0x08000000} if sys.platform == "win32" else {}
    program = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        **hidden,
    )
    alive = threading.Event()
    ended = threading.Event()

    def watch() -> None:
        waited = 0.0
        while not ended.wait(0.25):
            waited = 0.0 if alive.is_set() else waited + 0.25
            alive.clear()
            if should_stop() or waited > _PAGE_SECONDS:
                program.kill()
                return

    threading.Thread(target=watch, name="neo-ocr-watch", daemon=True).start()
    read = 0
    try:
        for line in program.stdout or ():
            alive.set()
            read += 1
            yield in_order(json.loads(line.decode("utf-8")) or [])
        if program.wait() and not read:
            raise CannotRead("The text in the picture could not be read.")
    finally:
        ended.set()
        if program.poll() is None:
            program.kill()
        program.wait()
        if program.stdout:
            program.stdout.close()


def in_order(found: list) -> str:
    """Lines as somebody reads them: what stands side by side on one line stays on one line."""

    rows: list[list[tuple[float, float, float, str]]] = []
    for left, top, _width, height, text in sorted(found, key=lambda line: line[1] + line[3] / 2):
        middle = top + height / 2
        last = rows[-1] if rows else None
        if last and abs(middle - last[-1][1]) < min(height, last[-1][2]) * 0.5:
            last.append((left, middle, height, str(text)))
        else:
            rows.append([(left, middle, height, str(text))])
    lines = []
    for at, row in enumerate(rows):
        if at and row[0][1] - rows[at - 1][0][1] > 2.2 * max(row[0][2], rows[at - 1][0][2]):
            lines.append("")  # a gap on the page is one in the text
        lines.append("  ".join(text for _, _, _, text in sorted(row)))
    return "\n".join(lines)


def _tesseract(data: bytes) -> str:
    program = shutil.which("tesseract")
    if program is None:
        raise CannotRead("This computer has nothing that reads text in pictures.")
    known = subprocess.run([program, "--list-langs"], capture_output=True, text=True, timeout=30)
    languages = [name for name in known.stdout.split("\n")[1:] if name and name != "osd"]
    done = subprocess.run(
        [program, "stdin", "stdout", "-l", "+".join(languages[:4]) or "eng"],
        input=data, capture_output=True, timeout=_PAGE_SECONDS,
    )
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""
