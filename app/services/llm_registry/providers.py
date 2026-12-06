from __future__ import annotations

from app.services.llm import (
    BaseLLMClient,
    LLMChatResult,
    OllamaClient,
    OpenAICompatibleClient,
    call_label,
)
from app.services.llm_registry import key_policy
from app.services.llm_registry.engines import engine_traits


class ProviderConfigurationError(RuntimeError):
    pass


class DisabledClient(BaseLLMClient):
    def __init__(self, model: str, message: str = "LLM provider is disabled.") -> None:
        self.model = model
        self.message = message

    def is_available(self) -> bool:
        return False

    def model_is_installed(self) -> bool:
        return False

    def chat_with_metadata(self, *_args, **_kwargs):
        raise ProviderConfigurationError(self.message)

    def chat_stream(self, *_args, **_kwargs):
        raise ProviderConfigurationError(self.message)


class MockClient(BaseLLMClient):
    def __init__(self, model: str) -> None:
        self.model = model

    def is_available(self) -> bool:
        return True

    def model_is_installed(self) -> bool:
        return True

    def chat_with_metadata(self, messages, temperature=0.4, num_predict=None, **_kwargs):
        content = messages[-1].content if messages else "mock"
        return LLMChatResult(
            content=f"Mock: {content}",
            source_label=call_label(messages),
            total_tokens=0,
            duration_ms=0,
        )

    def chat_stream(self, messages, temperature=0.4, num_predict=None):
        result = self.chat_with_metadata(messages, temperature, num_predict)
        yield {"type": "chunk", "content": result.content}
        yield {"type": "done", "total_tokens": 0, "duration_ms": 0}


def build_client(
    provider: dict,
    model: dict,
    *,
    timeout=None,
    num_predict=None,
    num_ctx=None,
    disable_thinking=False,
):
    if not provider.get("enabled") or not model.get("enabled"):
        return DisabledClient(model.get("model_name") or "disabled")
    provider_type = provider["provider_type"]
    if provider_type == "disabled":
        return DisabledClient(model.get("model_name") or "disabled")
    if provider_type == "mock":
        return MockClient(model["model_name"])
    if engine_traits(provider).managed:
        # Neo's own engine: no endpoint or key to configure; the instance is started on
        # demand and its context is fixed per instance (``num_ctx`` is what is needed).
        from app.core.config import get_settings
        from app.services.native_runtime.client import NativeClient

        return NativeClient(
            model["model_name"],
            timeout=timeout or provider["timeout_seconds"],
            num_predict=num_predict or model.get("max_output_tokens") or 160,
            num_ctx=num_ctx,
            disable_thinking=disable_thinking,
        ) if get_settings().native_runtime_enabled else DisabledClient(model["model_name"])
    base_url = provider.get("base_url")
    if not base_url:
        raise ProviderConfigurationError("LLM provider has no configured base URL.")
    common = {
        "model": model["model_name"],
        "base_url": base_url,
        "timeout": timeout or provider["timeout_seconds"],
        "num_predict": num_predict or model.get("max_output_tokens") or 160,
    }
    if provider_type == "ollama":
        # Only Ollama takes a context size per request; the OpenAI-compatible API has no
        # equivalent option and infers the window from the model.
        from app.core.config import get_settings

        return OllamaClient(
            **common,
            num_ctx=num_ctx,
            keep_alive=get_settings().ollama_keep_alive,
            disable_thinking=disable_thinking,
        )
    if provider_type == "openai_compatible":
        key_ref = provider.get("api_key_ref")
        refused = key_policy.refusal(key_ref, str(provider.get("base_url") or ""))
        if refused:
            raise ProviderConfigurationError(f"Not using {key_ref}: {refused}.")
        api_key = key_policy.env_key(key_ref, str(provider.get("base_url") or ""))
        if key_ref and not api_key:
            raise ProviderConfigurationError(
                f"API key environment variable '{key_ref}' is not configured."
            )
        return OpenAICompatibleClient(**common, api_key=api_key)
    raise ProviderConfigurationError(f"Unsupported LLM provider type '{provider_type}'.")
