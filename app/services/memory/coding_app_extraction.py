"""Reading a message to Claude Code or Codex for memories, with that same program.

For the person whose only AI is a coding app: it is asked one plain question more, with their own
sign-in and out of their own plan, so only after they said yes (``choices.with_plan``). It sees
the message it was sent anyway and Neo's instruction, in an empty folder, without tools, settings
or a kept conversation. What comes back passes the same grounding and policy as any other answer.
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import time
from collections.abc import Sequence
from typing import Any

from app.core.config import get_settings
from app.services.memory import choices, outbound
from app.services.memory.chat_model_extraction import (
    ChatModelExtraction,
    json_object,
    local_model_ready,
)
from app.services.memory.extraction import ExtractionModelError, ExtractionProviderKind
from app.services.memory.settings import MemorySettings

_LOG = logging.getLogger("neo.memory.extraction")
_TIMEOUT_SECONDS = 120
#: A program that did not answer (its plan is used up, or it is signed out) is left alone this long.
_REST_SECONDS = 600.0
_rests_until: dict[str, float] = {}


def _claude(program: str, system: str) -> list[str]:
    return [
        program, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
        "--setting-sources", "", "--no-session-persistence", "--effort", "low",
        "--system-prompt", system,
    ]  # fmt: skip


def _codex(program: str, _system: str) -> list[str]:
    return [
        program, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
        "--ignore-rules", "-s", "read-only", "-c", 'model_reasoning_effort="low"',
    ]  # fmt: skip


def _claude_said(output: str) -> str:
    answer = json.loads(output)
    return "" if answer.get("is_error") else str(answer.get("result") or "")


def _codex_said(output: str) -> str:
    said = ""
    for line in output.splitlines():
        item = json.loads(line).get("item") if line.startswith("{") else None
        if isinstance(item, dict) and item.get("type") == "agent_message":
            said = str(item.get("text") or "")
    return said


#: The programs that can answer without touching anything, how they are asked and what they said.
_APPS = {"claude_code": (_claude, _claude_said), "codex": (_codex, _codex_said)}


def coding_app_reader(asked: str | None, settings: MemorySettings) -> CodingAppExtraction | None:
    """The coding app the message went to, if the person lets it and nothing here can read it."""

    if asked not in _APPS or not choices.with_plan() or local_model_ready(settings):
        return None
    from app.services.external_agents import detect

    program = detect.resolve_binary(asked)
    return CodingAppExtraction(asked, program) if program else None


def would_need_a_yes(engine: str) -> bool:
    """Whether nothing reads what is said to ``engine`` only because nobody was asked yet."""

    from app.services.memory.native_extraction import native_extraction_model, with_chat_model

    if engine not in _APPS or choices.everything()["read_with_plan"] is not None:
        return False
    settings = get_settings()
    return native_extraction_model(settings) is None and not local_model_ready(
        with_chat_model(MemorySettings.from_settings(settings))
    )


class CodingAppExtraction(ChatModelExtraction):
    provider_kind = ExtractionProviderKind.CODING_APP
    envelope_shape = "coding_app_two_stage_v1"

    def __init__(self, engine: str, program: str) -> None:
        super().__init__(engine, None)
        self._program = program

    def _chat_json(
        self, *, system: str, user: str, schema: dict[str, Any], forbidden_texts: Sequence[str]
    ) -> dict[str, Any]:
        from app.services.external_agents import detect, env
        from app.services.llm import LLMMessage

        if not choices.with_plan():  # taken back while this message was being read
            raise self._failed("coding_app_not_allowed")
        if time.monotonic() < _rests_until.get(self.model, 0.0):
            raise self._failed("coding_app_rests")
        self.call_count += 1
        shape = f"Answer only with JSON of this shape: {json.dumps(schema, ensure_ascii=False)}"
        told, asked = (
            message.content
            for message in outbound.for_remote(
                [
                    LLMMessage(role="system", content=f"{system}\n\n{shape}"),
                    LLMMessage(role="user", content=user),
                ]
            )
        )
        command, said = _APPS[self.model]
        its = detect.spec(self.model)
        with tempfile.TemporaryDirectory(prefix="neo-reads-") as empty:
            try:
                done = subprocess.run(  # noqa: S603 - Neo's own arguments; the text goes to stdin
                    command(self._program, told),
                    input=asked if self.model == "claude_code" else f"{told}\n\n{asked}",
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=_TIMEOUT_SECONDS, cwd=empty, check=False,
                    env=env.build_env(
                        home_env=its.home_env,
                        home_dir=str(getattr(get_settings(), its.home_setting, "") or ""),
                    ),
                )  # fmt: skip
            except subprocess.TimeoutExpired:
                raise self._rest("timeout") from None
            except OSError:
                raise self._rest("coding_app_not_started") from None
        try:
            answer = said(done.stdout) if done.returncode == 0 else ""
        except (ValueError, AttributeError):
            answer = ""
        if not answer:  # signed out, over its limit, or a version without these switches
            _LOG.info("coding_app_did_not_read engine=%s code=%s", self.model, done.returncode)
            raise self._rest("coding_app_failed")
        parsed = json_object(answer)
        if parsed is None:
            raise self._failed("malformed_model_json")
        return parsed

    def _rest(self, code: str) -> ExtractionModelError:
        _rests_until[self.model] = time.monotonic() + _REST_SECONDS
        return self._failed(code)
