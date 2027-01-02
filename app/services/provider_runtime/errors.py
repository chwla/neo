from __future__ import annotations

import requests

from app.services.llm_registry.engines import engine_traits
from app.services.llm_registry.providers import ProviderConfigurationError
from app.services.provider_runtime import ollama_here
from app.services.provider_runtime.redaction import safe_text


class ContextTooLargeError(RuntimeError):
    """The request cannot fit in the model's context window.

    Carried as its own type so the caller can answer with the limit instead of
    reporting an internal failure: the user asked for something too big, which is a
    normal outcome rather than a bug in Neo.
    """


class OutOfMemoryError(RuntimeError):
    """A model on this computer does not fit in memory.

    Raised by Neo's own engine. The text is Neo's: it says how much is needed and what
    to do, so it is shown as it stands.
    """


class ProviderFailure(RuntimeError):
    """A provider request that failed, carrying only text that is safe to show.

    ``str(exc)`` is the sentence the user reads, so it never carries the provider
    exception, a host, a port, a URL, or a stack detail. The original text stays on
    ``detail`` for the logs, which is where an operator debugging the failure looks.
    """

    def __init__(
        self,
        message: str,
        *,
        category: str = "provider_error",
        detail: str = "",
        provider: str = "",
    ) -> None:
        super().__init__(message)
        self.category = category
        self.detail = detail
        self.provider = provider


#: Fixed labels keyed by provider *type*, never by the operator's own provider name or
#: its base URL: the label reaches the user, so it may only contain text Neo chose.
_PROVIDER_LABELS = {
    "ollama": "Ollama",
    "openai_compatible": "The model provider",
    "native": "Neo's built-in engine",
    "mock": "The mock provider",
    "disabled": "The model provider",
}
_DEFAULT_LABEL = "The model provider"
#: How to word "make it reachable again" for a provider the user runs themselves.
_RESTART_HINTS = {
    "ollama": "Check that Ollama is running, then try again.",
    "native": "Check the built-in engine in Settings, then try again.",
}
_DEFAULT_RESTART_HINT = "Check that it is reachable, then try again."
_NONE_HERE = "Set one up under Local Models, or add an online AI, then try again."

#: A connection that never reached the provider. ``requests`` wraps the urllib3 cause in
#: its own type, so match on both the type and the text the cause leaves behind.
_UNAVAILABLE_MARKERS = (
    "connection refused",
    "failed to establish a new connection",
    "max retries exceeded",
    "connection aborted",
    "connection reset",
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "no route to host",
    "network is unreachable",
)

#: Statuses that mean the provider answered and rejected the request as *wrong*,
#: rather than failing to serve it at all. Asking Ollama for a model it has not
#: pulled is a plain 404 (``model_missing`` below) -- which, as an ``HTTPError``,
#: used to fall through to "transient_network" and tell the user "Neo could not reach
#: Ollama. Check the connection", sending them after a connection that was never broken.
#: 429 is deliberately absent: rate limiting is decided before this.
_CONFIG_STATUSES = frozenset({400, 401, 403, 404, 405})


def _status_code(exc: Exception) -> int | None:
    """The HTTP status a provider answered with, if the failure carries one."""
    code = getattr(getattr(exc, "response", None), "status_code", None)
    return code if isinstance(code, int) else None


def _asked_ollama(exc: Exception) -> bool:
    url = str(getattr(getattr(exc, "response", None), "url", "") or "")
    return url.endswith(("/api/chat", "/api/generate"))


def provider_label(provider_type: str | None) -> str:
    return _PROVIDER_LABELS.get(str(provider_type or "").strip().lower(), _DEFAULT_LABEL)


class IncompleteResponse(Exception):
    """The provider's stream ended before its final frame: the reply was cut off."""


def classify(exc: Exception) -> str:
    if isinstance(exc, IncompleteResponse):
        return "incomplete_response"
    if isinstance(exc, OutOfMemoryError):
        return "out_of_memory"
    message = str(exc).lower()
    if isinstance(exc, ProviderConfigurationError) or any(
        key in message for key in ("api key", "auth", "unauthorized", "forbidden", "configured")
    ):
        return "auth_or_config"
    # "rate" alone also matches "generate", "moderate" and "separate", which are ordinary
    # words in a model's error text. Only a stated rate limit counts as one.
    if "rate limit" in message or "rate_limit" in message or "429" in message:
        return "rate_limited"
    if isinstance(exc, (TimeoutError, requests.Timeout)) or "timeout" in message:
        return "timeout"
    # Decided after rate limiting so a 429 stays a rate limit, and before the
    # transport buckets below so a served rejection is never read as one.
    # A request too long for the model's window is answered with a 400 by some servers
    # (llama.cpp, LM Studio). It is not a configuration problem: a smaller request works.
    if "context" in message and any(w in message for w in ("large", "length", "exceed", "window")):
        return "context_too_large"
    if _status_code(exc) == 404 and _asked_ollama(exc):
        return "model_missing"
    if _status_code(exc) in _CONFIG_STATUSES:
        return "auth_or_config"
    if "unsupported" in message or "capability" in message:
        return "unsupported_capability"
    if isinstance(exc, (ConnectionError, requests.ConnectionError)) or any(
        marker in message for marker in _UNAVAILABLE_MARKERS
    ):
        # Nothing was served: the provider is not answering at all. That is an
        # availability fact the user can act on, not an internal fault in Neo.
        return "provider_unavailable"
    if isinstance(exc, requests.RequestException):
        return "transient_network"
    return "provider_error"


def user_message(
    category: str | None, provider_type: str | None = None, address: str | None = None
) -> str:
    """The one sentence a failed provider request is allowed to show the user.

    ``address`` is where the provider was asked. It is never shown; it tells an Ollama that
    does not answer from one that was never installed."""

    label = provider_label(provider_type)
    key = str(provider_type or "").strip().lower()
    if category == "provider_unavailable":
        traits = engine_traits(key)
        if traits.local and not traits.managed and address and ollama_here.missing(address):
            return f"{ollama_here.NOT_FOUND} {_NONE_HERE}"
        return f"{label} is unavailable. {_RESTART_HINTS.get(key, _DEFAULT_RESTART_HINT)}"
    if category == "timeout":
        return (
            f"{label} did not respond in time. It may still be loading the model, "
            "try again in a moment."
        )
    if category == "transient_network":
        return f"Neo could not reach {label}. Check the connection, then try again."
    if category == "rate_limited":
        return f"{label} is rate limiting requests right now. Wait a moment, then try again."
    if category == "auth_or_config":
        return f"{label} is not set up correctly. Check the model settings, then try again."
    if category == "model_missing":
        return f"{label} does not have this model. Download it, or choose another model."
    if category == "unsupported_capability":
        return f"{label} does not support this request. Choose a different model."
    if category == "out_of_memory":
        return (
            "There is not enough free memory to run this model. Close some apps, or choose "
            "a smaller model."
        )
    if category == "incomplete_response":
        return f"{label} stopped before finishing the reply. What arrived is kept; try again."
    return f"{label} could not finish this response. Try again."


def safe_error(exc: Exception) -> tuple[str, str, dict]:
    """Classify, and return the detailed text for the audit row and the logs.

    The second element is a debugging detail, not a user-facing one: it still names the
    provider's own error. Use :func:`user_message` for anything a person will read.
    """

    message, summary = safe_text(exc, 800)
    return classify(exc), message, summary
