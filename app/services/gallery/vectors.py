"""Semantic search over what an image turned out to contain.

The embedding is of the *words* the vision model produced -- caption, transcript,
tags -- not of the pixels. Neo's embedding provider is text-only, and a
description embedding answers the question people actually ask ("the one where the
approval button was broken") better than visual similarity would.

Storage and scoring deliberately mirror ``SqliteMemoryVectorIndex``: float32
blobs, a pre-normalised query, a full scan with a heap for the top k. A personal
gallery is a few thousand rows at most, so an approximate index would add a
dependency and a rebuild story to save microseconds.
"""

from __future__ import annotations

import contextvars
import hashlib
import heapq
import logging
import math
import struct
import threading
from collections.abc import Callable

import numpy as np

from app.core.config import get_settings
from app.services.embeddings import EmbeddingValidationError, route_embedder, validated
from app.services.gallery import store
from app.services.provider_runtime.scheduler import foreground_live

_LOG = logging.getLogger("neo.gallery.vectors")

#: Profiles and embedding models whose old vectors were brought up to date since Neo started.
_REFRESHED: set[tuple[str, str, str, str]] = set()
_REFRESH_LOCK = threading.Lock()
_REFRESH_LIMIT = 500

#: Embedding input is capped by the provider at 12k characters. A long OCR
#: transcript is truncated rather than refused: the head of a screenshot's text
#: carries the title and headings, which is what a query usually matches.
_MAX_EMBED_CHARS = 8000


def _pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack(blob: bytes, dimension: int) -> list[float]:
    return list(struct.unpack(f"<{dimension}f", blob))


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if not left_norm or not right_norm:
        return 0.0
    # Clamped because float error can push an identical pair a hair over 1.0,
    # which would let a single result outrank a perfect lexical match.
    return max(0.0, min(1.0, dot / (left_norm * right_norm)))


def embedding_text(item: dict) -> str:
    """What gets embedded, and what the content hash is taken over."""

    parts = [
        item.get("title") or "",
        item.get("caption") or "",
        item.get("ocr_text") or "",
        " ".join(item.get("tags") or []),
    ]
    return "\n".join(part for part in parts if part.strip())[:_MAX_EMBED_CHARS]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class GalleryVectorIndex:
    def __init__(self, provider=None) -> None:
        if provider is None:
            embedder = route_embedder()
            if embedder is None:
                raise LookupError("No embedding model on this computer is configured.")
            provider = validated(embedder, get_settings())
        self._provider = provider
        self.dimension = provider.dimension
        self._failed = False

    def _made_by_provider(self, row: dict) -> bool:
        """Whether the embedding model in use made a stored vector.

        Distances between two models' vectors mean nothing, even at the same length.
        """

        return (row["provider"], row["model"], row["provider_version"]) == (
            self._provider.provider_name,
            self._provider.model_name,
            self._provider.provider_version,
        )

    def index_item(self, item_id: str) -> bool:
        """Embed an item's words. Returns whether a vector was written.

        Skips silently when the text has not changed since the last pass by the
        same embedding model, so editing a tag does not re-embed an unchanged
        caption, and re-enrolling a photo costs nothing.
        """

        item = store.get_item(item_id)
        if not item:
            return False
        text = embedding_text(item)
        if not text.strip():
            return False
        digest = content_hash(text)
        existing = store.get_vector(item_id)
        if (
            existing
            and existing["content_hash"] == digest
            and self._made_by_provider(existing)
        ):
            return False
        try:
            vector = self._provider.embed(text)
        except EmbeddingValidationError as exc:
            # The provider is down or the text is unusable. Lexical search still
            # works, and the next describe, edit or ``refresh`` will retry.
            self._failed = exc.code != "embedding_invalid_input"
            return False
        store.upsert_vector(
            {
                "item_id": item_id,
                "provider": self._provider.provider_name,
                "model": self._provider.model_name,
                "provider_version": self._provider.provider_version,
                "dimension": len(vector),
                "content_hash": digest,
                "vector_blob": _pack(vector),
            }
        )
        return True

    def search(self, query: str, limit: int = 50) -> dict[str, float]:
        """Item id -> cosine similarity, for the ranker to blend.

        An unavailable embedder returns nothing rather than raising: search
        degrades to lexical, which is the difference between worse results and no
        results.
        """

        if not query.strip() or limit <= 0:
            return {}
        try:
            embedded = self._provider.embed(query[:_MAX_EMBED_CHARS])
        except EmbeddingValidationError:
            return {}
        # float64 preserves the precision of the previous Python float sums.
        # Decode float32 storage directly, without allocating a Python float for
        # every dimension of every image, and normalize the query only once.
        query_vector = np.asarray(embedded, dtype=np.float64)
        query_norm = float(np.linalg.norm(query_vector))
        if not query_norm or not math.isfinite(query_norm):
            return {}
        scored: list[tuple[float, str]] = []
        for row in store.iter_vectors():
            dimension = int(row["dimension"])
            if dimension != len(embedded) or not self._made_by_provider(row):
                # A model change leaves old vectors behind. Skip rather than
                # compare across spaces; ``refresh`` rewrites them.
                continue
            try:
                candidate = np.frombuffer(row["vector_blob"], dtype="<f4").astype(np.float64)
            except (TypeError, ValueError):
                continue
            if candidate.size != dimension:
                continue
            norm = float(np.linalg.norm(candidate))
            if not norm or not math.isfinite(norm):
                continue
            score = max(0.0, min(1.0, float(query_vector @ candidate) / (query_norm * norm)))
            if score > 0:
                heapq.heappush(scored, (score, row["item_id"]))
                if len(scored) > limit:
                    heapq.heappop(scored)
        return {item_id: score for score, item_id in scored}

    def refresh(self, *, limit: int, should_stop: Callable[[], bool] = lambda: False) -> int:
        """Embed up to ``limit`` items whose vector is missing or another model's.

        Runs after a change of embedding model, and for what was added while no model
        could be reached. Old vectors stay until they are replaced.
        """

        written = 0
        self._failed = not self._provider.health()
        for item in store.scan_items():
            if self._failed or written >= limit or should_stop():
                break
            written += self.index_item(item["id"])
        return written

    def refresh_in_background(self) -> None:
        """Run ``refresh`` once per start and embedding model, while nobody needs the machine."""

        key = (
            str(get_settings().database_url), self._provider.provider_name,
            self._provider.model_name, self._provider.provider_version,
        )
        with _REFRESH_LOCK:
            if key in _REFRESHED:
                return
            _REFRESHED.add(key)

        def run() -> None:
            finished = False
            try:
                written = self.refresh(limit=_REFRESH_LIMIT, should_stop=foreground_live)
                finished = written < _REFRESH_LIMIT and not self._failed and not foreground_live()
            except Exception as exc:  # noqa: BLE001 - search by words goes on working
                _LOG.warning("gallery vectors were not refreshed: %s", exc)
            if not finished:
                with _REFRESH_LOCK:
                    _REFRESHED.discard(key)  # the next search goes on with it

        context = contextvars.copy_context()
        threading.Thread(
            target=lambda: context.run(run), name="neo-gallery-vectors", daemon=True
        ).start()
