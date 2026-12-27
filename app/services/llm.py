from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Protocol

import requests
from pydantic import BaseModel, Field, model_validator

from app.core.config import get_settings
from app.services import stoppable_http
from app.services.disclosure.labels import Label, join

_registry_lock = RLock()


class LLMMessage(BaseModel):
    """One transcript turn.

    ``tool_calls`` carries an assistant turn that asked for tools;
    ``tool_call_id``/``name`` carry the matching ``role="tool"`` result. Both stay
    optional so every existing two-field call site keeps working untouched, and
    provider serialisation drops them when unset -- a provider that is sent
    ``"tool_calls": null`` rejects the request.

    ``images`` carries what the turn shows the model. Each entry is base64 image
    data, with or without a ``data:`` prefix; the two providers disagree about
    which they want, so both forms are accepted here and each serialiser emits
    the one its provider expects.
    """

    role: str
    content: str
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    name: str | None = None
    images: list[str] | None = None
    # Server-side provenance for the exact message sent to the model. Provider
    # serializers intentionally omit this field; it governs later tool egress.
    source_label: Label = Field(default_factory=lambda: Label.unknown("unlabelled_llm_message"))


def before_a_question(messages: list[LLMMessage]) -> list[LLMMessage]:
    """``messages`` as a model can read them ahead when nobody has asked anything yet.

    A new chat's next prompt starts with the system prompt, and that start is all there is
    to read ahead. Several models' chat templates refuse a conversation without a user
    message (Qwen's: "No user query found in messages"), so nothing was read at all. The
    stand-in question comes after everything the real prompt shares with this one.
    """

    if not messages or any(message.role == "user" for message in messages):
        return messages
    return [*messages, LLMMessage(role="user", content=".")]


def call_label(messages: list[LLMMessage]) -> Label:
    """Provenance of exactly the messages passed to one model invocation."""

    return join(*(message.source_label for message in messages))


class LLMChatResult(BaseModel):
    content: str
    source_label: Label = Field(default_factory=lambda: Label.unknown("unlabelled_model_result"))
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    thinking: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    duration_ms: int | None = None
    route_name: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    provider_name: str | None = None
    model_name: str | None = None
    fallback_used: bool = False
    #: The hosted model that answered because the first choice could not, where someone
    #: allowed that: "model (provider)".
    cloud: str | None = None
    provider_request_id: str | None = None
    finish_reason: str | None = None
    #: Where the provider reports them: time spent loading the model for this
    #: request (non-zero means a cold start or a reload), evaluating the prompt,
    #: and generating. They separate "the model is slow" from "the model was
    #: reloaded" and from "the prompt was long", which total time cannot.
    load_ms: int | None = None
    prefill_ms: int | None = None
    decode_ms: int | None = None
    #: Prompt tokens served from the engine's prompt cache, and those evaluated anew,
    #: where the engine reports them (llama.cpp's ``timings``).
    cached_tokens: int | None = None
    prefill_tokens: int | None = None


class ChatTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant|system)$")
    content: str
    source_label: Label = Field(default_factory=lambda: Label.unknown("unlabelled_chat_turn"))


class LLMClient(Protocol):
    model: str

    def is_available(self) -> bool: ...
    def model_is_installed(self) -> bool: ...
    def chat(self, messages: list[LLMMessage], temperature: float = 0.4) -> str: ...
    def chat_with_metadata(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMChatResult: ...
    def chat_stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
    ) -> Iterator[dict[str, Any]]: ...
    def clean_response(self, content: str) -> str: ...
    def extract_thinking(self, content: str) -> str | None: ...


class ProviderUsagePersistenceError(RuntimeError):
    """Neo could not persist provider usage after a model operation."""


class LLMConfig(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$")
    name: str = Field(min_length=1, max_length=120)
    provider: Literal["ollama", "openai_compatible", "native"]
    model: str = Field(min_length=1, max_length=240)
    base_url: str = Field(min_length=1, max_length=500)
    api_key_env: str | None = Field(default=None, max_length=120)
    api_key: str | None = Field(default=None, max_length=1000)
    enabled: bool = True
    timeout_seconds: int = Field(default=240, ge=1, le=3600)
    num_predict: int = Field(default=160, ge=1, le=32768)

    @model_validator(mode="after")
    def normalize_url(self) -> LLMConfig:
        self.base_url = self.base_url.rstrip("/")
        return self

    def resolved_api_key(self) -> str | None:
        # A key from the server's environment only goes where key_policy allows;
        # a key the user typed into this configuration is theirs to send anywhere.
        from app.services.llm_registry import key_policy

        environment_key = key_policy.env_key(self.api_key_env, self.base_url)
        return environment_key or self.api_key

    def public_dict(self) -> dict[str, Any]:
        data = self.model_dump(exclude={"api_key"})
        data["has_api_key"] = bool(self.resolved_api_key())
        return data


def _tool_call_id(index: int, raw: dict[str, Any]) -> str:
    """Ollama omits tool-call ids, so one is synthesised to keep results correlatable."""

    return str(raw.get("id") or f"call_{index}")


def _decode_arguments(value: Any) -> dict[str, Any] | None:
    """OpenAI sends arguments as a JSON *string*; Ollama sends an object."""

    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return None
        return decoded if isinstance(decoded, dict) else None
    return {} if value is None else None


def normalize_tool_calls(raw_calls: Any) -> list[dict[str, Any]]:
    """Flatten either provider's tool-call shape into ``{id, name, arguments}``."""

    calls: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_calls or []):
        if not isinstance(raw, dict):
            continue
        function = raw.get("function") if isinstance(raw.get("function"), dict) else raw
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        calls.append(
            {
                "id": _tool_call_id(index, raw),
                "name": name,
                "arguments": _decode_arguments(function.get("arguments")),
            }
        )
    return calls


#: Base64 opens with a stable prefix per container format, so the media type can
#: be read off the encoded string without decoding it or carrying it separately.
_B64_MAGIC = (
    ("iVBORw0KGgo", "image/png"),
    ("/9j/", "image/jpeg"),
    ("R0lGOD", "image/gif"),
    ("UklGR", "image/webp"),
)


def _image_b64(value: str) -> str:
    """Bare base64, whether a data URL or bare base64 came in."""

    return value.split(";base64,", 1)[1] if value.startswith("data:") else value


def _image_data_url(value: str) -> str:
    """A data URL, whether a data URL or bare base64 came in."""

    if value.startswith("data:"):
        return value
    mime = next((m for prefix, m in _B64_MAGIC if value.startswith(prefix)), "image/png")
    return f"data:{mime};base64,{value}"


def _ollama_messages(messages: list[LLMMessage]) -> list[dict[str, Any]]:
    """Serialise for Ollama's /api/chat, which takes object arguments and no ids."""

    payload: list[dict[str, Any]] = []
    for message in messages:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            item["tool_calls"] = [
                {"function": {"name": call["name"], "arguments": call.get("arguments") or {}}}
                for call in message.tool_calls
            ]
        if message.role == "tool" and message.name:
            item["tool_name"] = message.name
        if message.images:
            # Ollama takes a per-message array of bare base64 -- a data URL in
            # here is accepted and then silently ignored.
            item["images"] = [_image_b64(image) for image in message.images]
        payload.append(item)
    return payload


def _openai_messages(messages: list[LLMMessage]) -> list[dict[str, Any]]:
    """Serialise for /chat/completions, which requires ids and stringified arguments."""

    payload: list[dict[str, Any]] = []
    for message in messages:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call.get("arguments") or {}),
                    },
                }
                for call in message.tool_calls
            ]
        if message.role == "tool" and message.tool_call_id:
            item["tool_call_id"] = message.tool_call_id
        if message.images:
            # The block form is only emitted when there is something to show:
            # some gateways reject a block list where they expected a string.
            item["content"] = [
                {"type": "text", "text": message.content},
                *(
                    {"type": "image_url", "image_url": {"url": _image_data_url(image)}}
                    for image in message.images
                ),
            ]
        previous = payload[-1] if payload else None
        if (
            previous is not None
            and item["role"] == previous["role"] == "user"
            and isinstance(item["content"], str)
            and isinstance(previous["content"], str)
        ):
            # Chat prompts carry context as user messages just before the user's
            # own (recalled memory, this turn's sources). Some gateways reject two
            # user messages in a row, so adjacent plain-text ones are sent as one.
            previous["content"] = f"{previous['content']}\n\n{item['content']}"
            continue
        payload.append(item)
    return payload


class BaseLLMClient:
    def clean_response(self, content: str) -> str:
        return re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE).strip()

    def extract_thinking(self, content: str) -> str | None:
        blocks = re.findall(r"<think>(.*?)</think>", content, flags=re.DOTALL | re.IGNORECASE)
        thinking = "\n\n".join(block.strip() for block in blocks if block.strip())
        return thinking or None

    def chat(self, messages: list[LLMMessage], temperature: float = 0.4) -> str:
        return self.chat_with_metadata(messages, temperature).content


#: Capability answers are cached per (base_url, model): the probe is a network
#: round trip and the answer only changes when a model is re-pulled. Only an answer
#: the provider actually gave is cached for good. A probe that failed -- Ollama
#: restarting, busy loading a model, briefly unreachable -- is remembered for a few
#: seconds and then asked again: caching that failure as "unsupported" left one
#: process unable to turn reasoning off for the rest of its life.
_TOOL_SUPPORT_CACHE: dict[tuple[str, str], bool] = {}
_VISION_SUPPORT_CACHE: dict[tuple[str, str], bool] = {}
_THINKING_SUPPORT_CACHE: dict[tuple[str, str], bool] = {}
_GGUF_CACHE: dict[tuple[str, str], bool] = {}
_PROBE_FAILURES: dict[tuple[str, str, str], float] = {}
#: How long a failed capability probe is trusted before it is asked again.
PROBE_FAILURE_TTL_SECONDS = 30.0


def _probe_capability(
    kind: str,
    cache: dict[tuple[str, str], bool],
    base_url: str,
    model: str,
    timeout: int,
    read: Callable[[dict[str, Any]], bool],
) -> bool:
    key = (base_url.rstrip("/"), model)
    if key in cache:
        return cache[key]
    failure_key = (kind, *key)
    failed_at = _PROBE_FAILURES.get(failure_key)
    if failed_at is not None and time.monotonic() - failed_at < PROBE_FAILURE_TTL_SECONDS:
        return False
    try:
        response = requests.post(f"{key[0]}/api/show", json={"model": model}, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("unexpected /api/show payload")
    except Exception:
        _PROBE_FAILURES[failure_key] = time.monotonic()
        return False
    supported = bool(read(payload))
    cache[key] = supported
    _PROBE_FAILURES.pop(failure_key, None)
    return supported


def _reads_tools(payload: dict[str, Any]) -> bool:
    if "tools" in (payload.get("capabilities") or []):
        return True
    # Older Ollama builds omit `capabilities`; the template mentioning tools is
    # the next best signal.
    return ".Tools" in str(payload.get("template") or "")


def ollama_supports_tools(base_url: str, model: str, timeout: int = 5) -> bool:
    """Ask Ollama whether a model can do native tool calling.

    The registry carries a ``supports_tools`` flag, but it defaults to false and
    nothing populates it, so trusting it alone silently downgrades every model to
    the text fallback. Ollama reports the answer directly, so ask.
    """

    return _probe_capability("tools", _TOOL_SUPPORT_CACHE, base_url, model, timeout, _reads_tools)


def ollama_supports_vision(base_url: str, model: str, timeout: int = 5) -> bool:
    """Ask Ollama whether a model can accept images.

    The same shape as ``ollama_supports_tools``, and for the same reason: the
    registry's ``supports_vision`` column defaults to false and nothing has ever
    populated it, so trusting it alone reports every model as blind.
    """

    return _probe_capability(
        "vision",
        _VISION_SUPPORT_CACHE,
        base_url,
        model,
        timeout,
        lambda payload: "vision" in (payload.get("capabilities") or []),
    )


def ollama_supports_thinking(base_url: str, model: str, timeout: int = 5) -> bool:
    """Ask Ollama whether a model reasons before it answers.

    Asked so that ``think`` can be *turned off* safely. A model that has never
    heard of the field rejects the request outright, so the answer has to come
    from the provider rather than from an assumption about the model name.
    """

    return _probe_capability(
        "thinking",
        _THINKING_SUPPORT_CACHE,
        base_url,
        model,
        timeout,
        lambda payload: "thinking" in (payload.get("capabilities") or []),
    )


def ollama_model_is_gguf(base_url: str, model: str, timeout: int = 5) -> bool:
    """Ask Ollama whether llama.cpp runs this model, which is so for a GGUF one.

    Ollama has another engine for other formats and passes hosted models on. Those do not
    all read a schema the way llama.cpp does (see ``keep_field_order``).
    """

    return _probe_capability(
        "gguf",
        _GGUF_CACHE,
        base_url,
        model,
        timeout,
        lambda payload: (payload.get("details") or {}).get("format") == "gguf",
    )


#: What ``/api/ps`` said about loaded models, per server, and when it said it.
_LOADED_MODELS: dict[str, tuple[float, list[dict[str, Any]]]] = {}
#: Loaded state changes only when a model loads or unloads; a couple of seconds
#: of staleness costs at most one reload, which is what happens without this.
LOADED_STATE_TTL_SECONDS = 2.0


def ollama_loaded_model(base_url: str, model: str, timeout: float = 1.0) -> dict[str, Any] | None:
    """The loaded instance of ``model``, as Ollama reports it, or ``None``.

    Returns ``{"context_length", "size", "size_vram"}`` for an exact name match.
    Any error, an older server without these fields, or a model that is not
    loaded all return ``None``, and callers then behave as if nothing is known.
    """

    root = base_url.rstrip("/")
    cached = _LOADED_MODELS.get(root)
    now = time.monotonic()
    if cached is None or now - cached[0] > LOADED_STATE_TTL_SECONDS:
        try:
            response = requests.get(f"{root}/api/ps", timeout=timeout)
            response.raise_for_status()
            models = response.json().get("models") or []
            if not isinstance(models, list):
                models = []
        except Exception:
            models = []
        _LOADED_MODELS[root] = (now, models)
        cached = _LOADED_MODELS[root]
    for item in cached[1]:
        if not isinstance(item, dict):
            continue
        if item.get("name") == model or item.get("model") == model:
            context = item.get("context_length")
            if not isinstance(context, int) or context <= 0:
                return None
            return {
                "context_length": context,
                "size": item.get("size"),
                "size_vram": item.get("size_vram"),
            }
    return None


def ollama_loaded_model_names(base_url: str, timeout: float = 1.0) -> list[str] | None:
    """Names of every model Ollama has loaded, or ``None`` if it cannot be asked."""

    root = base_url.rstrip("/")
    try:
        response = requests.get(f"{root}/api/ps", timeout=timeout)
        response.raise_for_status()
        models = response.json().get("models") or []
    except Exception:
        return None
    return [str(item.get("name")) for item in models if isinstance(item, dict) and item.get("name")]


def forget_loaded_models(base_url: str | None = None) -> None:
    """Drop cached ``/api/ps`` state, e.g. after this process caused a load."""

    if base_url is None:
        _LOADED_MODELS.clear()
    else:
        _LOADED_MODELS.pop(base_url.rstrip("/"), None)


class GenerationCancelled(RuntimeError):
    """The caller stopped a model call while it was still generating; the reply was closed."""


#: (endpoint, model) pairs whose server refused a structured-output request, mapped to how many
#: steps down they have gone: a server that rejects a JSON schema is asked for plain JSON next,
#: and one that rejects that too is asked for nothing special, for the rest of the process.
_STRUCTURED_DOWNGRADES: dict[tuple[str, str], int] = {}
_STRUCTURED_LOCK = RLock()


def inline_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A JSON schema with every ``$ref`` replaced by its definition and pydantic's titles dropped.

    Servers that turn a schema into a decoding grammar (Ollama, llama.cpp) handle a plain,
    self-contained schema reliably; references and extra keys are where they differ.
    """
    definitions = dict(schema.get("$defs") or schema.get("definitions") or {})

    def resolve(node: Any, depth: int = 0) -> Any:
        if isinstance(node, list):
            return [resolve(item, depth) for item in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and depth < 20:
            target = definitions.get(ref.rsplit("/", 1)[-1], {})
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return resolve(merged, depth + 1)
        return {
            # The keys under ``properties`` are field names: a field may well be called "title".
            key: {name: resolve(field, depth) for name, field in value.items()}
            if key == "properties"
            else resolve(value, depth)
            for key, value in node.items()
            if key not in ("$defs", "definitions", "title")
        }

    return resolve(schema)


#: Schema keywords holding a schema, or a list of them (``properties`` is handled by name).
_SUBSCHEMAS = frozenset(
    {"items", "prefixItems", "anyOf", "oneOf", "allOf", "additionalProperties"}
)


def keep_field_order(schema: Any) -> Any:
    """A self-contained schema whose fields keep their order when its keys are sorted.

    A schema becomes a grammar that lets fields be written only in the schema's order. Ollama
    can sort a schema's keys on the way to llama.cpp, which reorders the fields under a prompt
    that still names them in Neo's order. Whatever field ends up last then has nothing allowed
    after it. A model with more to say cannot close that text and begin the next field, so it
    goes on inside the text, often repeating itself until its output runs out.

    Lists are never reordered, so an object is written as a list of one-field parts. llama.cpp
    reads that as the same object and builds the very grammar the plain schema asks for. An
    object that sorting would not change, or that this form cannot express, stays as it is.
    """
    if isinstance(schema, list):
        return [keep_field_order(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    kept = {
        key: keep_field_order(value) if key in _SUBSCHEMAS else value
        for key, value in schema.items()
    }
    if not isinstance(schema.get("properties"), dict):
        return kept
    fields = {name: keep_field_order(field) for name, field in schema["properties"].items()}
    kept["properties"] = fields
    if (
        list(fields) == sorted(fields)
        or schema.get("additionalProperties", False) is not False
        or not {"allOf", "anyOf", "oneOf"}.isdisjoint(schema)
    ):
        return kept
    required = set(schema.get("required") or ())
    parts: list[dict[str, Any]] = []
    for name, field in fields.items():
        part = {"type": "object", "properties": {name: field}}
        # Every part of the list has to hold, so an optional field is one of its own choices.
        parts.append({**part, "required": [name]} if name in required else {"anyOf": [part]})
    for key in ("type", "properties", "required", "additionalProperties"):
        kept.pop(key, None)
    return {**kept, "allOf": parts}


def _structured_level(base_url: str, model: str) -> int:
    with _STRUCTURED_LOCK:
        return _STRUCTURED_DOWNGRADES.get((base_url, model), 0)


def _downgrade_structured(base_url: str, model: str) -> None:
    with _STRUCTURED_LOCK:
        key = (base_url, model)
        _STRUCTURED_DOWNGRADES[key] = _STRUCTURED_DOWNGRADES.get(key, 0) + 1


def _rejected_structured_output(exc: Exception) -> bool:
    """Whether a 4xx says the server does not accept the structured-output field we sent."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if not isinstance(status, int) or not 400 <= status < 500 or status in (401, 403, 429):
        return False
    text = f"{exc} {getattr(response, 'text', '') or ''}".lower()
    return any(word in text for word in ("format", "schema", "response_format", "json"))


def _ns_to_ms(value: Any) -> int | None:
    return int(value / 1_000_000) if isinstance(value, (int, float)) and value > 0 else None


#: A structured answer whose last ``_STUCK_TAIL`` characters are one piece of at most
#: ``_STUCK_PIECE`` characters over and over is not going to end by itself.
_STUCK_TAIL = 320
_STUCK_PIECE = 40


class _Stuck:
    """Notices a structured answer that repeats itself for ever.

    Seen live: a 4B model opened a text field, never closed it and wrote "}}]}" inside it until
    its limit of 4,096 tokens. The shape an answer is held to allows any text in a text field,
    so nothing ended it, and one step of a report took 114 seconds instead of five.
    """

    def __init__(self, structured: bool) -> None:
        self.structured = structured
        self.tail = ""

    def after(self, piece: str) -> bool:
        """Whether the answer is stuck once ``piece`` has been added to it."""
        if not self.structured:
            return False
        tail = self.tail = (self.tail + piece)[-_STUCK_TAIL:]
        return len(tail) == _STUCK_TAIL and any(
            tail[size:] == tail[:-size] for size in range(1, _STUCK_PIECE + 1)
        )


def _collect_ollama_stream(
    response: Any, should_stop: Callable[[], bool] | None = None, structured: bool = False
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read a streamed ``/api/chat`` reply into what the non-streamed one would have been.

    Returns the final chunk (token counts, timings, ``done_reason``) and the whole message:
    content and thinking joined, tool calls from whichever chunks carried them -- recent
    Ollama streams them as they are produced, older versions send them in one piece. A
    ``structured`` answer that gets stuck ends there, as one that ran out of room.
    """
    stuck = _Stuck(structured)
    content: list[str] = []
    thinking: list[str] = []
    tool_calls: list[Any] = []
    final: dict[str, Any] = {}
    try:
        response.raise_for_status()
        for line in response.iter_lines():
            if should_stop is not None and should_stop():
                # Closing the reply (below) is what makes the server stop generating.
                raise GenerationCancelled("the model call was cancelled")
            if not line:
                continue
            chunk = json.loads(line)
            if chunk.get("error"):
                # A failure after the reply started arrives as a chunk, not a status code.
                raise requests.HTTPError(str(chunk["error"]), response=response)
            message = chunk.get("message") or {}
            if message.get("content"):
                content.append(str(message["content"]))
                if stuck.after(content[-1]):
                    final = {"done_reason": "length", "eval_count": len(content)}
                    break
            piece = message.get("thinking") or message.get("reasoning")
            if piece:
                thinking.append(str(piece))
            if message.get("tool_calls"):
                tool_calls.extend(message["tool_calls"])
            if chunk.get("done"):
                final = chunk
                break
    finally:
        response.close()
    if not final:
        raise requests.ConnectionError("Ollama closed the reply before it finished.")
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content)}
    if thinking:
        message["thinking"] = "".join(thinking)
    if tool_calls:
        message["tool_calls"] = tool_calls
    return final, message


#: The function ``requests`` ships with; a replaced one is always honoured (see below).
_REQUESTS_POST = requests.post


@contextmanager
def _stoppable_post(
    url: str, should_stop: Callable[[], bool] | None, **kwargs: Any
) -> Iterator[Any]:
    """POST to a local engine; the reply, for as long as the block reads it.

    With ``should_stop`` the connection is closed the moment the caller stops, whatever
    the engine is doing, and the block ends in ``GenerationCancelled``. The request
    itself is the one ``requests.post`` would send. Without it, over ``https``, or when
    ``requests.post`` has been replaced, it is exactly ``requests.post``.
    """

    if (
        should_stop is None
        or not url.startswith("http://")
        or requests.post is not _REQUESTS_POST
    ):
        yield requests.post(url, **kwargs)
        return
    with requests.Session() as session, stoppable_http.watching(should_stop) as watch:
        stoppable_http.mount(session)
        try:
            yield stoppable_http.send(session, url, watch=watch, **kwargs)
        except (GenerationCancelled, GeneratorExit):
            raise
        except Exception:
            if should_stop():
                raise GenerationCancelled("the model call was cancelled") from None
            raise


class OllamaClient(BaseLLMClient):
    def __init__(
        self,
        model: str,
        base_url: str,
        timeout: int,
        num_predict: int,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
        disable_thinking: bool = False,
    ) -> None:
        self.model, self.base_url = model, base_url.rstrip("/")
        self.timeout, self.num_predict = timeout, num_predict
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.disable_thinking = disable_thinking

    def _body(self, messages: list[LLMMessage], temperature: float, num_predict, *, stream: bool):
        body: dict[str, Any] = {
            "model": self.model,
            "messages": _ollama_messages(messages),
            "stream": stream,
            "options": self._options(temperature, num_predict),
        }
        if self.keep_alive:
            # Without this Ollama applies its own 5-minute idle timeout, which
            # is shorter than the pause before someone opens a new chat -- so
            # the first message of that chat reloads the whole model.
            body["keep_alive"] = self.keep_alive
        if self.disable_thinking and self.supports_thinking():
            # By far the largest thing a low-effort turn gives up. Measured on
            # gemma4 answering "hi": 137 of the 151 tokens it generated were
            # reasoning about how to greet someone, and at 23 tok/s that is the
            # whole of the wait. Worth every token on a hard question, which is
            # why this is a setting and not a change.
            body["think"] = False
        return body

    def is_available(self) -> bool:
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=3)
            response.raise_for_status()
            return True
        except requests.RequestException:
            return False

    def supports_tools(self) -> bool:
        return ollama_supports_tools(self.base_url, self.model)

    def supports_vision(self) -> bool:
        return ollama_supports_vision(self.base_url, self.model)

    def supports_thinking(self) -> bool:
        return ollama_supports_thinking(self.base_url, self.model)

    def model_is_installed(self) -> bool:
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=3)
            response.raise_for_status()
            return any(item.get("name") == self.model for item in response.json().get("models", []))
        except requests.RequestException:
            return False

    def _options(self, temperature: float, num_predict: int | None) -> dict[str, Any]:
        options: dict[str, Any] = {
            "temperature": temperature,
            "num_predict": num_predict or self.num_predict,
        }
        if self.num_ctx:
            # Ollama defaults to a small context (4096 as of 0.32) and silently drops the
            # oldest tokens past it. Sizing the window to the request keeps a long prompt
            # intact instead of answering a quietly truncated version of it.
            options["num_ctx"] = self.num_ctx
        num_batch = self._num_batch()
        if num_batch:
            options["num_batch"] = num_batch
        return options

    def _num_batch(self) -> int | None:
        """The prompt batch this engine is pinned to, if any (see ``performance``).

        Every request to a model must send the same value, since a change reloads
        it; deciding here means answers, helpers and preparation all agree.
        """

        try:
            from app.services.performance import pinned_num_batch

            return pinned_num_batch(self.base_url, self.model)
        except Exception:  # noqa: BLE001 - never fail a request over a tuning option
            return None

    def prime(
        self,
        messages: list[LLMMessage],
        *,
        cancel: Any = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Evaluate ``messages`` into the engine's prompt cache and discard the reply.

        Same options as a real request (context size, batch, keep-alive), so the
        request that follows reuses the work instead of reloading the model. One
        token is generated because Ollama evaluates nothing for an empty request.

        ``cancel`` is a ``scheduler.CancelToken``: its socket shutdown is what
        lets foreground work stop this mid-evaluation. Raises ``Preempted`` then.
        """

        import http.client
        from urllib.parse import urlsplit

        from app.services.provider_runtime.scheduler import Preempted

        body = self._body(before_a_question(messages), 0.0, 1, stream=False)
        parsed = urlsplit(self.base_url)
        connection_type = (
            http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        )
        connection = connection_type(
            parsed.hostname or "localhost",
            parsed.port or (443 if parsed.scheme == "https" else 80),
            timeout=timeout or self.timeout,
        )
        sock = None
        try:
            connection.connect()
            sock = connection.sock
            if cancel is not None:
                cancel.attach(sock)
                cancel.raise_if_cancelled()
            prefix = parsed.path.rstrip("/")
            connection.request(
                "POST",
                f"{prefix}/api/chat",
                body=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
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
            if cancel is not None:
                cancel.detach(sock)
            connection.close()
        if cancel is not None and cancel.cancelled:
            raise Preempted("prompt preparation was preempted")
        return {
            "prompt_tokens": payload.get("prompt_eval_count"),
            "completion_tokens": payload.get("eval_count"),
            "load_ms": _ns_to_ms(payload.get("load_duration")),
            "prefill_ms": _ns_to_ms(payload.get("prompt_eval_duration")),
            "decode_ms": _ns_to_ms(payload.get("eval_duration")),
        }

    def chat_with_metadata(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> LLMChatResult:
        started = time.perf_counter()
        # Streamed even though the caller wants one answer. A non-streamed request sends nothing
        # until the whole answer exists, so its timeout has to cover the entire generation --
        # and a large model on a modest CPU can need an hour for a long answer, which no fixed
        # limit both allows and still catches a stuck server. Streamed, the timeout applies to
        # each wait for the next piece: a model that is slow but writing is never cut off, and
        # one that has gone silent still is. It is also what lets a caller stop it midway.
        while True:
            body: dict[str, Any] = self._body(messages, temperature, num_predict, stream=True)
            if tools:
                body["tools"] = tools
            level = _structured_level(self.base_url, self.model) if json_schema else 2
            if json_schema and level == 0:
                # Constrained decoding: the server can only write JSON of this shape, which is
                # what makes a 1-3B model's structured answers dependable.
                schema = inline_schema(json_schema)
                if ollama_model_is_gguf(self.base_url, self.model):
                    schema = keep_field_order(schema)
                body["format"] = schema
            elif json_schema and level == 1:
                body["format"] = "json"
            try:
                with _stoppable_post(
                    f"{self.base_url}/api/chat", should_stop,
                    json=body, stream=True, timeout=self.timeout,
                ) as response:
                    payload, message = _collect_ollama_stream(
                        response, should_stop, structured=bool(json_schema)
                    )
            except requests.HTTPError as exc:
                if "format" in body and _rejected_structured_output(exc):
                    _downgrade_structured(self.base_url, self.model)
                    continue
                raise
            break
        raw = str(message.get("content") or "")
        tool_calls = normalize_tool_calls(message.get("tool_calls"))
        native_thinking = str(message.get("thinking") or message.get("reasoning") or "").strip()
        prompt, completion = payload.get("prompt_eval_count"), payload.get("eval_count")
        elapsed = int((time.perf_counter() - started) * 1000)
        duration = payload.get("total_duration")
        return LLMChatResult(
            content=self.clean_response(raw),
            source_label=call_label(messages),
            tool_calls=tool_calls,
            thinking=native_thinking or self.extract_thinking(raw),
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=(
                prompt + completion
                if isinstance(prompt, int) and isinstance(completion, int)
                else None
            ),
            duration_ms=int(duration / 1_000_000) if duration else elapsed,
            finish_reason=str(payload.get("done_reason") or "stop"),
            provider_name="ollama",
            model_name=self.model,
            load_ms=_ns_to_ms(payload.get("load_duration")),
            prefill_ms=_ns_to_ms(payload.get("prompt_eval_duration")),
            decode_ms=_ns_to_ms(payload.get("eval_duration")),
        )

    def chat_stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """``should_stop`` ends the call (``GenerationCancelled``) at any moment, also while
        Ollama is still reading the prompt and has sent nothing at all."""

        with _stoppable_post(
            f"{self.base_url}/api/chat", should_stop,
            json=self._body(messages, temperature, num_predict, stream=True),
            stream=True, timeout=self.timeout,
        ) as response:
            yield from self._stream_events(response)

    @staticmethod
    def _stream_events(response: Any) -> Iterator[dict[str, Any]]:
        started = time.perf_counter()
        try:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                message = chunk.get("message", {})
                content = str(message.get("content", ""))
                thinking = str(message.get("thinking") or message.get("reasoning") or "")
                if thinking:
                    yield {"type": "thinking", "content": thinking}
                if content:
                    yield {"type": "chunk", "content": content}
                if chunk.get("done"):
                    prompt, completion = chunk.get("prompt_eval_count"), chunk.get("eval_count")
                    duration = chunk.get("total_duration")
                    yield {
                        "type": "done",
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "total_tokens": (
                            prompt + completion
                            if isinstance(prompt, int) and isinstance(completion, int)
                            else None
                        ),
                        "duration_ms": (
                            int(duration / 1_000_000)
                            if duration
                            else int((time.perf_counter() - started) * 1000)
                        ),
                        "finish_reason": str(chunk.get("done_reason") or "stop"),
                        "load_ms": _ns_to_ms(chunk.get("load_duration")),
                        "prefill_ms": _ns_to_ms(chunk.get("prompt_eval_duration")),
                        "decode_ms": _ns_to_ms(chunk.get("eval_duration")),
                    }
                    break
        finally:
            # However the stream ends (finished, failed, or abandoned because the
            # person pressed Stop), closing the response is what tells the model
            # server to stop generating.
            response.close()


#: Endpoints that refused ``stream_options``: their streams are requested without it, so
#: they report no token counts, for the rest of the process.
_STREAM_USAGE_REFUSED: set[str] = set()
_STREAM_USAGE_LOCK = RLock()
#: How much of a provider's error text an exception carries (it is logged, never shown).
_ERROR_EXCERPT_CHARS = 300


def _error_excerpt(body: Any, fallback: str = "") -> str:
    """The provider's own error text from an error body, bounded and on one line.

    OpenAI-style servers answer ``{"error": {"message", "type", "code"}}``; others send
    ``{"error": "..."}``, ``{"message": ...}``, ``{"detail": ...}`` or plain text. The
    text is what lets a request too long for the model's window be told apart from a
    configuration problem: both arrive as a 400.
    """

    text = ""
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            text = " ".join(
                str(error[key]) for key in ("message", "type", "code") if error.get(key)
            )
            if not text:
                text = str(error.get("detail") or "")
        elif error:
            text = str(error)
    elif isinstance(body, str):
        text = body
    return " ".join((text or fallback).split())[:_ERROR_EXCERPT_CHARS]


def _response_error_text(response: requests.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    try:
        raw = response.text or ""
    except Exception:  # noqa: BLE001 - an unreadable body just adds nothing
        raw = ""
    return _error_excerpt(body, raw)


def _rejected_stream_options(exc: Exception) -> bool:
    """Whether a 4xx says the server does not accept ``stream_options``."""

    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status not in (400, 422):
        return False
    return "stream_options" in f"{exc} {getattr(response, 'text', '') or ''}".lower()


def _response_socket(response: Any) -> socket.socket | None:
    """The socket a streamed ``requests`` reply is read from, or None if it cannot be found."""

    raw = getattr(response, "raw", None)
    sock = getattr(getattr(raw, "connection", None), "sock", None)
    if not isinstance(sock, socket.socket):
        try:  # the standard library response under urllib3's
            sock = raw._fp.fp.raw._sock  # type: ignore[union-attr]
        except AttributeError:
            return None
    return sock if isinstance(sock, socket.socket) else None


@contextmanager
def _closed_when_stopped(
    response: Any, should_stop: Callable[[], bool] | None
) -> Iterator[None]:
    """Shut the reply's socket down as soon as ``should_stop`` says so.

    Reading a stream asks ``should_stop`` only when a line arrives, and while a local
    engine reads a long prompt nothing arrives for seconds (minutes on a slow CPU): the
    engine went on reading a prompt nobody wanted, and the next message waited behind
    it. A watcher shuts the socket down instead, which wakes the blocked read and is
    what tells the server to stop. This needs the reply's headers; calls to local
    engines are watched from the moment they are sent (``stoppable_http``).
    """

    sock = _response_socket(response) if should_stop is not None else None
    if sock is None:
        yield
        return
    with stoppable_http.watching(should_stop) as watch:
        if watch is not None:
            watch.attach(sock)
        yield


def _stream_chunks(
    response: requests.Response, should_stop: Callable[[], bool] | None = None
) -> Iterator[dict[str, Any] | None]:
    """The JSON chunks of an OpenAI-style event stream, then ``None`` once it is complete.

    A stream is complete when it says so: ``data: [DONE]`` or a choice with a
    ``finish_reason``. One that simply stops was cut off, so ``None`` never comes and
    the caller must not treat what arrived as the whole reply. An error event raises,
    the way a failed status would have, with the provider's own text for the logs.
    ``should_stop`` is asked at every line, keep-alives included, and between lines a
    watcher shuts the reply down when it says so (``_closed_when_stopped``); either way
    the call ends in ``GenerationCancelled``.
    """

    finished = False
    with _closed_when_stopped(response, should_stop):
        try:
            for raw_line in response.iter_lines():
                if should_stop is not None and should_stop():
                    raise GenerationCancelled("the model call was cancelled")
                if not raw_line:
                    continue
                line = raw_line.decode() if isinstance(raw_line, bytes) else str(raw_line)
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    finished = True
                    break
                chunk = json.loads(data)
                if isinstance(chunk, dict) and chunk.get("error"):
                    # A failure after the reply started arrives as an event, not a status code.
                    raise requests.HTTPError(
                        _error_excerpt(chunk, "the provider reported an error"),
                        response=response,
                    )
                if any(choice.get("finish_reason") for choice in chunk.get("choices") or []):
                    finished = True
                yield chunk
        except GenerationCancelled:
            raise
        except Exception:
            if should_stop is not None and should_stop():
                # The watcher shut the reply down under the read.
                raise GenerationCancelled("the model call was cancelled") from None
            raise
        if not finished and should_stop is not None and should_stop():
            raise GenerationCancelled("the model call was cancelled")
    if finished:
        yield None


def _timing_metrics(timings: Any) -> dict[str, int]:
    """llama.cpp's ``timings`` as Neo's metrics; empty for a server that sends none.

    ``cache_n`` is the part of the prompt served from the prompt cache, ``prompt_n``
    the part actually evaluated, so prefill speed can be measured on cold tokens only.
    """

    if not isinstance(timings, dict):
        return {}
    metrics: dict[str, int] = {}
    for source, target in (("prompt_ms", "prefill_ms"), ("predicted_ms", "decode_ms")):
        value = timings.get(source)
        if isinstance(value, (int, float)) and value >= 0:
            metrics[target] = int(round(value))
    for source, target in (("cache_n", "cached_tokens"), ("prompt_n", "prefill_tokens")):
        value = timings.get(source)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            metrics[target] = value
    return metrics


class OpenAICompatibleClient(BaseLLMClient):
    #: Reported on results; a subclass serving another engine names itself.
    provider_name = "openai_compatible"

    def __init__(
        self, model: str, base_url: str, timeout: int, num_predict: int, api_key: str | None = None
    ) -> None:
        self.model, self.base_url = model, base_url.rstrip("/")
        self.timeout, self.num_predict, self.api_key = timeout, num_predict, api_key

    def _http_post(self, url: str, **kwargs: Any) -> requests.Response:
        return requests.post(url, **kwargs)

    def _http_get(self, url: str, **kwargs: Any) -> requests.Response:
        return requests.get(url, **kwargs)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    @staticmethod
    def _checked(response: requests.Response) -> requests.Response:
        """Refuse a redirect instead of following it with the key attached.

        Every request here carries the bearer key, and none follows redirects: an
        API endpoint has no reason to send one, and following it is how a key
        allowed for one host would reach another. ``raise_for_status`` ignores 3xx.
        """

        if response.is_redirect or response.is_permanent_redirect:
            raise requests.HTTPError(
                f"{response.status_code} redirect refused: the endpoint tried to send the "
                "request elsewhere",
                response=response,
            )
        if response.status_code >= 400:
            # ``raise_for_status`` names only the status and the URL. The body is what
            # says why: a request too long for the window is a 400 like a bad setting.
            kind = "Client Error" if response.status_code < 500 else "Server Error"
            detail = _response_error_text(response)
            message = f"{response.status_code} {kind}: {response.reason or ''}".rstrip(": ")
            raise requests.HTTPError(
                f"{message}: {detail}" if detail else message, response=response
            )
        return response

    def _open_stream(self, body: dict[str, Any]) -> requests.Response:
        """POST a streamed request, asking for token counts where the server allows it."""

        body = {**body, "stream": True}
        with _STREAM_USAGE_LOCK:
            with_usage = self.base_url not in _STREAM_USAGE_REFUSED
        if with_usage:
            body["stream_options"] = {"include_usage": True}
        try:
            return self._post_stream(body)
        except requests.HTTPError as exc:
            if not (with_usage and _rejected_stream_options(exc)):
                raise
        with _STREAM_USAGE_LOCK:
            _STREAM_USAGE_REFUSED.add(self.base_url)
        body.pop("stream_options", None)
        return self._post_stream(body)

    def _post_stream(self, body: dict[str, Any]) -> requests.Response:
        return self._checked(
            self._http_post(
                f"{self.base_url}/chat/completions",
                headers=self.headers,
                json=body,
                stream=True,
                timeout=self.timeout,
                allow_redirects=False,
            )
        )

    def is_available(self) -> bool:
        try:
            self._checked(
                self._http_get(
                    f"{self.base_url}/models",
                    headers=self.headers,
                    timeout=3,
                    allow_redirects=False,
                )
            )
            return True
        except requests.RequestException:
            return False

    def model_is_installed(self) -> bool:
        try:
            response = self._checked(
                self._http_get(
                    f"{self.base_url}/models",
                    headers=self.headers,
                    timeout=3,
                    allow_redirects=False,
                )
            )
            return any(item.get("id") == self.model for item in response.json().get("data", []))
        except requests.RequestException:
            return False

    def _payload(
        self,
        messages: list[LLMMessage],
        temperature: float,
        num_predict: int | None,
        stream: bool,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _openai_messages(messages),
            "temperature": temperature,
            "max_tokens": num_predict or self.num_predict,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
        return payload

    def _response_format(self, json_schema: dict[str, Any] | None) -> dict[str, Any] | None:
        if not json_schema:
            return None
        level = _structured_level(self.base_url, self.model)
        if level == 0:
            return {
                "type": "json_schema",
                "json_schema": {
                    "name": "answer",
                    "schema": inline_schema(json_schema),
                    "strict": False,
                },
            }
        if level == 1:
            return {"type": "json_object"}
        return None

    def chat_with_metadata(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        json_schema: dict[str, Any] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> LLMChatResult:
        started = time.perf_counter()
        while True:
            body = self._payload(messages, temperature, num_predict, False, tools)
            response_format = self._response_format(json_schema)
            if response_format:
                body["response_format"] = response_format
            try:
                if should_stop is not None and not tools:
                    return self._streamed_result(
                        body, messages, started, should_stop, structured=bool(json_schema)
                    )
                response = self._checked(
                    self._http_post(
                        f"{self.base_url}/chat/completions",
                        headers=self.headers,
                        json=body,
                        timeout=self.timeout,
                        allow_redirects=False,
                    )
                )
            except requests.HTTPError as exc:
                if response_format and _rejected_structured_output(exc):
                    _downgrade_structured(self.base_url, self.model)
                    continue
                raise
            break
        payload = response.json()
        message = payload["choices"][0]["message"]
        raw = str(message.get("content") or "")
        tool_calls = normalize_tool_calls(message.get("tool_calls"))
        native_thinking = str(
            message.get("reasoning")
            or message.get("reasoning_content")
            or message.get("thinking")
            or ""
        ).strip()
        usage = payload.get("usage") or {}
        return LLMChatResult(
            content=self.clean_response(raw),
            source_label=call_label(messages),
            tool_calls=tool_calls,
            thinking=native_thinking or self.extract_thinking(raw),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            duration_ms=int((time.perf_counter() - started) * 1000),
            finish_reason=str(payload["choices"][0].get("finish_reason") or "stop"),
            provider_name=self.provider_name,
            model_name=self.model,
            **_timing_metrics(payload.get("timings")),
        )

    def _streamed_result(
        self,
        body: dict[str, Any],
        messages: list[LLMMessage],
        started: float,
        should_stop: Callable[[], bool],
        structured: bool = False,
    ) -> LLMChatResult:
        """One answer read as a stream, so the caller can stop it, and a slow server is waited
        for piece by piece rather than for its whole answer at once. A ``structured`` answer
        that gets stuck ends there, as one that ran out of room."""
        stuck = _Stuck(structured)
        response = self._open_stream(body)
        content: list[str] = []
        reasoning: list[str] = []
        finish_reason = "stop"
        usage: dict[str, Any] = {}
        timings: dict[str, Any] | None = None
        complete = False
        try:
            for chunk in _stream_chunks(response, should_stop):
                if chunk is None:
                    complete = True
                    break
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        content.append(str(delta["content"]))
                        complete = stuck.after(content[-1])
                    piece = delta.get("reasoning") or delta.get("reasoning_content")
                    if piece:
                        reasoning.append(str(piece))
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                if complete:
                    finish_reason = "length"
                    break
        finally:
            response.close()
        if not complete:
            raise requests.ConnectionError("The provider closed the reply before it finished.")
        raw = "".join(content)
        return LLMChatResult(
            content=self.clean_response(raw),
            source_label=call_label(messages),
            thinking="".join(reasoning).strip() or self.extract_thinking(raw),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            duration_ms=int((time.perf_counter() - started) * 1000),
            finish_reason=finish_reason,
            provider_name=self.provider_name,
            model_name=self.model,
            **_timing_metrics(timings),
        )

    def chat_stream(
        self,
        messages: list[LLMMessage],
        temperature: float = 0.4,
        num_predict: int | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """``should_stop`` ends the call (``GenerationCancelled``) even before anything has
        arrived, while the server is still reading the prompt."""

        started = time.perf_counter()
        response = self._open_stream(self._payload(messages, temperature, num_predict, True))
        usage: dict[str, Any] = {}
        timings: dict[str, Any] | None = None
        finish_reason: str | None = None
        complete = False
        try:
            for chunk in _stream_chunks(response, should_stop):
                if chunk is None:
                    complete = True
                    break
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
                choice = (chunk.get("choices") or [{}])[0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta", {})
                thinking = str(
                    delta.get("reasoning")
                    or delta.get("reasoning_content")
                    or delta.get("thinking")
                    or ""
                )
                if thinking:
                    yield {"type": "thinking", "content": thinking}
                content = str(delta.get("content") or "")
                if content:
                    yield {"type": "chunk", "content": content}
        finally:
            # Closing the response is what stops a hosted model generating (and
            # billing) a reply the person stopped.
            response.close()
        if not complete:
            # No final frame: the reply was cut off. Ending without "done" is how every
            # client says so; the runtime then keeps what arrived and reports it.
            return
        yield {
            "type": "done",
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "finish_reason": str(finish_reason or "stop"),
            **_timing_metrics(timings),
        }


class LLMRegistry:
    def __init__(self, path: Path | None = None) -> None:
        settings = get_settings()
        self.path = path or Path(settings.llm_config_path)
        self._settings = settings

    def _default(self) -> tuple[list[LLMConfig], str]:
        config = LLMConfig(
            id="ollama-default",
            name="Ollama",
            provider="ollama",
            model=self._settings.default_model,
            base_url=self._settings.ollama_url,
            timeout_seconds=self._settings.chat_timeout_seconds,
            num_predict=self._settings.chat_num_predict,
        )
        # This entry stands for the model registry's own "ollama-default" provider. A profile
        # whose registry started on another provider has none: saving the picker would write
        # this entry out, and the registry would import it and move chat onto an Ollama the
        # profile was never given. Its picker starts empty instead.
        seeded = self._seeded_provider_id()
        if seeded is not None and seeded != config.id:
            return [], ""
        return [config], config.id

    @staticmethod
    def _seeded_provider_id() -> str | None:
        """The provider this profile's model registry was seeded with, or None before then."""

        import sqlite3

        from app.services.llm_registry import store  # imported here: the registry imports this

        try:
            rows = store.list_rows("workspace_llm_providers", "provider", "priority, name")
        except sqlite3.Error:
            return None
        return next((str(row["id"]) for row in rows
                     if (row.get("metadata") or {}).get("source") == "environment"), None)

    def load(self) -> tuple[list[LLMConfig], str]:
        with _registry_lock:
            if not self.path.exists():
                return self._default()
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        configs = [LLMConfig.model_validate(item) for item in payload.get("llms", [])]
        if not configs:
            return self._default()
        active = payload.get("active_id")
        if active not in {item.id for item in configs if item.enabled}:
            active = next((item.id for item in configs if item.enabled), configs[0].id)
        return configs, active

    def save(self, configs: list[LLMConfig], active_id: str) -> str:
        with _registry_lock:
            if not configs or not any(item.enabled for item in configs):
                raise ValueError("At least one enabled LLM configuration is required")
            if active_id not in {item.id for item in configs if item.enabled}:
                active_id = next(item.id for item in configs if item.enabled)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "active_id": active_id,
                "llms": [item.model_dump(exclude_none=True) for item in configs],
            }
            temporary = self.path.with_suffix(self.path.suffix + ".tmp")
            temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
            return active_id

    def list(self) -> tuple[list[LLMConfig], str]:
        return self.load()

    def upsert(self, config: LLMConfig) -> tuple[list[LLMConfig], str]:
        with _registry_lock:
            configs, active_id = self.load()
            index = next((i for i, item in enumerate(configs) if item.id == config.id), None)
            if index is None:
                configs.append(config)
            else:
                if config.api_key is None:
                    config.api_key = configs[index].api_key
                configs[index] = config
            active_id = self.save(configs, active_id)
            return configs, active_id

    def select(self, config_id: str) -> tuple[list[LLMConfig], str]:
        with _registry_lock:
            configs, _ = self.load()
            if not any(item.id == config_id and item.enabled for item in configs):
                raise ValueError("Enabled LLM configuration not found")
            self.save(configs, config_id)
            return configs, config_id

    def delete(self, config_id: str) -> tuple[list[LLMConfig], str]:
        with _registry_lock:
            configs, active_id = self.load()
            remaining = [item for item in configs if item.id != config_id]
            if len(remaining) == len(configs):
                raise KeyError("LLM configuration not found")
            if not remaining or not any(item.enabled for item in remaining):
                raise ValueError("At least one enabled LLM configuration is required")
            if active_id == config_id:
                active_id = next((item.id for item in remaining if item.enabled), remaining[0].id)
            active_id = self.save(remaining, active_id)
            return remaining, active_id

    def get(self, config_id: str | None = None) -> LLMConfig:
        configs, active = self.load()
        wanted = config_id or active
        config = next((item for item in configs if item.id == wanted and item.enabled), None)
        if config is None:
            raise ValueError(f"LLM configuration '{wanted}' was not found or is disabled")
        return config

    def client(
        self,
        config_id: str | None = None,
        *,
        num_predict: int | None = None,
        timeout: int | None = None,
    ) -> LLMClient:
        config = self.get(config_id)
        common = {
            "model": config.model,
            "base_url": config.base_url,
            "timeout": timeout or config.timeout_seconds,
            "num_predict": num_predict or config.num_predict,
        }
        if config.provider == "ollama":
            return OllamaClient(**common)
        if config.provider == "native":
            from app.services.native_runtime.client import NativeClient

            return NativeClient(config.model, timeout=common["timeout"],
                                num_predict=common["num_predict"])
        return OpenAICompatibleClient(**common, api_key=config.resolved_api_key())


def get_llm_client(
    config_id: str | None = None,
    *,
    num_predict: int | None = None,
    timeout: int | None = None,
    route_name: str = "chat",
    disable_thinking: bool = False,
) -> LLMClient:
    # Provider Runtime retains the registry's routes while adding bounded
    # retries, rate limits, redacted audit records, and fallback metadata.
    from app.services.provider_runtime.client import ProviderRuntimeClient

    return ProviderRuntimeClient(
        route_name,
        num_predict=num_predict,
        timeout=timeout,
        disable_thinking=disable_thinking,
    )
