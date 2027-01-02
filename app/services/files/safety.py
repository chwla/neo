from __future__ import annotations

import re
import unicodedata
from pathlib import Path

SUPPORTED_EXTENSIONS = {
    "txt",
    "md",
    "py",
    "js",
    "jsx",
    "ts",
    "tsx",
    "c",
    "cpp",
    "h",
    "hpp",
    "java",
    "go",
    "rs",
    "json",
    "yaml",
    "yml",
    "toml",
    "env.example",
    "html",
    "css",
    "sql",
    "sh",
    "ps1",
    *(
        "csv tsv log jsonl ndjson xml ini cfg conf properties rst adoc org tex bib text markdown "
        "mdx srt vtt ics vcf eml diff patch "
        "htm xhtml scss sass less vue svelte astro graphql gql proto "
        "mjs cjs mts cts pyi ipynb rb php swift kt kts scala groovy gradle cs fs vb csproj sln "
        "m mm cc cxx hh hxx ino dart lua r jl pl pm ex exs erl hs clj ml nim zig asm s tf hcl "
        "bat cmd psm1 bash zsh fish cmake mk"
    ).split(),
}

#: Text by their name alone.
TEXT_NAMES = {
    "makefile", "dockerfile", "license", "licence", "readme", "changelog", "authors", "notice",
    "gemfile", "rakefile", "procfile", "jenkinsfile", "vagrantfile",
}

#: Keys and certificates are text too, but not for an AI to read.
NEVER_READ = {
    "pem", "key", "ppk", "p8", "p12", "pfx", "crt", "cer", "der", "csr", "jks", "keystore",
    "kdbx", "gpg", "pgp", "asc", "ovpn", "mobileprovision",
}

#: Images are previewable, but not as *text*. They are deliberately kept out of
#: SUPPORTED_EXTENSIONS: that set gates extract_text, and a JPEG rarely carries a
#: null byte in its first 8 KB, so admitting it there would sail past the binary
#: probe and latin-1 decode the pixels into 500 KB of mojibake.
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "avif"}


def sanitize_filename(value: str) -> str:
    name = Path((value or "upload").replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .")
    return name[:180] or "upload"


#: They turn the direction of what follows around, which can hide how a name really ends.
_TURNS_TEXT = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def shown_name(value: str) -> str:
    """What a file is called on the screen and in a download: its own name, in any script.

    ``sanitize_filename`` makes the name of the stored copy, which keeps only plain letters.
    """

    name = unicodedata.normalize("NFC", Path((value or "").replace("\\", "/")).name)
    name = _TURNS_TEXT.sub("", name)
    name = "".join(c for c in name if unicodedata.category(c) not in {"Cc", "Cs", "Zl", "Zp"})
    name = re.sub(r'[<>:"|?*]+', "_", name).strip(" .")
    if len(name) > 180:
        suffix = Path(name).suffix[:20]
        name = name[: 180 - len(suffix)] + suffix
    return name or "upload"


def extension_for(filename: str) -> str | None:
    lowered = filename.lower()
    if lowered.endswith(".env.example") or lowered == "env.example":
        return "env.example"
    suffix = Path(lowered).suffix.lstrip(".")
    return suffix or None


def is_preview_supported(filename: str) -> bool:
    """Whether the name says that it is text. An upload is looked into too (``extract_text``)."""

    extension = extension_for(filename)
    return extension in SUPPORTED_EXTENSIONS or (
        extension is None and Path(filename).name.lower() in TEXT_NAMES
    )


def is_image(filename: str) -> bool:
    return extension_for(filename) in IMAGE_EXTENSIONS


def safe_storage_path(root: Path, internal_filename: str) -> Path:
    root = root.resolve()
    candidate = (root / internal_filename).resolve()
    if candidate.parent != root:
        raise ValueError("Unsafe workspace storage path.")
    return candidate
