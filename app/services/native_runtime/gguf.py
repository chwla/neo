"""Read a GGUF file's header (metadata only), with hard limits, before anything loads it.

A model file is untrusted input: llama.cpp has had heap overflows in exactly this
parsing. Neo reads only the header, in Python, and every count and length is checked
against the file's size and fixed caps before it is believed, so a crafted header can
make this fail but never make it allocate or read without bound. Arrays (the tokenizer's
vocabulary, often 150 000 strings) are skipped by seeking, not loaded.

What comes out is what Neo plans with: the architecture, the trained context, the
attention shape that sizes the key/value cache, whether the file is a vision projector
or an embedding model, and whether it carries a chat template.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

MAGIC = b"GGUF"
SUPPORTED_VERSIONS = (2, 3)
MAX_KV = 65_536
MAX_TENSORS = 1_000_000
MAX_KEY_BYTES = 65_536
#: Strings kept in full; longer ones (chat templates run to ~20 KB) are measured, not kept.
KEEP_STRING_BYTES = 64 * 1024
MAX_STRING_BYTES = 16 * 1024 * 1024
MAX_ARRAY_ITEMS = 64_000_000
MAX_HEADER_BYTES = 256 * 1024 * 1024

# GGUF value types
_UINT8, _INT8, _UINT16, _INT16, _UINT32, _INT32, _FLOAT32, _BOOL, _STRING, _ARRAY = range(10)
_UINT64, _INT64, _FLOAT64 = 10, 11, 12
_SCALAR = {
    _UINT8: "<B", _INT8: "<b", _UINT16: "<H", _INT16: "<h", _UINT32: "<I", _INT32: "<i",
    _FLOAT32: "<f", _BOOL: "<?", _UINT64: "<Q", _INT64: "<q", _FLOAT64: "<d",
}


class GGUFError(ValueError):
    """The file is not a GGUF model Neo can use; the message says why, for a person."""


@dataclass(frozen=True)
class GGUFInfo:
    version: int
    tensor_count: int
    architecture: str
    name: str
    #: ``general.type``: "model", "mmproj" (a vision projector) or "" when absent.
    file_type: str
    context_length: int | None
    block_count: int | None
    embedding_length: int | None
    head_count: int | None
    head_count_kv: int | None
    key_length: int | None
    value_length: int | None
    sliding_window: int | None
    has_chat_template: bool
    pooling_type: int | None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_projector(self) -> bool:
        return self.file_type == "mmproj" or self.architecture == "clip"

    @property
    def is_embedding(self) -> bool:
        """An embedding model: a pooling type, or an encoder architecture."""

        return (self.pooling_type not in (None, 0)) or self.architecture in {
            "bert", "nomic-bert", "nomic-bert-moe", "jina-bert-v2", "t5encoder", "gemma-embedding",
        }

    def kv_bytes_per_token(self, bytes_per_value: int = 2) -> int | None:
        """Key/value cache bytes per token at f16, when the header says enough."""

        layers, heads_kv = self.block_count, self.head_count_kv or self.head_count
        if not layers or not heads_kv:
            return None
        key = self.key_length
        value = self.value_length
        if (key is None or value is None) and self.embedding_length and self.head_count:
            per_head = self.embedding_length // self.head_count
            key = key or per_head
            value = value or per_head
        if not key or not value:
            return None
        return layers * heads_kv * (key + value) * bytes_per_value


class _Reader:
    def __init__(self, handle: BinaryIO, size: int) -> None:
        self.handle, self.size = handle, size

    def _need(self, count: int) -> None:
        if count < 0 or self.handle.tell() + count > min(self.size, MAX_HEADER_BYTES):
            raise GGUFError("The model file's header is cut short or damaged.")

    def read(self, count: int) -> bytes:
        self._need(count)
        data = self.handle.read(count)
        if len(data) != count:
            raise GGUFError("The model file's header is cut short or damaged.")
        return data

    def skip(self, count: int) -> None:
        self._need(count)
        self.handle.seek(count, os.SEEK_CUR)

    def skip_strings(self, count: int) -> None:
        """Skip ``count`` length-prefixed strings, reading their lengths a block at a time."""

        limit = min(self.size, MAX_HEADER_BYTES)
        buffer, position = b"", 0
        for _ in range(count):
            if len(buffer) - position < 8:
                remaining = buffer[position:]
                block = self.handle.read(min(1 << 20, max(0, limit - self.handle.tell())))
                buffer, position = remaining + block, 0
                if len(buffer) < 8:
                    raise GGUFError("The model file's header is cut short or damaged.")
            (length,) = struct.unpack_from("<Q", buffer, position)
            if length > MAX_STRING_BYTES:
                raise GGUFError("The model file's header has an implausibly long text field.")
            position += 8
            available = len(buffer) - position
            if length <= available:
                position += length
            else:
                buffer, position = b"", 0
                self.skip(length - available)
        # Give back what was read ahead of the last string.
        self.handle.seek(position - len(buffer), os.SEEK_CUR)
        if self.handle.tell() > limit:
            raise GGUFError("The model file's header is cut short or damaged.")

    def scalar(self, kind: int) -> Any:
        fmt = _SCALAR[kind]
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.read(8))[0]

    def string(self, *, limit: int = MAX_STRING_BYTES, keep: int = KEEP_STRING_BYTES) -> str | int:
        """The string, or its length when longer than ``keep`` (it is skipped)."""

        length = self.u64()
        if length > limit:
            raise GGUFError("The model file's header has an implausibly long text field.")
        if length > keep:
            self.skip(length)
            return length
        return self.read(length).decode("utf-8", "replace")

    def value(self, kind: int, depth: int = 0) -> Any:
        if kind in _SCALAR:
            return self.scalar(kind)
        if kind == _STRING:
            return self.string()
        if kind == _ARRAY:
            if depth > 2:
                raise GGUFError("The model file's header nests arrays too deeply.")
            item_kind = struct.unpack("<I", self.read(4))[0]
            count = self.u64()
            if count > MAX_ARRAY_ITEMS:
                raise GGUFError("The model file's header has an implausibly long list.")
            if item_kind in _SCALAR:
                width = struct.calcsize(_SCALAR[item_kind])
                self.skip(count * width)
            elif item_kind == _STRING:
                self.skip_strings(count)
            elif item_kind == _ARRAY:
                for _ in range(count):
                    self.value(_ARRAY, depth + 1)
            else:
                raise GGUFError("The model file's header has a value of unknown type.")
            return {"array_of": item_kind, "count": count}
        raise GGUFError("The model file's header has a value of unknown type.")


def read_header(path: str | os.PathLike[str]) -> GGUFInfo:
    """Parse the header of ``path``. Raises ``GGUFError`` for anything that is not right."""

    target = Path(path)
    try:
        size = target.stat().st_size
        handle = target.open("rb")
    except OSError as exc:
        raise GGUFError(f"The model file cannot be read ({exc.strerror}).") from None
    with handle:
        reader = _Reader(handle, size)
        if size < 24 or reader.read(4) != MAGIC:
            raise GGUFError("This is not a GGUF model file.")
        version = struct.unpack("<I", reader.read(4))[0]
        if version not in SUPPORTED_VERSIONS:
            raise GGUFError(f"This GGUF version ({version}) is not supported.")
        tensors = reader.u64()
        kv_count = reader.u64()
        if tensors > MAX_TENSORS or kv_count > MAX_KV:
            raise GGUFError("The model file's header has implausible counts.")
        metadata: dict[str, Any] = {}
        template_length = 0
        for _ in range(kv_count):
            key = reader.string(limit=MAX_KEY_BYTES, keep=MAX_KEY_BYTES)
            kind = struct.unpack("<I", reader.read(4))[0]
            value = reader.value(kind)
            if not isinstance(key, str):
                raise GGUFError("The model file's header has a damaged key.")
            if key == "tokenizer.chat_template":
                template_length = value if isinstance(value, int) else len(value)
                value = f"<{template_length} characters>"
            metadata[key] = value
    return _info(version, tensors, metadata, template_length)


def _int(metadata: dict[str, Any], key: str) -> int | None:
    value = metadata.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value < 1 << 40 else None


def _info(version: int, tensors: int, metadata: dict[str, Any], template_length: int) -> GGUFInfo:
    architecture = str(metadata.get("general.architecture") or "")
    if not architecture:
        raise GGUFError("The model file does not say what architecture it is.")
    prefix = architecture
    return GGUFInfo(
        version=version,
        tensor_count=tensors,
        architecture=architecture,
        name=str(metadata.get("general.name") or ""),
        file_type=str(metadata.get("general.type") or ""),
        context_length=_int(metadata, f"{prefix}.context_length"),
        block_count=_int(metadata, f"{prefix}.block_count"),
        embedding_length=_int(metadata, f"{prefix}.embedding_length"),
        head_count=_int(metadata, f"{prefix}.attention.head_count"),
        head_count_kv=_int(metadata, f"{prefix}.attention.head_count_kv"),
        key_length=_int(metadata, f"{prefix}.attention.key_length"),
        value_length=_int(metadata, f"{prefix}.attention.value_length"),
        sliding_window=_int(metadata, f"{prefix}.attention.sliding_window"),
        has_chat_template=template_length > 0,
        pooling_type=metadata.get(f"{prefix}.pooling_type")
        if isinstance(metadata.get(f"{prefix}.pooling_type"), int) else None,
        metadata={k: v for k, v in metadata.items() if not isinstance(v, dict)},
    )
