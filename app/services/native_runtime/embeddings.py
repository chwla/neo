"""Embeddings from Neo's built-in engine.

An embedding model runs in its own small instance next to the chat model. It is loaded
when there is room for it and never at the expense of a model that is loaded: without it,
memory and search fall back to matching words, while an unloaded chat model would cost the
next message a reload.

Vectors are only comparable when the same model made them, so a provider's identity is the
model file's fingerprint, not its name.
"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Any

import requests

from app.services.llm import OpenAICompatibleClient
from app.services.local_models import store
from app.services.native_runtime import gguf, residency
from app.services.native_runtime.client import _SESSION_LOCAL, _as_provider_error
from app.services.native_runtime.supervisor import EngineError, Instance


@lru_cache(maxsize=32)
def _header_dimension(path: str, _mtime_ns: int) -> int | None:
    return gguf.read_header(path).embedding_length


def dimension(entry: dict[str, Any]) -> int | None:
    """How many numbers the model's vectors have."""

    known = entry.get("embedding_length")
    if known:
        return int(known)
    try:  # stored before the length was recorded
        return _header_dimension(str(store.model_path(entry)), int(entry["file"]["mtime_ns"]))
    except (gguf.GGUFError, OSError, KeyError):
        return None


class NativeEmbeddingProvider:
    provider_name = "native"

    def __init__(self, model_id: str, *, timeout: float) -> None:
        entry = store.get(model_id)
        if entry is None or entry.get("kind") != "embedding":
            raise LookupError(f"The embedding model {model_id} is not in Neo's model store.")
        self._entry = entry
        self.model_name = model_id
        self.provider_version = str(entry["file"]["sha256"])
        self.dimension = dimension(entry)
        self.timeout = timeout

    def health(self) -> bool:
        from app.services.native_runtime.service import engine_state

        return engine_state() == "ready" and store.check_files(self._entry)[0]

    def embed(self, text: str) -> list[float]:
        from app.services.provider_runtime.scheduler import Preempted, current_token

        ok, why = store.check_files(self._entry)
        if not ok:
            raise RuntimeError(f"The embedding model cannot be used: {why}.")
        deadline = time.monotonic() + self.timeout
        token = current_token.get()
        try:
            instance = residency.acquire(
                self._entry, int(self._entry.get("context_length") or residency.TIGHT_CONTEXT),
                embeddings=True, background=token is not None,
                should_stop=lambda: time.monotonic() >= deadline
                or (token is not None and token.cancelled),
            )
        except residency.Interrupted as exc:
            if token is not None and token.cancelled:
                raise Preempted(str(exc)) from None
            raise TimeoutError(f"the embedding model was not ready: {exc}") from None
        except EngineError as exc:
            raise _as_provider_error(exc) from exc
        try:
            remaining = max(0.5, deadline - time.monotonic())
            payload = self._post(
                instance, "/v1/embeddings",
                {"input": self._fitted(instance, text, remaining), "model": self.model_name},
                remaining,
            )
        except requests.RequestException:
            residency.note_crash(self._entry, instance)
            raise
        finally:
            residency.release(instance)
        vector = (payload.get("data") or [{}])[0].get("embedding")
        if not isinstance(vector, list) or not vector:
            raise RuntimeError("The embedding model returned no vector.")
        return [float(value) for value in vector]

    def _fitted(self, instance: Instance, text: str, timeout: float) -> str | list[int]:
        """``text``, or its first tokens when there are more than the model reads at once."""

        room = instance.config.ctx
        if len(text.encode()) + 2 <= room:  # a token is at least a byte; two are markers
            return text
        tokens = self._post(
            instance, "/tokenize", {"content": text, "add_special": True}, timeout
        ).get("tokens") or []
        # The closing marker stays: it is part of what the model was trained to read.
        return text if len(tokens) <= room else [*tokens[: room - 1], tokens[-1]]

    @staticmethod
    def _post(instance: Instance, path: str, body: dict[str, Any], timeout: float) -> dict:
        response = OpenAICompatibleClient._checked(
            _SESSION_LOCAL.post(
                f"http://127.0.0.1:{instance.port}{path}", json=body, timeout=timeout,
                headers={"Authorization": f"Bearer {instance.key}"}, allow_redirects=False,
            )
        )
        payload = response.json()
        return payload if isinstance(payload, dict) else {}
