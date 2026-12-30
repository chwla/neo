from __future__ import annotations

import base64
import io
import json

# Only used when a model row has no recorded context window. Discovery reads the real
# value from the provider, so this is the floor for a model Neo has never inspected.
DEFAULT_CONTEXT_WINDOW = 8192

# Context sizes requested from the provider. A local runtime reloads the model whenever
# the requested context changes, so growing in fixed steps keeps consecutive messages on
# one loaded instance instead of paying a reload for every fluctuation in prompt length.
CONTEXT_STEPS = (4096, 8192, 16384, 32768, 65536, 131072, 262144)


def _message_content(item: object) -> str:
    """Read a message body from either a mapping or an LLMMessage-style object.

    Reading the attribute first and only then falling back to ``.get`` breaks on an
    object whose content is empty: the falsy value sends it down the mapping branch,
    which raises AttributeError. Empty turns are legitimate, so branch on the shape.
    """
    if isinstance(item, dict):
        return str(item.get("content") or "")
    return str(getattr(item, "content", "") or "")


def estimate_tokens(messages: list[dict] | list, completion_tokens: int | None = None) -> dict:
    chars = sum(len(_message_content(item)) for item in messages)
    prompt = max(1, (chars + 3) // 4)
    completion = completion_tokens or min(1200, max(64, prompt // 2))
    return {
        "prompt_tokens_estimate": prompt,
        "completion_tokens_estimate": completion,
        "total_tokens_estimate": prompt + completion,
    }


#: What a picture costs a model that can see: the pixels one token stands for, at the
#: densest of the models Neo knows, and the least any picture costs.
PIXELS_PER_TOKEN = 28 * 28
LEAST_PICTURE_TOKENS = 300


def picture_tokens(messages: list) -> int:
    """Room the pictures in a request take. ``estimate_tokens`` counts only its text."""

    from PIL import Image

    total = 0
    for message in messages:
        for picture in getattr(message, "images", None) or ():
            try:
                data = base64.b64decode(str(picture).rsplit(",", 1)[-1])
                width, height = Image.open(io.BytesIO(data)).size  # reads only the header
            except (OSError, ValueError, Image.DecompressionBombError):
                width = height = 1024
            total += max(LEAST_PICTURE_TOKENS, width * height // PIXELS_PER_TOKEN)
    return total


#: Tool descriptions and calls are JSON, which packs fewer characters into a token.
TOOL_CHARS_PER_TOKEN = 3.5


def tool_tokens(messages: list, tools: list[dict] | None = None) -> int:
    """Room the tools offered, and those already called, take. ``estimate_tokens`` counts
    neither: both travel beside the text of the messages."""

    size = len(json.dumps(tools, default=str)) if tools else 0
    for message in messages:
        calls = getattr(message, "tool_calls", None)
        size += len(json.dumps(calls, default=str)) if calls else 0
    return int(size / TOOL_CHARS_PER_TOKEN)


def fit_context(required_tokens: int, limit: int) -> int:
    """Smallest step that holds the request, never above what the model supports."""
    for step in CONTEXT_STEPS:
        if step >= required_tokens:
            return min(step, limit)
    return limit


def context_check(
    estimate: dict, context_window: int | None, max_output_tokens: int | None
) -> dict:
    limit = context_window or DEFAULT_CONTEXT_WINDOW
    output = max_output_tokens or estimate["completion_tokens_estimate"]
    required = estimate["prompt_tokens_estimate"] + output
    exceeds = required > limit
    return {
        "context_window": limit,
        "required_tokens": required,
        "prompt_tokens": estimate["prompt_tokens_estimate"],
        "output_tokens": output,
        # What the provider is asked to allocate. Sending this instead of relying on the
        # provider default is what stops a long prompt being silently truncated to fit.
        "num_ctx": fit_context(required, limit),
        "exceeds": exceeds,
        "suggestion": (
            "Send less at a time, start a new chat, or choose another model." if exceeds else None
        ),
    }
