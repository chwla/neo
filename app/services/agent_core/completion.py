"""Deciding whether the objective was actually met.

The loop calls this when the model produces a turn with no tool calls. That
signal means "the model stopped asking for things", and treating it as success
is how the previous design could report a finished run that had done nothing.

Two independent inputs decide the outcome: the model's own judgement about the
objective, and an evidence ledger built from tools that produce checkable
results. Only agreement between them yields ``verified_complete``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from app.services.agent_core.types import AgentSession, Evidence, StopVerdict
from app.services.llm import LLMMessage

_FENCE = re.compile(r"```(?:json)?\s*(.+?)\s*```", re.DOTALL | re.IGNORECASE)

_SYSTEM = (
    "You judge whether an objective has been completed. Answer with strict JSON only: "
    '{"complete": bool, "blocked": bool, "unmet_criteria": [string], "summary": string}. '
    "Judge only from the recorded actions and evidence supplied. Do not assume an action "
    "succeeded because it was attempted.\n"
    "complete=true only when the recorded actions actually accomplished the objective.\n"
    "Judge the user's requested scope. Do not add requirements. A request to create "
    "a file containing code does not by itself require running a test suite or compiling. "
    "A checked file save proves the content was saved, not that the program works. "
    "Missing optional tests alone must not restart a completed file task. "
    "If testing was requested, assess the actual test evidence.\n"
    "blocked=true ONLY when the agent cannot make further progress without something it "
    "cannot get by itself: user input, credentials, a missing repository, or a capability "
    "it does not have. Requested work that is unfinished or described but not performed "
    "is incomplete, so return complete=false, blocked=false "
    "and list what still needs doing in unmet_criteria."
)

#: Said on top of it when the run used the person's apps. A second email is worse than a check
#: that was too kind, so a step that was carried out is never asked for again.
_IN_APPS = (
    "\nEvery step listed as carried out in the user's apps has happened: a pressed “Send” means "
    "the message was sent, a pressed “Delete” that it is gone. Never list such a step in "
    "unmet_criteria, and do not ask for further proof of it.\n"
    "First fill in wanted: each thing the user asked to have changed, written, sent, pressed or "
    "calculated in an app, and the number of the step that did it. A step only did what it says. "
    "step is 0 when no step did it. For a question that only needs reading, wanted is []."
)

#: The same answer as a shape, for engines that can hold a model to one.
_SCHEMA = {
    "type": "object",
    "properties": {
        "complete": {"type": "boolean"},
        "blocked": {"type": "boolean"},
        "unmet_criteria": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "summary": {"type": "string"},
    },
    "required": ["complete", "blocked", "unmet_criteria", "summary"],
}

#: The answer about steps in apps begins with what was wanted and which step did it. Asked for
#: the verdict alone, a model believes an announcement ("I will open Notes and change it").
_APPS_SCHEMA = {
    **_SCHEMA,
    "properties": {
        "wanted": {
            "type": "array", "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {"what": {"type": "string"}, "step": {"type": "integer"}},
                "required": ["what", "step"],
            },
        },
        **_SCHEMA["properties"],
    },
    "required": ["wanted", *_SCHEMA["required"]],
}


def _not_done(decoded: dict[str, Any], in_apps: list[str]) -> list[str]:
    """What was wanted and no step did. Opening an app and scrolling change nothing."""

    acted = {
        number for number, step in enumerate(in_apps, 1)
        if not step.startswith(("Opened ", "Scrolled "))
    }
    missing = []
    for one in decoded.get("wanted") or []:
        what = str(one.get("what") or "").strip() if isinstance(one, dict) else ""
        if what and one.get("step") not in acted:
            missing.append(what)
    return missing


#: How many times a run may be told "you are not finished" before the loop gives
#: up on nudging it. One is help; more is a loop the user pays for.
MAX_ADJUDICATIONS = 1


def evidence_verdict(evidence: list[Evidence]) -> bool:
    """Whether the ledger supports a claim of success.

    The last record of each kind wins, so a test run that failed, was fixed and
    then passed verifies -- while a later regression correctly un-verifies an
    earlier pass. An empty ledger can never verify.
    """

    if not evidence:
        return False
    latest: dict[str, Evidence] = {}
    for item in evidence:
        latest[item.kind] = item
    if any(not item.passed for item in latest.values()):
        return False
    return any(item.passed for item in latest.values())


def _decode(content: str) -> dict[str, Any]:
    match = _FENCE.search(content)
    payload = match.group(1) if match else content
    start, end = payload.find("{"), payload.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in adjudication")
    decoded = json.loads(payload[start : end + 1])
    if not isinstance(decoded, dict):
        raise ValueError("adjudication was not an object")
    return decoded


class CompletionAdjudicator:
    def __init__(self, llm_factory: Callable[[], Any]) -> None:
        self.llm_factory = llm_factory

    def _prompt(
        self, session: AgentSession, transcript: list[LLMMessage], in_apps: list[str] | None
    ) -> str:
        ledger = (
            "\n".join(
                f"- {item.kind}: {'passed' if item.passed else 'FAILED'}: {item.detail}"
                for item in session.evidence
            )
            or "(no verification evidence was recorded)"
        )
        actions = (
            "\n".join(
                f"- {message.role}: {message.content[:300]}"
                for message in transcript[-12:]
                if message.role in {"assistant", "tool"} and message.content
            )
            or "(no actions recorded)"
        )
        todo = (
            "\n".join(f"- [{item.status}] {item.title}" for item in session.todo)
            or "(no checklist was used)"
        )
        return (
            f"Objective:\n{session.objective}\n\n"
            f"Checklist:\n{todo}\n\n"
            + ("Carried out in the user's apps:\n"
               + ("\n".join(f"{number}. {step}" for number, step in enumerate(in_apps, 1))
                  or "(nothing, Neo only looked)")
               + "\n\n" if in_apps is not None else "")
            + f"Recent actions:\n{actions}"
            # There is no such evidence for a step in an app, and "none" reads like a failure.
            + ("" if in_apps is not None and not session.evidence
               else f"\n\nVerification evidence:\n{ledger}")
        )

    def adjudicate(
        self, session: AgentSession, transcript: list[LLMMessage],
        in_apps: list[str] | None = None,
    ) -> StopVerdict:
        """``in_apps``: the steps the run took in the person's apps, one line each. Empty when it
        only looked, None when it used no app."""

        verified = evidence_verdict(session.evidence)
        try:
            result = self.llm_factory().chat_with_metadata(
                [
                    LLMMessage(
                        role="system",
                        content=_SYSTEM + (_IN_APPS if in_apps is not None else ""),
                    ),
                    LLMMessage(
                        role="user", content=self._prompt(session, transcript, in_apps)
                    ),
                ],
                temperature=0.0,
                num_predict=600 if in_apps is not None else 400,
                json_schema=_APPS_SCHEMA if in_apps is not None else _SCHEMA,
            )
            decoded = _decode(result.content)
        except Exception:
            # The work already happened, so it is not thrown away -- but
            # "verified" means the evidence *and* the objective agree, and with
            # no adjudication there is nothing to agree with. Passing tests prove
            # tests pass, not that the objective was met, so this degrades rather
            # than letting an outage upgrade the outcome.
            return StopVerdict(
                stop_reason="unverified_complete",
                summary=session.summary or "Neo could not verify that the request was completed.",
            )

        blocked = bool(decoded.get("blocked"))
        complete = bool(decoded.get("complete"))
        summary = str(decoded.get("summary") or "").strip() or (
            "Neo finished." if complete else "Neo could not tell whether everything was done."
        )
        unmet = [str(item) for item in (decoded.get("unmet_criteria") or []) if str(item).strip()]

        if in_apps is not None and complete and (missing := _not_done(decoded, in_apps)):
            complete, unmet, summary = False, missing, "Not done: " + "; ".join(missing)
        if blocked:
            return StopVerdict(stop_reason="blocked", summary=summary, unmet_criteria=unmet)
        if complete:
            return StopVerdict(
                stop_reason="verified_complete" if verified else "unverified_complete",
                summary=summary,
            )
        if session.adjudications < MAX_ADJUDICATIONS:
            return StopVerdict(
                stop_reason="unverified_complete",
                summary=summary,
                continue_working=True,
                unmet_criteria=unmet or ["The objective does not appear to be complete yet."],
            )
        return StopVerdict(stop_reason="incomplete", summary=summary, unmet_criteria=unmet)
