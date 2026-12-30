from __future__ import annotations

import logging
import math
import time
from typing import Any, Protocol

import requests

from app.core.config import Settings, get_settings
from app.services.llm_registry.engines import engine_traits, passed_on_by_ollama
from app.services.llm_registry.service import LLMRegistryService
from app.services.llm_registry.usage import record_call, safe_error
from app.services.provider_runtime.memory_budget import is_local_engine

_LOG = logging.getLogger("neo.embeddings")


class EmbeddingProvider(Protocol):
    provider_name: str
    model_name: str

    def embed(self, text: str) -> list[float]: ...


class MemoryEmbeddingProvider(Protocol):
    provider_name: str
    model_name: str
    provider_version: str
    dimension: int

    def embed(self, text: str) -> list[float]: ...

    def health(self) -> bool: ...


class EmbeddingValidationError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ValidatedMemoryEmbeddingProvider:
    """Provider-only validation boundary; it has no canonical or index access."""

    def __init__(
        self,
        provider: EmbeddingProvider,
        *,
        dimension: int,
        provider_version: str = "1",
        maximum_dimension: int = 65_536,
        cooldown_seconds: int = 0,
        clock=time.monotonic,
    ) -> None:
        if not 1 <= dimension <= maximum_dimension:
            raise ValueError("embedding_dimension_out_of_range")
        provider_name = str(getattr(provider, "provider_name", "")).strip()
        model_name = str(getattr(provider, "model_name", "")).strip()
        if not provider_name or len(provider_name) > 80:
            raise ValueError("embedding_provider_identity_invalid")
        if not model_name or len(model_name) > 160:
            raise ValueError("embedding_model_identity_invalid")
        if not provider_version.strip() or len(provider_version) > 80:
            raise ValueError("embedding_provider_version_invalid")
        self._provider = provider
        self.provider_name = provider_name
        self.model_name = model_name
        self.provider_version = provider_version
        self.dimension = dimension
        self.maximum_dimension = maximum_dimension
        self.cooldown_seconds = max(0, cooldown_seconds)
        self.clock = clock
        self.cooldown_until = 0.0
        self.consecutive_failures = 0

    def embed(self, text: str) -> list[float]:
        if not text.strip() or len(text) > 12_000:
            raise EmbeddingValidationError("embedding_invalid_input")
        if self.clock() < self.cooldown_until:
            raise EmbeddingValidationError("embedding_unavailable")
        try:
            raw = self._provider.embed(text)
        except (TimeoutError, requests.Timeout) as exc:
            self._record_failure()
            raise EmbeddingValidationError("embedding_timeout") from exc
        except Exception as exc:
            self._record_failure()
            raise EmbeddingValidationError("embedding_unavailable") from exc
        if not isinstance(raw, list) or not raw:
            self._record_failure()
            raise EmbeddingValidationError("embedding_invalid_response")
        try:
            vector = [float(value) for value in raw]
        except (TypeError, ValueError) as exc:
            self._record_failure()
            raise EmbeddingValidationError("embedding_invalid_response") from exc
        if len(vector) != self.dimension:
            self._record_failure()
            raise EmbeddingValidationError("embedding_dimension_mismatch")
        if len(vector) > self.maximum_dimension or any(
            not math.isfinite(value) for value in vector
        ):
            self._record_failure()
            raise EmbeddingValidationError("embedding_invalid_response")
        self.consecutive_failures = 0
        self.cooldown_until = 0
        return vector

    def health(self) -> bool:
        if self.clock() < self.cooldown_until:
            return False
        health = getattr(self._provider, "health", None)
        if health is None:
            return True
        try:
            result = health()
            if isinstance(result, bool):
                return result
            structured = getattr(result, "healthy", None)
            return structured if isinstance(structured, bool) else False
        except Exception:
            return False

    def _record_failure(self) -> None:
        self.consecutive_failures += 1
        self.cooldown_until = self.clock() + self.cooldown_seconds


def route_embedder(
    *, timeout: float | None = None, recorded: bool = True
) -> EmbeddingProvider | None:
    """The provider for Neo's embedding route, read from the registry once.

    Only engines on this machine embed: what is embedded is memories, image captions and
    pages being researched. A route pointed at a hosted provider has no embedder.
    ``recorded`` calls appear in the route's usage.
    """

    service = LLMRegistryService(initialize=False)
    route = service.resolve("embedding")
    provider = service.get_provider(route["provider_id"])
    model = service.get_model(route["model_id"])
    if not provider or not model or not provider["enabled"] or not model["enabled"]:
        return None
    traits = engine_traits(provider)
    if not traits.local:
        return None
    timeout = timeout or get_settings().embedding_timeout_seconds
    if traits.managed:
        from app.services.native_runtime.embeddings import NativeEmbeddingProvider

        inner: EmbeddingProvider = NativeEmbeddingProvider(model["model_name"], timeout=timeout)
    else:
        inner = OllamaEmbeddingProvider(
            model_name=model["model_name"], base_url=provider["base_url"], timeout=timeout
        )
    return _RecordedEmbedder(inner, provider, model) if recorded else inner


def configured_embedder() -> EmbeddingProvider | None:
    """The embedding provider on Neo's configured embedding route, or None if unusable.

    Callers that only want "whatever Neo embeds with" go through this rather than naming a
    provider class, so repointing the embedding route is all it takes to change it.
    """
    try:
        provider = route_embedder()
        return provider if provider is not None and provider.health() else None
    except Exception:
        return None


def memory_embedder(
    settings: Settings, *, timeout: float
) -> ValidatedMemoryEmbeddingProvider | None:
    """What memories are embedded with, or None when memory embeddings are turned off.

    Neo's own engine when the embedding route is on it, identified by the model file's
    fingerprint. Otherwise the Ollama model named in the memory settings, as before, so
    vectors already stored with it stay valid.
    """

    if settings.memory_embedding_provider != "ollama":
        return None
    raw: EmbeddingProvider | None = None
    try:
        # Not recorded: this runs while the turn's own transaction is open.
        raw = route_embedder(timeout=timeout, recorded=False)
    except Exception:  # noqa: BLE001 - no registry or no route: the memory settings decide
        raw = None
    if raw is None or not engine_traits(raw.provider_name).managed:
        if not is_local_engine(settings.ollama_url) or passed_on_by_ollama(
            settings.memory_embedding_model
        ):
            return None  # a model on another computer gets no memories; words find them too
        raw = OllamaEmbeddingProvider(
            model_name=settings.memory_embedding_model,
            base_url=settings.ollama_url,
            timeout=timeout,
        )
    return validated(raw, settings)


def validated(provider: EmbeddingProvider, settings: Settings) -> ValidatedMemoryEmbeddingProvider:
    """``provider`` with the identity its vectors are stored under."""

    return ValidatedMemoryEmbeddingProvider(
        provider,
        dimension=getattr(provider, "dimension", None) or settings.memory_embedding_dimension,
        provider_version=getattr(provider, "provider_version", None)
        or settings.memory_embedding_version,
        cooldown_seconds=settings.memory_provider_cooldown_seconds,
    )


class _RecordedEmbedder:
    """An embedder whose calls appear in the embedding route's usage record."""

    def __init__(
        self, inner: EmbeddingProvider, provider: dict[str, Any], model: dict[str, Any]
    ) -> None:
        self._inner, self._provider, self._model = inner, provider, model
        self.provider_name, self.model_name = inner.provider_name, inner.model_name
        self.provider_version = getattr(inner, "provider_version", None)
        self.dimension = getattr(inner, "dimension", None)

    def health(self) -> bool:
        return bool(self._inner.health())

    def embed(self, text: str) -> list[float]:
        started = time.perf_counter()
        error: str | None = None
        try:
            return self._inner.embed(text)
        except Exception as exc:
            error = safe_error(exc, self._provider)
            raise
        finally:
            try:
                record_call(
                    route_name="embedding",
                    provider_id=self._provider["id"],
                    model_id=self._model["id"],
                    status="failed" if error else "success",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    error=error,
                )
            except Exception:  # noqa: BLE001 - the vector is good without its usage row
                _LOG.debug("embedding_usage_not_recorded", exc_info=True)


def _tagged(name: str) -> str:
    """An Ollama model name with the tag it implies."""

    return name if ":" in name else f"{name}:latest"


class OllamaEmbeddingProvider:
    provider_name = "ollama"

    def __init__(
        self,
        model_name: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        settings = get_settings()
        self.model_name = model_name or settings.embedding_model
        self.base_url = (base_url or settings.ollama_url).rstrip("/")
        self.timeout = timeout or settings.embedding_timeout_seconds

    def embed(self, text: str) -> list[float]:
        response = requests.post(
            f"{self.base_url}/api/embeddings",
            json={
                "model": self.model_name,
                "prompt": text,
                # The chat client's keep-alive, not Ollama's 5-minute default:
                # every turn embeds its prompt for recall, so an evicted
                # embedding model made the first message after a pause pay
                # its load.
                "keep_alive": get_settings().ollama_keep_alive,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        embedding = response.json().get("embedding")
        if not isinstance(embedding, list) or not embedding:
            raise RuntimeError("Ollama embedding response did not include a vector.")
        return [float(value) for value in embedding]

    def health(self) -> bool:
        """Check the configured Ollama endpoint and exact model without exposing its response."""
        try:
            response = requests.get(
                f"{self.base_url}/api/tags",
                timeout=min(float(self.timeout), 5.0),
            )
            if not response.ok:
                return False
            payload = response.json()
            models = payload.get("models") if isinstance(payload, dict) else None
            if not isinstance(models, list):
                return False
            names = {
                _tagged(str(item.get("name") or item.get("model") or "").strip())
                for item in models
                if isinstance(item, dict)
            }
            return _tagged(self.model_name) in names
        except (TypeError, ValueError, requests.RequestException):
            return False
