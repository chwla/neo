"""The model client for Neo's built-in engine: the OpenAI-compatible client, bound to an
instance Neo supervises.

Each call first makes sure an instance of the model is running (``residency.acquire``),
then talks to it on its loopback port with its per-launch key, over a session that
ignores proxy settings: the key never leaves this machine, whatever the environment
says. A call holds a lease on the instance, so the idle stop never ends a model that
is answering.

The wire format is llama.cpp's: ``cache_prompt`` keeps the prompt cache warm between
turns, a low-effort turn turns the template's reasoning off, and the ``timings`` it
returns (cached and evaluated prompt tokens, prefill and decode time) become Neo's
metrics. The first call after a launch also reports the launch as load time.
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Callable, Iterator
from typing import Any

import requests

from app.services.llm import LLMChatResult, LLMMessage, OpenAICompatibleClient
from app.services.llm_registry.engines import NATIVE_ENGINE_KEY
from app.services.native_runtime import residency
from app.services.native_runtime.supervisor import EngineError, Instance, supervisor

DEFAULT_NEEDED_CONTEXT = 8192
_SESSION_LOCAL = requests.Session()
_SESSION_LOCAL.trust_env = False  # never a proxy, never a .netrc: loopback only


class NativeModelMissing(RuntimeError):
    pass


def _as_provider_error(exc: EngineError) -> Exception:
    """An engine failure in the shape the runtime's error categories understand."""

    from app.services.llm_registry.providers import ProviderConfigurationError

    if exc.category in {"not_installed", "unverified", "model_missing"}:
        return ProviderConfigurationError(str(exc))
    if exc.category == "timeout":
        return TimeoutError(str(exc))
    return requests.ConnectionError(str(exc))


class NativeClient(OpenAICompatibleClient):
    provider_name = "native"

    def __init__(
        self,
        model: str,
        *,
        timeout: int,
        num_predict: int,
        num_ctx: int | None = None,
        disable_thinking: bool = False,
    ) -> None:
        super().__init__(model=model, base_url=NATIVE_ENGINE_KEY, timeout=timeout,
                         num_predict=num_predict, api_key=None)
        self.num_ctx = num_ctx
        self.disable_thinking = disable_thinking
        self._instance: Instance | None = None

    # -- binding to an instance -----------------------------------------------------

    def _entry(self) -> dict[str, Any]:
        from app.services.llm_registry.providers import ProviderConfigurationError
        from app.services.local_models import store

        entry = store.get(self.model)
        if entry is None:
            raise ProviderConfigurationError(
                f"The model {self.model} is not in Neo's model store; import it again."
            )
        ok, why = store.check_files(entry)
        if not ok:
            raise ProviderConfigurationError(f"The model {self.model} cannot be used: {why}.")
        return entry

    def _bind(self) -> Instance:
        entry = self._entry()
        needed = int(self.num_ctx or DEFAULT_NEEDED_CONTEXT)
        try:
            instance = residency.acquire(entry, needed, embeddings=entry.get("kind") == "embedding")
        except EngineError as exc:
            raise _as_provider_error(exc) from exc
        self._instance = instance
        self.base_url = instance.base_url
        self.api_key = instance.key
        return instance

    def _load_ms(self, instance: Instance) -> int | None:
        """The launch time, reported once: by the first call the instance serves."""

        if instance.load_reported or instance.ready_seconds is None:
            return None
        instance.load_reported = True
        return int(instance.ready_seconds * 1000)

    # -- transport --------------------------------------------------------------------

    def _http_post(self, url: str, **kwargs: Any) -> requests.Response:
        return _SESSION_LOCAL.post(url, **kwargs)

    def _http_get(self, url: str, **kwargs: Any) -> requests.Response:
        return _SESSION_LOCAL.get(url, **kwargs)

    def _post_stream(self, body: dict[str, Any]) -> requests.Response:
        return self._checked(
            _SESSION_LOCAL.post(
                f"{self.base_url}/chat/completions", headers=self.headers, json=body,
                stream=True, timeout=self.timeout, allow_redirects=False,
            )
        )

    def _payload(self, messages, temperature, num_predict, stream, tools=None) -> dict[str, Any]:
        payload = super()._payload(messages, temperature, num_predict, stream, tools)
        payload["cache_prompt"] = True
        if self.disable_thinking:
            # Read by templates that can reason (Qwen 3, DeepSeek-R1 distills...); ignored
            # by the rest. Measured on the pinned build in neo-tests' P0 spike.
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        return payload

    # -- calls ------------------------------------------------------------------------

    def is_available(self) -> bool:
        try:
            self._entry()
        except Exception:  # noqa: BLE001
            return False
        from app.services.native_runtime.installer import active_runtime

        runtime = active_runtime()
        return runtime is not None and (runtime.verified or not runtime.install_id)

    def model_is_installed(self) -> bool:
        try:
            self._entry()
            return True
        except Exception:  # noqa: BLE001
            return False

    def supports_vision(self) -> bool:
        try:
            return bool(self._entry().get("mmproj"))
        except Exception:  # noqa: BLE001
            return False

    def chat_with_metadata(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> LLMChatResult:
        instance = self._bind()
        with supervisor().lease(instance):
            load_ms = self._load_ms(instance)
            result = super().chat_with_metadata(
                messages, temperature, num_predict, tools, json_schema, should_stop
            )
        if load_ms is not None:
            result.load_ms = load_ms
        return result

    def chat_stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[dict[str, Any]]:
        instance = self._bind()
        with supervisor().lease(instance):
            load_ms = self._load_ms(instance)
            for event in super().chat_stream(messages, temperature, num_predict, should_stop):
                if event.get("type") == "done" and load_ms is not None:
                    event = {**event, "load_ms": load_ms}
                yield event

    def load(self) -> dict[str, Any]:
        """Start the model's instance without a prompt (warm-up of the weights only)."""

        instance = self._bind()
        return {"load_ms": self._load_ms(instance) or 0, "context_length": instance.config.ctx}

    def prime(self, messages: list[LLMMessage], *, cancel: Any = None,
              timeout: float | None = None) -> dict[str, Any]:
        """Evaluate ``messages`` into the prompt cache and discard the one-token reply.

        ``cancel`` is a ``scheduler.CancelToken``: shutting its socket down stops the
        evaluation mid-prompt (measured on the pinned build: the engine is free again
        within half a second). Raises ``Preempted`` then.
        """

        from app.services.provider_runtime.scheduler import Preempted

        instance = self._bind()
        body = self._payload(messages, 0.0, 1, stream=False)
        connection = http.client.HTTPConnection("127.0.0.1", instance.port,
                                                timeout=timeout or self.timeout)
        sock = None
        with supervisor().lease(instance):
            load_ms = self._load_ms(instance)
            try:
                connection.connect()
                sock = connection.sock
                if cancel is not None:
                    cancel.attach(sock)
                    cancel.raise_if_cancelled()
                connection.request(
                    "POST", "/v1/chat/completions", body=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json",
                             "Authorization": f"Bearer {instance.key}"},
                )
                response = connection.getresponse()
                payload = json.loads(response.read(1_000_000) or b"{}")
                if response.status >= 400:
                    raise requests.HTTPError(f"prime failed with status {response.status}")
            except (OSError, http.client.HTTPException, ValueError) as exc:
                if cancel is not None and cancel.cancelled:
                    raise Preempted("prompt preparation was preempted") from None
                raise requests.ConnectionError(str(exc)) from None
            finally:
                if cancel is not None and sock is not None:
                    cancel.detach(sock)
                connection.close()
        if cancel is not None and cancel.cancelled:
            raise Preempted("prompt preparation was preempted")
        from app.services.llm import _timing_metrics

        usage = payload.get("usage") or {}
        return {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            **({"load_ms": load_ms} if load_ms is not None else {}),
            **_timing_metrics(payload.get("timings")),
        }
