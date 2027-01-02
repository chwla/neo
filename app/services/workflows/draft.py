"""Turns "every morning, look up the news and save it" into steps the person can check."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError

from app.services.llm import LLMMessage
from app.services.provider_runtime.errors import ProviderFailure, classify, user_message
from app.services.search.intent import is_explicit_web_command
from app.services.workflows.types import MAX_STEPS, Schedule, Step, WorkflowDraft

_LOG = logging.getLogger(__name__)

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_KINDS = ("ask", "web", "app", "project", "note", "pause")

#: Offered only to someone who has connected a folder. Without one the step could not run,
#: and a small model reaches for it when somebody plans their meals.
_PROJECT_KIND = (
    "- project: change or run files in the person's own project folder. Only for work on "
    "files or code.\n"
)

#: Offered only where Neo can use the computer's apps.
_APP_KIND = (
    "- app: use an app on the person's own computer, such as reading what is in Mail or adding "
    "to Reminders. Only when they name an app or something that is in one. The text names the "
    "app and says what to do in it.\n"
)

_SYSTEM = (
    "You turn a description of a routine into a short list of steps. Answer with JSON only.\n"
    "Each step has a kind and a text. The steps run in order in one conversation, so a later "
    "step can use what an earlier one found.\n"
    "Kinds:\n"
    "- web: look something up on the internet. The text says what to look up.\n"
    "- ask: think, write, compare, summarise or translate. The text is the instruction.\n"
    + _APP_KIND
    + _PROJECT_KIND
    + "- note: save the last answer as a note. The text is a short title.\n"
    "- pause: wait for the person's OK. Only when they ask to check or approve something.\n"
    "Rules: use as few steps as the description needs, usually two to four. Add nothing the "
    "person did not ask for. Write the texts in the person's language, as complete "
    "instructions that can be understood without the description. Keep every detail they "
    "gave: names, places, amounts, lengths.\n"
    "repeats: true only when the person wants this done again and again, such as every day or "
    "each Monday. A date the task is about, such as next weekend, does not make it repeat.\n"
    'days and time: only when repeats is true. "Every day" is all seven days, "weekdays" is '
    "Monday to Friday. time is 24-hour HH:MM; morning without a time is 08:00, evening is "
    "18:00.\n"
    "name: two to five words.\n\n"
    "Example. Every weekday at 9 check the exchange rate of the euro and tell me in one "
    "sentence if it went up, and keep it\n"
    '{"name": "Euro check", "steps": [{"kind": "web", "text": "Look up today\'s exchange rate '
    'of the euro and yesterday\'s"}, {"kind": "ask", "text": "Say in one sentence whether the '
    'euro went up or down since yesterday"}, {"kind": "note", "text": "Euro check"}], '
    '"repeats": true, "days": ["monday", "tuesday", "wednesday", "thursday", "friday"], '
    '"time": "09:00"}\n\n'
    "Example. Write a cover letter for a baker, let me read it, then shorten it to 100 words\n"
    '{"name": "Cover letter", "steps": [{"kind": "ask", "text": "Write a cover letter for a '
    'job as a baker"}, {"kind": "pause", "text": "Read the letter before it is shortened"}, '
    '{"kind": "ask", "text": "Shorten the cover letter to 100 words"}], "repeats": false, '
    '"days": [], "time": ""}\n\n'
    "Example. Suggest five cheap gifts for my brother who likes chess, for next Friday\n"
    '{"name": "Gift ideas", "steps": [{"kind": "ask", "text": "Suggest five cheap gifts for my '
    'brother who likes chess, for next Friday"}], "repeats": false, "days": [], "time": ""}'
)

_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(_KINDS)},
                    "text": {"type": "string"},
                },
                "required": ["kind", "text"],
            },
        },
        "repeats": {"type": "boolean"},
        "days": {"type": "array", "items": {"type": "string", "enum": list(_DAYS)}},
        "time": {"type": "string"},
    },
    "required": ["name", "steps", "repeats", "days", "time"],
}


def plain(words: str) -> WorkflowDraft:
    """The person's own words as a single step, for when no model could make more of them."""

    words = words.strip()
    kind = "web" if is_explicit_web_command(words) else "ask"
    name = " ".join(words.split()[:5])[:60] or "New workflow"
    return WorkflowDraft(name=name, steps=[Step(kind=kind, text=words[:4000])])


def _read(answer: str, timezone: str, missing: set[str]) -> WorkflowDraft:
    found = re.search(r"\{.*\}", answer, re.DOTALL)
    data = json.loads(found.group(0) if found else answer)
    steps: list[Step] = []
    for item in data["steps"][:MAX_STEPS]:
        try:
            kind = "ask" if item["kind"] in missing else item["kind"]
            steps.append(Step(kind=kind, text=str(item.get("text") or "")))
        except (ValidationError, KeyError, TypeError):
            continue
    # Nothing has been said yet that a note could keep.
    while steps and steps[0].kind == "note":
        steps.pop(0)
    days = [_DAYS.index(day) for day in data.get("days") or [] if day in _DAYS]
    schedule = None
    if days and data.get("repeats") is not False:
        try:
            schedule = Schedule(days=days, time=str(data.get("time") or "08:00"), timezone=timezone)
        except ValidationError:
            schedule = Schedule(days=days, time="08:00", timezone=timezone)
    return WorkflowDraft(name=str(data["name"])[:80], steps=steps, schedule=schedule)


def _told(exc: Exception, ai: Any) -> str:
    """What the person reads of a failed request: a sentence of Neo's, never the error's own."""

    if isinstance(exc, ProviderFailure):
        return str(exc)
    try:
        kind = ai.service.get_provider(ai.route["provider_id"])["provider_type"]
    except Exception:  # noqa: BLE001 - only for the name in the sentence
        kind = ""
    return user_message(classify(exc), kind)


def draft(
    words: str,
    *,
    timezone: str = "UTC",
    projects: bool = True,
    apps: bool = True,
    client: Callable[[], Any] | None = None,
) -> tuple[WorkflowDraft, bool, str]:
    """The steps for ``words``, whether a model worked them out, and if none could be asked,
    why. Nothing is saved."""

    if client is None:
        from app.services.llm_registry.router import get_routed_client

        def client() -> Any:
            return get_routed_client("chat", num_predict=900, timeout=90)

    system, missing = _SYSTEM, set()
    for kind, offered, line in (("project", projects, _PROJECT_KIND), ("app", apps, _APP_KIND)):
        if not offered:
            system, missing = system.replace(line, ""), missing | {kind}
    messages = [
        LLMMessage(role="system", content=system),
        LLMMessage(role="user", content=words.strip()),
    ]
    # A small model now and then leaves out a bracket. Asked again a little less strictly,
    # it nearly always gets it right.
    ai = None
    for temperature in (0.0, 0.4):
        try:
            ai = client()
            result = ai.chat_with_metadata(
                messages, temperature=temperature, num_predict=900, json_schema=_SCHEMA
            )
        except Exception as exc:
            _LOG.info("workflow_draft_no_model reason=%s", type(exc).__name__)
            return plain(words), False, _told(exc, ai)
        try:
            return _read(result.content, timezone, missing), True, ""
        except (ValueError, KeyError, TypeError) as exc:
            _LOG.info("workflow_draft_unreadable reason=%s", type(exc).__name__)
    return plain(words), False, ""
