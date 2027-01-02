"""Choosing which of a person's own plans does a task, and moving on when one runs out.

"Automatic" is a choice in the engine picker like any other. Before a task Neo looks at
the plans that can do it and at how much of each is left:

* a plan already at work in this chat keeps it while it has room, because it knows the
  conversation and starting again somewhere else costs allowance;
* otherwise the plan with the most left takes it, one that can run commands first;
* a plan that is used up or signed out is passed over, and when that happens in the
  middle of a task the next one carries on from the work already in the folder;
* when none is left, Neo does it with its own model.

Each vendor's limit is respected: a plan that says it is used up is left alone until it
resets. There is one account per vendor, the one the person signed in to. Every choice is
written into the transcript with its reason, and picking an engine by name turns all of
this off.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from app.services.agent_core import events, store
from app.services.agent_core.tools import computer
from app.services.agent_core.workspace import repo_root
from app.services.external_agents import (
    compat,
    detect,
    own_sandbox,
    service,
    snapshot,
    usage,
)
from app.services.external_agents.preflight import _is_guest_session
from app.services.external_agents.types import ExternalAgentError, RunOutcome

_LOG = logging.getLogger(__name__)

AUTO = "auto"
NEO = "neo"

#: Below this a plan hands over to one with more left, even in the middle of a chat.
ROOM_PERCENT = 15.0
#: What an engine that reports no figures counts as: tried, but after one known to be full.
UNKNOWN_PERCENT = 50.0

#: How the programs say that a plan is used up. Wording, not codes: neither gives a code
#: that survives into its output. A miss costs nothing but the hand-over.
_USED_UP = re.compile(
    r"\b(?:usage|rate|session|weekly|daily|monthly|hourly|5-hour|message)\s+limit\b"
    r"|\blimit (?:reached|exceeded)\b|\b(?:hit|reached|exceeded) your\b.{0,40}\blimit\b"
    r"|\bquota\b|\btoo many requests\b|\bout of (?:credits|usage)\b",
    re.IGNORECASE,
)
_SIGNED_OUT = re.compile(
    r"\bnot (?:logged|signed) in\b|\bplease (?:run /login|log in|sign in)\b"
    r"|\b(?:session|token) (?:has )?expired\b|\bunauthori[sz]ed\b|\binvalid authentication\b",
    re.IGNORECASE,
)

#: Set in the program's own settings, and refused by the service (``adapters.codex``).
_MODEL_REFUSED = re.compile(r"\bmodel is not supported when using codex\b", re.IGNORECASE)

_CONTINUE = (
    "Another assistant started this task and could not finish it. What it did is in the "
    "project folder already. Look at that first, keep what is right, and finish the task."
)
_CONTINUE_IN_APPS = (
    "Another assistant started this task and could not finish it. What it did is in the "
    "person's apps already. Look at them first, do nothing a second time, and finish the task."
)


_ONLY_LOOKS = computer.LOOKS


@dataclass(frozen=True)
class Choice:
    executor: str
    name: str
    why: str
    left: float | None = None


def _left(executor: str) -> float | None:
    """How much of a plan is left, by its fullest window; None when nobody knows."""

    windows = usage.snapshot(executor).get("windows") or []
    if not windows:
        return None
    # A plan may count groups of models apart, each with limits of its own. It has room as
    # long as one of them has.
    groups: dict[str | None, float] = {}
    for window in windows:
        group = window.get("group")
        groups[group] = max(groups.get(group, 0.0), float(window["used_percent"]))
    return max(0.0, 100.0 - min(groups.values()))


def _able(executor: str, mode: str) -> bool:
    spec = detect.spec(executor)
    if spec is None or (mode == "plan" and not spec.capabilities.plan_mode):
        return False
    return bool(detect.status(executor).get("available")) and compat.load(executor) is not None


def _why(name: str, left: float | None, staying: bool) -> str:
    if left is None:
        return f"{name} is ready"
    amount = f"{round(left)}% of its plan is left"
    return f"{name} already knows this chat, and {amount}" if staying else f"{amount}"


def choices(*, mode: str, current: str | None = None) -> list[Choice]:
    """The plans that can do this now, best first. Empty when there is none."""

    ranked: list[tuple[float, int, Choice]] = []
    for position, (executor, spec) in enumerate(detect.SPECS.items()):
        if not _able(executor, mode):
            continue
        left = _left(executor)
        if left is not None and left <= 0:
            continue
        known = UNKNOWN_PERCENT if left is None else left
        staying = executor == current and known >= ROOM_PERCENT
        # One that cannot run anything comes after those that can, as long as they have room.
        able = mode == "plan" or own_sandbox.runs_commands(executor)
        score = known + (1000 if staying else 0) + (500 if able and known >= ROOM_PERCENT else 0)
        choice = Choice(executor, spec.name, _why(spec.name, left, staying), left)
        ranked.append((-score, position, choice))
    return [choice for _, _, choice in sorted(ranked, key=lambda item: item[:2])]


def last_used(chat_id: str | None, *, before: str | None = None) -> str | None:
    """The engine that last worked in this chat, not counting the session ``before``."""

    if not chat_id:
        return None
    for row in store.list_sessions(chat_id=chat_id, limit=10):
        if row.get("id") != before and row.get("executor") in detect.SPECS:
            return str(row["executor"])
    return None


def worked_last(run: dict) -> str:
    """The engine a task ended with. One that hands over keeps the name of its first."""

    now = str((run.get("handoff") or {}).get("executor") or "")
    return now if now in detect.SPECS else str(run.get("executor") or "")


def just_ran_out(chat_id: str | None, *, before: str | None = None) -> str | None:
    """The engine whose plan ended this chat's last task, until that plan has room again. The
    figures can be older than that end, and then it would look as if there were some left."""

    rows = store.list_sessions(chat_id=chat_id, limit=2) if chat_id else []
    last = next((row for row in rows if row.get("id") != before), None)
    if last is None or last.get("status") != "failed" or last.get("executor") not in detect.SPECS:
        return None
    if not used_up(f"{last.get('error') or ''}\n{last.get('summary') or ''}"):
        return None
    who = worked_last(last)
    again = usage.free_again(who)
    return who if again is not None and again > time.time() else None


def first(
    *, mode: str, chat_id: str | None, repo_id: str | None, apps: bool = False
) -> str:
    """Who starts: an engine, or Neo when no plan can take this.

    ``apps``: the task is in the person's apps, which needs no project.
    """

    from app.services import chat_prefs

    if _is_guest_session() or not chat_prefs.external_agents_enabled():
        return NEO
    if not repo_id and not apps:
        return NEO
    try:
        if repo_id:
            snapshot.ensure_git_worktree(repo_root(repo_id))
    except Exception:  # Neo can work in a folder the engines cannot
        return NEO
    out = just_ran_out(chat_id)
    found = _fit(choices(mode=mode, current=last_used(chat_id)), mode, apps)
    return next((one.executor for one in found if one.executor != out), NEO)


def apps_blocked(
    executor: str, *, mode: str = "normal", chat_id: int | None = None, repo_id: str | None = None
) -> str:
    """Why whoever does such a task may not use the person's apps, or nothing."""

    from app.services.computer import service as computer

    if executor == "auto":
        executor = first(mode=mode, chat_id=chat_id, repo_id=repo_id, apps=True)
    return computer.blocked("" if executor == NEO else executor)


def _fit(found: list[Choice], mode: str, apps: bool) -> list[Choice]:
    """Only those that can use the person's apps, where the task is in them."""

    from app.services.computer import lend

    return [one for one in found if lend.possible(one.executor, mode)] if apps else found


def used_up(reason: str) -> bool:
    return bool(_USED_UP.search(reason))


def moves_on(executor: str, reason: str) -> str | None:
    """Why another plan should take over, or None when this failure is the task's own."""

    if _USED_UP.search(reason):
        return "its plan is used up for now"
    if _SIGNED_OUT.search(reason):
        return "it is signed out"
    if _MODEL_REFUSED.search(reason):
        return "it can’t use the model that is set for it"
    if not detect.status(executor).get("available"):
        return "it is not available any more"
    return None


def _work_so_far(session_id: str, executor: str) -> str | None:
    """The last things the engine said, without its own notice about the limit."""

    said = [
        str(event.get("content") or "").strip()
        for event in store.list_events(session_id, limit=5000)
        if event.get("type") == events.CHUNK
    ]
    said = [text for text in said if text and not _USED_UP.search(text[:200])]
    return "\n\n".join(said[-3:])[-4000:] or None


def _steps(session_id: str) -> list[str]:
    """What was done in the person's apps so far, as Neo wrote it down then, in order."""

    said: dict[str, str] = {}
    done = []
    for event in store.list_events(session_id, limit=5000):
        call_id, name = str(event.get("call_id") or ""), event.get("name")
        if name not in computer.NAMES or name in _ONLY_LOOKS:
            continue
        if event.get("type") == events.TOOL_CALL:
            said[call_id] = str(event.get("summary") or name)
        elif event.get("type") == events.TOOL_RESULT and event.get("status") == "ok":
            done.append(said.get(call_id, str(name))[:200])
    return done[-30:]


def _carry_on(session_id: str, in_folder: bool) -> str:
    """What the next assistant is told. What was typed or read stays out of it: the person
    allowed the one before to see their app, and this one has to ask for itself."""

    apps = bool(_steps(session_id))
    return "\n".join(
        text for text, holds in ((_CONTINUE, in_folder), (_CONTINUE_IN_APPS, apps or not in_folder))
        if holds
    )


def taken_over(session_id: str, in_folder: bool) -> str | None:
    """What Neo's own model is told when it goes on with a task that an engine began."""

    if not any(
        event.get("type") == service.STEP_STARTED
        for event in store.list_events(session_id, limit=5000)
    ):
        return None
    done = _steps(session_id)
    told = _carry_on(session_id, in_folder)
    if done:
        told += "\nDone so far:\n" + "\n".join(f"- {step}" for step in done)
    return told


def _say(session_id: str, text: str, **more) -> None:
    store.append_event(session_id, events.STATUS, {"content": text, **more})


def run_auto(session_id: str, objective: str) -> RunOutcome | None:
    """Do the task with the best plan, and with the next when one runs out.

    ``None`` means no plan is left and Neo should do it with its own model.
    """

    session = store.get_session(session_id) or {}
    mode = str(session.get("mode") or "normal")
    # Without a project the task is in the person's apps, and there is nothing to compare.
    repo_id = session.get("repo_id")
    apps = not repo_id or bool((session.get("handoff") or {}).get("apps"))
    before = snapshot.capture(repo_root(repo_id)) if repo_id else None
    tried: set[str] = {just_ran_out(session.get("chat_id"), before=session_id) or ""}
    current = last_used(session.get("chat_id"), before=session_id)
    previous_name: str | None = None
    done: str | None = None

    while True:
        usage.clear_cache()
        found = _fit(choices(mode=mode, current=current), mode, apps)
        found = [choice for choice in found if choice.executor not in tried]
        if (store.get_session(session_id) or {}).get("status") == "cancelled":
            return RunOutcome(outcome="failed", cancelled=True)  # Stop, while it was looking
        if not found:
            _say(session_id, "None of your plans can take this now, so Neo is doing it itself.")
            # Queued again, because that is where Neo's own loop starts from. This
            # worker still holds the session's lease, so nothing else can take it.
            store.update_session(
                session_id, {"executor": NEO, "handoff": None, "status": "queued"}
            )
            return None
        choice = found[0]
        tried.add(choice.executor)
        store.update_session(session_id, {"executor": choice.executor})
        store.append_event(
            session_id,
            service.STEP_STARTED,
            {
                "executor": choice.executor,
                "name": choice.name,
                "role": "Continue" if previous_name else "Automatic",
                "why": choice.why,
                "index": len(tried) - 2,
            },
        )
        _say(session_id, f"Using {choice.name}: {choice.why}.", executor=choice.executor)
        try:
            outcome = service.run_step(
                session_id,
                executor=choice.executor,
                objective=objective,
                mode=mode,
                instructions=_carry_on(session_id, bool(repo_id)) if previous_name else "",
                previous_answer=done,
                previous_executor_name=previous_name,
                pre_state=before,
            )
        except ExternalAgentError as exc:
            outcome = RunOutcome(outcome="failed", error=str(exc))
        if outcome.outcome != "failed" or outcome.cancelled:
            return outcome
        if (store.get_session(session_id) or {}).get("status") == "cancelled":
            outcome.cancelled = True
            return outcome
        reason = moves_on(choice.executor, f"{outcome.error or ''}\n{outcome.final_text or ''}")
        if reason is None:
            return outcome
        _LOG.info("external_auto_moved_on session=%s from=%s", session_id, choice.executor)
        _say(session_id, f"{choice.name} stopped: {reason}.", executor=choice.executor)
        done = _work_so_far(session_id, choice.executor) or done
        previous_name = choice.name


__all__ = [
    "AUTO", "NEO", "Choice", "choices", "first", "last_used", "moves_on", "run_auto", "used_up",
]
