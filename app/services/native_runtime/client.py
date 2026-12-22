"""The model client for Neo's built-in engine: the OpenAI-compatible client, bound to an
instance Neo supervises.

Each call first gets an instance of the model from the memory manager
(``residency.acquire``), then talks to it on its loopback port with its per-launch key,
over a session that ignores proxy settings: the key never leaves this machine, whatever
the environment says. The instance counts as in use until the call ends, so nothing
stops a model that is answering.

The wire format is llama.cpp's: ``cache_prompt`` keeps the prompt cache warm between
turns, a low-effort turn turns the template's reasoning off, and the ``timings`` it
returns (cached and evaluated prompt tokens, prefill and decode time) become Neo's
metrics. The first call after a launch also reports the launch as load time.
"""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any

import requests

from app.services import stoppable_http
from app.services.llm import (
    GenerationCancelled,
    LLMChatResult,
    LLMMessage,
    OpenAICompatibleClient,
    before_a_question,
)
from app.services.llm_registry.engines import NATIVE_ENGINE_KEY
from app.services.native_runtime import residency, saved_prompt
from app.services.native_runtime.supervisor import EngineError, Instance

DEFAULT_NEEDED_CONTEXT = 8192
_OVERFLOW = re.compile(r"request \((\d+) tokens\) exceeds the available context size")


def _loopback_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False  # never a proxy, never a .netrc: loopback only
    return session


_SESSION_LOCAL = _loopback_session()


#: What a model that cannot leave out its reasoning may spend on it before an answer that
#: was asked for without any: in words, and in JSON. Never nothing. With none, GPT-OSS 20B
#: found 2 of 10 facts to remember and LFM2.5 8B made up 5; with 64 tokens both found all
#: 10, and more only took longer.
SHORT_REASONING_TOKENS = 256
STRUCTURED_REASONING_TOKENS = 64


def thinking_off(
    entry: dict[str, Any], output_tokens: int, *, structured: bool = False
) -> dict[str, Any]:
    """Request fields that ask for an answer of ``output_tokens`` without reasoning first.

    Templates that can leave reasoning out read ``enable_thinking``; the rest ignore it.
    A few models always reason, and would spend a short answer's whole budget on it, so
    the engine ends their reasoning after a little.
    """

    budget = STRUCTURED_REASONING_TOKENS if structured else SHORT_REASONING_TOKENS
    always = (entry.get("capabilities") or {}).get("thinking") == "always"
    return {
        "max_tokens": output_tokens + (budget if always else 0),
        "chat_template_kwargs": {"enable_thinking": False},
        "thinking_budget_tokens": budget,
    }


def _as_provider_error(exc: EngineError) -> Exception:
    """An engine failure in the shape the runtime's error categories understand."""

    from app.services.llm_registry.providers import ProviderConfigurationError

    if exc.category in {"not_installed", "unverified", "model_missing"}:
        return ProviderConfigurationError(str(exc))
    if exc.category == "memory":
        from app.services.provider_runtime.errors import OutOfMemoryError

        return OutOfMemoryError(str(exc))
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
        #: The model's store entry and whether this call's answer has to fit a schema.
        self._model_entry: dict[str, Any] = {}
        self._structured = False
        self._send: Callable[..., requests.Response] = _SESSION_LOCAL.post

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
        self._model_entry = entry
        return entry

    @contextmanager
    def _running(self, should_stop: Callable[[], bool] | None = None) -> Iterator[Instance]:
        """The model's instance, in use for as long as the block runs."""

        from app.services.provider_runtime.scheduler import Preempted, current_token

        entry = self._entry()
        # Set while background work runs: it uses what is loaded and never makes others
        # wait for a reload (``residency``), and gives up the moment it is pre-empted.
        token = current_token.get()

        def stopped() -> bool:
            return bool(
                (should_stop is not None and should_stop())
                or (token is not None and token.cancelled)
            )

        try:
            instance = residency.acquire(
                entry, int(self.num_ctx or DEFAULT_NEEDED_CONTEXT),
                embeddings=entry.get("kind") == "embedding", background=token is not None,
                should_stop=stopped,
            )
        except residency.Interrupted as exc:
            if should_stop is not None and should_stop():
                raise GenerationCancelled("the model call was cancelled") from None
            raise Preempted(str(exc)) from None
        except EngineError as exc:
            raise _as_provider_error(exc) from exc
        try:
            self.base_url, self.api_key = instance.base_url, instance.key
            yield instance
        except (GenerationCancelled, GeneratorExit, Preempted):
            raise
        except Exception:
            residency.note_crash(entry, instance)
            raise
        finally:
            residency.release(instance)

    def _load_ms(self, instance: Instance) -> int | None:
        """The launch time, reported once: by the first call the instance serves."""

        if instance.load_reported or instance.ready_seconds is None:
            return None
        instance.load_reported = True
        return int(instance.ready_seconds * 1000)

    # -- transport --------------------------------------------------------------------

    def _http_post(self, url: str, **kwargs: Any) -> requests.Response:
        return self._send(url, **kwargs)

    def _http_get(self, url: str, **kwargs: Any) -> requests.Response:
        return _SESSION_LOCAL.get(url, **kwargs)

    @contextmanager
    def _call(self, should_stop: Callable[[], bool] | None) -> Iterator[int | None]:
        """One request to the model's instance; yields the launch time it has to report.

        Stopping ends it at any moment: while the instance starts, while it reads the
        prompt and while it answers, streamed or not. So does a message someone sends,
        when this is background work.
        """

        from app.services.provider_runtime.scheduler import current_token

        token = current_token.get()

        def check() -> None:
            if should_stop is not None and should_stop():
                raise GenerationCancelled("the model call was cancelled")
            if token is not None:
                token.raise_if_cancelled()

        def stopped() -> bool:
            return bool(
                (should_stop is not None and should_stop())
                or (token is not None and token.cancelled)
            )

        check()
        with (
            self._running(should_stop) as instance,
            # Its own connection, so stopping can never close one that another call has
            # since taken from the shared pool.
            stoppable_http.mount(_loopback_session()) as session,
            stoppable_http.watching(
                stopped if should_stop is not None or token is not None else None
            ) as watch,
        ):
            check()
            if watch is not None:
                self._send = partial(stoppable_http.send, session, watch=watch)
            try:
                yield self._load_ms(instance)
            except (GenerationCancelled, GeneratorExit):
                raise
            except Exception:
                check()  # the watch closed the connection under the read
                raise
            finally:
                self._send = _SESSION_LOCAL.post

    def _payload(self, messages, temperature, num_predict, stream, tools=None) -> dict[str, Any]:
        payload = super()._payload(messages, temperature, num_predict, stream, tools)
        # What the model's publisher recommends, where Neo does not choose per task.
        sampling = self._model_entry.get("sampling") or {}
        payload = {**sampling, **payload, "cache_prompt": True}
        if self.disable_thinking:
            payload.update(
                thinking_off(
                    self._model_entry, payload["max_tokens"], structured=self._structured
                )
            )
        return payload

    # -- calls ------------------------------------------------------------------------

    def is_available(self) -> bool:
        try:
            self._entry()
        except Exception:  # noqa: BLE001
            return False
        from app.services.native_runtime.service import engine_state

        return engine_state() == "ready"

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
        self._structured = bool(json_schema or tools)
        for attempt in range(2):
            try:
                with self._call(should_stop) as load_ms:
                    result = super().chat_with_metadata(
                        messages, temperature, num_predict, tools, json_schema, should_stop
                    )
                break
            except requests.HTTPError as exc:
                if attempt or not self._needs_larger_context(exc, num_predict):
                    raise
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
        started = self._structured = False
        for attempt in range(2):
            try:
                with self._call(should_stop) as load_ms:
                    for event in super().chat_stream(
                        messages, temperature, num_predict, should_stop
                    ):
                        started = True
                        if event.get("type") == "done" and load_ms is not None:
                            event = {**event, "load_ms": load_ms}
                        yield event
                return
            except requests.HTTPError as exc:
                if started or attempt or not self._needs_larger_context(exc, num_predict):
                    raise

    def _needs_larger_context(self, exc: Exception, num_predict: int | None) -> bool:
        """Whether to ask again with room for the prompt length the engine counted.

        Neo sizes a context from the text's length, which falls short for scripts that
        take more tokens per character. The engine's refusal names the real number.
        """

        match = _OVERFLOW.search(str(exc))
        if match is None:
            return False
        prompt, trained = int(match.group(1)), int(self._entry().get("context_length") or 0)
        if trained and prompt >= trained:
            return False
        self.num_ctx = prompt + (num_predict or self.num_predict)
        return True

    def load(self) -> dict[str, Any]:
        """Start the model's instance without a prompt (warm-up of the weights only)."""

        with self._running() as instance:
            return {
                "load_ms": self._load_ms(instance) or 0, "context_length": instance.config.ctx
            }

    def _start_of(self, instance: Instance, body: dict[str, Any]) -> list[int] | None:
        """The tokens every conversation with ``body``'s instructions starts with.

        What two different questions have in common, less the last token, which a question
        starting with a line break could change. None when the engine does not say.
        """

        def ask(path: str, sent: dict[str, Any]) -> dict[str, Any]:
            reply = _SESSION_LOCAL.post(
                f"http://127.0.0.1:{instance.port}{path}", json=sent, timeout=20,
                headers={"Authorization": f"Bearer {instance.key}"},
            )
            reply.raise_for_status()
            return reply.json()

        try:
            read = []
            for question in ("Hello", "7"):
                asked = [*body["messages"][:-1], {"role": "user", "content": question}]
                text = ask("/apply-template", {**body, "messages": asked})["prompt"]
                read.append(ask("/tokenize", {
                    "content": text, "add_special": True, "parse_special": True})["tokens"])
        except (requests.RequestException, KeyError, TypeError, ValueError):
            return None
        same = 0
        for one, other in zip(*read, strict=False):
            if one != other:
                break
            same += 1
        return read[0][: same - 1] if same > 1 else None

    def prime(self, messages: list[LLMMessage], *, cancel: Any = None,
              timeout: float | None = None, keep: bool = False) -> dict[str, Any]:
        """Evaluate ``messages`` into the prompt cache and discard the one-token reply.

        ``keep`` also saves what was read for the engine's next launch (``saved_prompt``):
        only for a new chat's instructions, with nothing about the user in them.

        ``cancel`` is a ``scheduler.CancelToken``: shutting its socket down stops the
        evaluation mid-prompt (measured on the pinned build: the engine is free again
        within half a second). Raises ``Preempted`` then.
        """

        from app.services.provider_runtime.scheduler import Preempted

        sock = None
        with self._running() as instance:
            asked = before_a_question(messages)
            body = {**self._payload(asked, 0.0, 1, stream=False), "max_tokens": 1}
            path, start = "/v1/chat/completions", None
            if keep and asked is not messages and saved_prompt.enabled(instance.config):
                start = self._start_of(instance, body)
            if start:
                # Exactly the shared start: a model with recurrent layers cannot go back
                # from a stand-in question to what came before it.
                path, body = "/completion", {
                    "prompt": start, "n_predict": 0, "cache_prompt": True}
            load_ms = self._load_ms(instance)
            connection = http.client.HTTPConnection("127.0.0.1", instance.port,
                                                    timeout=timeout or self.timeout)
            try:
                connection.connect()
                sock = connection.sock
                if cancel is not None:
                    cancel.attach(sock)
                    cancel.raise_if_cancelled()
                connection.request(
                    "POST", path, body=json.dumps(body).encode("utf-8"),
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
            if start and not (cancel is not None and cancel.cancelled):
                saved_prompt.keep(instance, start)
        if cancel is not None and cancel.cancelled:
            raise Preempted("prompt preparation was preempted")
        from app.services.llm import _timing_metrics

        usage = payload.get("usage") or {}
        if start:
            usage = {"prompt_tokens": len(start), "completion_tokens": 0}
        return {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            **({"load_ms": load_ms} if load_ms is not None else {}),
            **_timing_metrics(payload.get("timings")),
        }
