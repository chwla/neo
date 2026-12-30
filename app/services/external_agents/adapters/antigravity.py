"""Antigravity: argv, and its ``stream-json`` stream translated into Neo events.

Written against recorded output of 1.6.6. Every line is ``{"event": NAME, NAME: {...}}``,
with three names: ``init``, ``step_update`` and ``result``. Two properties decide the code:

* **A step is identified by its index, not by an id.** ``step_update`` arrives repeatedly
  for the same ``step_index`` with ``state`` moving from ``ACTIVE`` to ``DONE`` or
  ``ERROR``, so the index is what correlates a tool call with its result. Neo's
  ``call_id`` is therefore synthesised from it rather than read.
* **Text and tool work share one event.** A step carrying ``text_delta`` is the agent
  talking; a step carrying ``tool_name`` is the agent doing. The text comes in pieces, and
  everywhere else in Neo one ``chunk`` is a finished passage, so it is held until its step ends.

The prompt goes in on stdin as a message in JSON. With ``-p`` it would stand in the command
line, which every program on the computer can read.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.services.agent_core import events
from app.services.external_agents.types import ExternalEvent, Invocation, InvocationContext

#: How a step ends. Anything else is still running.
_ENDED = frozenset({"DONE", "ERROR"})

#: It names every file with a link to its place on this computer, which no page may open.
_FILE_LINK = re.compile(r"\[([^\]\n]+)\]\(file://[^)\s]*\)")

#: Said with every request, or the model spends its first steps finding it out.
_LIMITS = (
    "In this project you can read, search and edit files. With your own tools you cannot run "
    "commands, open web pages or reach files outside the project, so do not try to. If something "
    "would have to be run, such as tests, say so at the end."
)


def build_argv(
    binary: str,
    *,
    resume_id: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    sandbox_args: list[str] | None = None,
) -> list[str]:
    """The command line for one turn. ``--dangerously-skip-permissions`` is never in it."""

    argv = [binary, "--input-format", "stream-json", "--output-format", "stream-json"]
    argv += sandbox_args or []
    if resume_id:
        argv += ["--conversation", resume_id]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    return argv


class Translator:
    """Turns Antigravity's JSONL into Neo events, correlating steps by index."""

    def __init__(self) -> None:
        self._open: set[str] = set()
        self._piece = ""
        self._said = ""

    def feed(self, record: dict[str, Any]) -> list[ExternalEvent]:
        kind = record.get("event")
        body = record.get(kind) if isinstance(kind, str) else None
        if not isinstance(body, dict):
            return []

        if kind == "init":
            conversation = body.get("conversation_id") or record.get("conversation_id")
            return [
                ExternalEvent(
                    type=events.RUN_STARTED,
                    payload={"objective": "", "executor": "antigravity"},
                    external_session_id=conversation,
                    meta={"conversation_id": conversation, "model": body.get("model")},
                )
            ]
        if kind == "step_update":
            return self._step(body)
        if kind == "result":
            return [*self._passage(), self._result(body)]
        return []

    def _passage(self) -> list[ExternalEvent]:
        """What it has said since the last one, as one passage."""

        said, self._piece = _FILE_LINK.sub(r"\1", self._piece).strip(), ""
        if not said:
            return []
        self._said = said
        return [
            ExternalEvent(
                type=events.CHUNK,
                payload={
                    "content": said,
                    "provider_name": "antigravity",
                    "route_name": "external",
                },
                final_text=said,
            )
        ]

    def _result(self, body: dict[str, Any]) -> ExternalEvent:
        status = str(body.get("status") or "")
        text = body.get("response") if isinstance(body.get("response"), str) else ""
        text = self._said or _FILE_LINK.sub(r"\1", text).strip()
        error = None
        if body.get("error") or status.upper() not in {"", "SUCCESS"}:
            error = str(body.get("error") or status)
        elif not text and body.get("denied_actions"):
            # It ends like this, without a word, when a step needs a yes nobody can give.
            error = (
                "Antigravity stopped at a step it is not allowed to take here: "
                f"{_denied(body['denied_actions'])}."
            )
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        meta = {
            "usage": usage or None,
            "num_turns": body.get("num_turns"),
            "conversation_id": body.get("conversation_id") or None,
            # Under the names the rest of Neo counts in, so an external turn's
            # totals mean the same thing as a local one's.
            "prompt_tokens": int(usage.get("input_tokens") or 0) or None,
            "completion_tokens": int(usage.get("output_tokens") or 0) or None,
        }
        return ExternalEvent(
            outcome="failed" if error else "completed",
            external_session_id=body.get("conversation_id") or None,
            final_text=text or None,
            meta={key: value for key, value in meta.items() if value is not None},
            error=error,
        )

    def _step(self, step: dict[str, Any]) -> list[ExternalEvent]:
        conversation = step.get("conversation_id") or None
        delta = step.get("text_delta")
        ended = str(step.get("state") or "").upper() in _ENDED
        if isinstance(delta, str) and delta:
            self._piece += delta
            return self._passage() if ended else []

        tool = step.get("tool_name")
        if not isinstance(tool, str) or not tool.strip():
            if ended and self._piece:
                return self._passage()
            # The first of these is the earliest sign of which conversation this is.
            return [
                ExternalEvent(
                    external_session_id=conversation, meta={"conversation_id": conversation}
                )
            ] if conversation and step.get("step_type") == "user_input" else []

        # What it says after a step is a new answer, not the end of the sentence before.
        out = self._passage()
        self._said = ""
        # No id on a step, so the index is the correlation key. Prefixed rather
        # than used bare: it shares a namespace with every other engine's ids in
        # the event log, and a lone "3" there would be indistinguishable.
        call_id = f"step-{step.get('step_index')}"
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        given = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}

        if call_id not in self._open:
            self._open.add(call_id)
            out.append(
                ExternalEvent(
                    type=events.TOOL_CALL,
                    payload={
                        "call_id": call_id,
                        "name": tool,
                        "arguments": given,
                        "summary": _summarize(tool, given),
                    },
                )
            )
        if ended:
            self._open.discard(call_id)
            wrong = info.get("error") or str(step.get("state")).upper() == "ERROR"
            out.append(
                ExternalEvent(
                    type=events.TOOL_RESULT,
                    payload={
                        "call_id": call_id,
                        "status": "error" if wrong else "ok",
                        "content": _output(info),
                    },
                )
            )
        return out


def _denied(actions: Any) -> str:
    named = {
        "read_file": "reading a file outside the project",
        "write_file": "changing a file outside the project",
        "command": "running a command",
        "read_url": "opening a web page",
        "execute_url": "using a web page",
        "mcp": "using a connected tool",
    }
    found = [
        named.get(str(one.get("action")), str(one.get("display_name") or one.get("action")))
        for one in (actions if isinstance(actions, list) else []) if isinstance(one, dict)
    ]
    return " and ".join(dict.fromkeys(found)) or "one that needs permission"


def _output(info: dict[str, Any]) -> str:
    error = info.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("type") or "")
    if isinstance(error, str) and error:
        return error
    output = info.get("output")
    return output if isinstance(output, str) else ""


def _summarize(tool: str, given: dict[str, Any]) -> str:
    for key in ("Path", "CommandLine", "Query", "Pattern", "Url", "DirectoryPath"):
        value = given.get(key)
        if isinstance(value, str) and value.strip():
            return f"{tool}: {' '.join(value.split())[:120]}"
    return tool


def translate(record: dict[str, Any]) -> list[ExternalEvent]:
    """Stateless single-record translation, for tests and one-off inspection."""

    return Translator().feed(record)


def invocation(context: InvocationContext) -> Invocation:
    """This CLI's command line and stream reader for one turn."""

    message = {"event": "user", "message": {"content": f"{context.prompt}\n\n{_LIMITS}"}}
    return Invocation(
        argv=build_argv(
            context.binary,
            resume_id=context.resume_id,
            model=context.model,
            effort=context.effort,
            sandbox_args=context.sandbox_args,
        ),
        translate=Translator().feed,
        session_id=None,
        stdin_text=json.dumps(message, ensure_ascii=False) + "\n",
    )


__all__ = ["Translator", "build_argv", "invocation", "translate"]
