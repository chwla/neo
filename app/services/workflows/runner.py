"""Plays workflows, one step after another.

A run is a conversation: each step is sent into one chat as a message, exactly as if the
person had typed it. Search, memory, approvals, the queue and the choice of engine therefore
work in a workflow as they do in a chat, and the person can read along and carry on there.

One thread moves every run along. What a run is doing is in the database and never only in
memory, and each step is sent under an id of its own, so a restart picks a run up where it was
and never does a step twice.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services import chat_events, waiting
from app.services.profile_accounts import database_url_for, every_profile, profile_database
from app.services.workflows import store
from app.services.workflows.types import CHAT_DELETED, Run

_LOG = logging.getLogger(__name__)

#: How often to look while something runs, and while nothing does.
BUSY_SECONDS = 1.0
IDLE_SECONDS = 20.0

_started = threading.Event()
_wake = threading.Event()
#: Guest profiles are in no list, so a guest who starts a run is remembered here.
_guests: dict[str, dict] = {}


class _Stopped(Exception):
    """The run was stopped while its next step was being started."""


def nudge(profile: dict) -> None:
    """Look now rather than at the next round: this profile has something to do."""

    if profile.get("is_guest"):
        _guests[profile["id"]] = profile
    _wake.set()


def request_id(run: Run) -> str:
    """The id a step is sent under. The same step is never sent twice."""

    return f"workflow-{run.id}-{run.step}-{run.attempt}"


def _today(run: Run) -> str:
    local = run.created_at.astimezone(ZoneInfo(run.timezone))
    return f"{local.day} {local:%B %Y}"


def _tell(run: Run, event: str) -> None:
    """Say it in the run's chat log, which an open page is listening to."""

    if run.chat_id is not None:
        chat_events.append(run.chat_id, event, {"workflow": run.name})


def _works_with_what_is_there(run: Run) -> bool:
    """Whether a step is about what the steps before it found, and must not look elsewhere.

    "Sum up the newest messages" after a step that read them went to the web, and a summary of
    news about a messaging app was saved as the person's mail. Looking something up is a step
    of its own, or says so.
    """

    from app.services.search.intent import is_explicit_web_command

    now = run.steps[run.step]
    return now.kind == "ask" and not is_explicit_web_command(now.text) and any(
        step.kind in {"ask", "web", "app", "project"} for step in run.steps[: run.step]
    )


def _begin(profile: dict, run: Run) -> str:
    """Send the current step into the run's chat. Returns what to watch."""

    from app.api.routes import chat as chats
    from app.db.session import SessionLocal
    from app.repositories.app_store import AppStore
    from app.services.search.intent import is_explicit_web_command

    step = run.steps[run.step]
    text = step.text
    if step.kind == "web" and not is_explicit_web_command(text):
        text = f"Search the web: {text}"
    message = {"prompt": text, "mode": "chat", "client_request_id": request_id(run)}
    agent = step.kind in {"project", "app"}
    if agent:
        # An empty folder is none: a folder an earlier step worked in is not for this one.
        message |= {"mode": "agent", "executor": "auto", "repo_id": step.repo_id or ""}
    else:
        message["timezone"] = run.timezone
    payload = chats.ChatSendRequest(**message)

    db = SessionLocal()
    try:
        app_store = AppStore(db)
        from app.services.agent_core import copies

        if run.chat_id is not None and copies.of_chat(run.chat_id):
            raise HTTPException(400, "A workflow cannot use a chat's copy.")
        with chats._CHAT_CREATION_LOCK:
            if run.chat_id is None:
                chat = app_store.create_chat(title=run.name)
                db.commit()
                run.chat_id = chat.id
                if not store.update_run(run, chat_id=chat.id):
                    raise _Stopped
        if agent:
            chat = chats._get_required_chat(app_store, run.chat_id)
            started = chats._start_agent_turn(
                app_store, chat, payload, apps=step.kind == "app", workflow=True
            )
            return f"session:{started.agent_session_id}"
        generation = chats._start_chat_generation(
            profile, app_store, run.chat_id, payload, offline=_works_with_what_is_there(run)
        )
        return f"generation:{generation.id}"
    finally:
        db.close()


def _look(profile: dict, run: Run) -> tuple[str, str | None]:
    """How the current step is doing: working, asks, done, failed or stopped, and why."""

    kind, _, identifier = (run.working or "").partition(":")
    from app.api.routes import chat as chats

    if kind == "session":
        from app.services.agent_core import store as agent_store

        session = agent_store.get_session(identifier)
        if session is None:
            return "stopped", CHAT_DELETED
        status = session.get("status")
        if status == "waiting_approval":
            return "asks", "Neo needs your OK in the conversation."
        if status in {"queued", "running"}:
            chats._pump_turn_queue(profile)
            return "working", None
        if status == "cancelled":
            return "stopped", None
        if status == "interrupted":
            return "failed", "Neo was closed while this step was running."
        if session.get("stop_reason") in {"verified_complete", "unverified_complete"}:
            return "done", None
        why = session.get("summary") or session.get("error") or "This step failed."
        if session.get("stop_reason") == "incomplete":
            why = f"Neo may not have finished this step. {why}"
        return "failed", why

    from app.db.session import SessionLocal
    from app.models.chat import ChatGeneration
    from app.repositories.app_store import AppStore

    db = SessionLocal()
    try:
        generation = db.get(ChatGeneration, identifier)
        if generation is None:
            return "stopped", CHAT_DELETED
        if generation.status in {"queued", "running"}:
            chats._recover_generation(profile, AppStore(db), generation)
            return "working", None
        if generation.status == "completed":
            return "done", None
        if generation.status == "cancelled":
            return "stopped", None
        return "failed", generation.error or "Neo could not answer this step."
    finally:
        db.close()


def _cannot_use_apps() -> tuple[str, str] | None:
    """Why a step in an app cannot start: "failed", or "wait" when that passes by itself."""

    from app.services.computer import choices
    from app.services.computer import service as computer
    from app.services.computer.client import ComputerError
    from app.services.external_agents import auto

    if reason := computer.unsupported():
        return "failed", reason
    if not computer.enabled():
        return "failed", (
            "Neo may not use this computer yet. Switch it on in Settings, under Your computer, "
            "then try again."
        )
    if choices.paused_until():
        return "wait", "Waiting until your pause for using this computer ends."
    if why := auto.apps_blocked("auto"):
        return "failed", why
    try:
        state = computer.COMPUTER.permissions()
        if state.get("locked"):
            return "wait", "Waiting until this computer is unlocked."
        if not state["control"]:
            return "failed", (
                "This computer has to allow it too. Settings, under Your computer, shows how. "
                "Then try again."
            )
    except ComputerError as exc:
        return "failed", str(exc)
    return None


def _keep_as_note(run: Run) -> None:
    """Save the last answer in the run's chat as a note, once."""

    from app.services.notes.service import NotesService
    from app.services.notes.types import NoteCreate

    answer = store.last_answer(run.chat_id)
    if not answer:
        raise HTTPException(status_code=409, detail="There is no answer to save yet.")
    title = run.steps[run.step].text or run.name
    NotesService().create(
        NoteCreate(
            title=f"{title}, {_today(run)}",
            body=answer,
            source_type="chat",
            source_id=str(run.chat_id),
            source_title=run.name,
            write_id=request_id(run),
        )
    )


def _next(run: Run) -> bool:
    """Go on to the next step, or finish. True when there is a next step to do."""

    last = run.step + 1 >= len(run.steps)
    answer = store.last_answer(run.chat_id) if run.working else run.answer
    moved = store.update_run(
        run,
        answer=answer[: store.KEEP_ANSWER] if answer else None,
        step=run.step + 1,
        status="done" if last else "running",
        working=None,
        message=None,
        attempt=0,
    )
    if moved and last:
        _tell(run, "workflow.done")
    return moved and not last


def _advance(profile: dict, run: Run) -> bool:
    """Do what can be done for a run now. True when the next step can start at once."""

    step = run.steps[run.step]
    if run.working is not None:
        state, message = _look(profile, run)
        if state == "done":
            return _next(run)
        if state in {"failed", "stopped"}:
            store.update_run(run, status=state, message=message)
        elif message != run.message:
            store.update_run(run, message=message)
        return False
    if step.kind == "pause":
        if store.update_run(run, status="waiting", message=step.text or "Ready to go on?"):
            _tell(run, "workflow.waiting")
        return False
    if step.kind == "note":
        _keep_as_note(run)
        return _next(run)
    if step.kind == "app" and (held := _cannot_use_apps()):
        state, message = held
        if state == "failed":
            store.update_run(run, status="failed", message=message)
        elif message != run.message:
            store.update_run(run, message=message)
        return False
    working = _begin(profile, run)
    if not store.update_run(run, working=working, message=None):
        # Stopped in the moment between the two: the step must not run on by itself.
        run.working = working
        _stop_work(profile, run)
    return False


def advance(profile: dict, run_id: str) -> None:
    """Move one run along as far as it goes now. Call inside the profile's database."""

    while (run := store.get_run(run_id)) is not None and run.status == "running":
        try:
            if not _advance(profile, run):
                return
        except _Stopped:
            return
        except HTTPException as exc:
            if exc.status_code == 409 and run.steps[run.step].kind != "note":
                # Someone is writing in this chat. Their turn first, then this step.
                store.update_run(run, message="Waiting for the reply in this conversation.")
                return
            store.update_run(run, status="failed", message=str(exc.detail))
            return
        except Exception:
            _LOG.exception("workflow_step_failed run=%s step=%s", run.id, run.step)
            store.update_run(run, status="failed", message="Something went wrong in this step.")
            return


def _stop_work(profile: dict, run: Run) -> None:
    kind, _, identifier = (run.working or "").partition(":")
    if not identifier:
        return
    from app.api.routes import chat as chats

    if kind == "session":
        from app.services.agent_core.service import AgentCoreService

        AgentCoreService().cancel(identifier)
        chats._pump_turn_queue(profile)
        return
    from app.db.session import SessionLocal
    from app.models.chat import ChatGeneration
    from app.repositories.app_store import AppStore

    db = SessionLocal()
    try:
        generation = db.get(ChatGeneration, identifier)
        if generation is not None:
            chats._stop_generation(profile, AppStore(db), generation)
    finally:
        db.close()


def forget(profile: dict, workflow_id: str) -> bool:
    """Delete a workflow, and stop what a run of it is doing."""

    deleted, going = store.delete_workflow(workflow_id)
    for run in going:
        _stop_work(profile, run)
    return deleted


def stop(profile: dict, run_id: str) -> Run | None:
    """Stop a run and whatever it is doing."""

    for _ in range(5):
        run = store.get_run(run_id)
        if run is None or run.status not in {"running", "waiting"}:
            break
        if store.update_run(run, status="stopped", message=None):
            _stop_work(profile, store.get_run(run_id) or run)
            break
    return store.get_run(run_id)


class MovedOn(Exception):
    """The run is not at the step any more that the person was shown."""


def go_on(
    profile: dict, run_id: str, step: int | None = None, status: str | None = None
) -> Run | None:
    """The person's OK at a pause, or another try at a step that failed or was stopped.

    ``step`` and ``status`` are what they saw: an OK from an old page is not one for a later
    pause, and neither is another try."""

    run = store.get_run(run_id)
    if run is None:
        return None
    if (step is not None and step != run.step) or (status is not None and status != run.status):
        raise MovedOn
    if run.status == "waiting":
        _next(run)
    elif run.chat_id is None and run.step:
        pass  # what the steps before this one found is gone: only a new run can do it again
    elif run.status in {"failed", "stopped"}:
        store.update_run(
            run, status="running", working=None, message=None, attempt=run.attempt + 1
        )
    nudge(profile)
    return store.get_run(run_id)


def tick() -> bool:
    """Look at every profile once. True while a run is being worked on."""

    busy = False
    for profile in [*every_profile(), *_guests.values()]:
        guest = bool(profile["is_guest"])
        url = database_url_for(profile["id"], guest=guest)
        # Checked rather than opened: opening would leave an empty file behind for a
        # profile that has none yet, or has just been deleted.
        if not Path(url.replace("sqlite:///", "", 1)).exists():
            _guests.pop(profile["id"], None)
            continue
        try:
            with profile_database(profile["id"], guest=guest):
                now = datetime.now(UTC)
                if waiting.due(now.timestamp()):  # a task whose plan has room again
                    from app.api.routes import chat as chats

                    chats._pump_turn_queue(profile)
                if not store.anything_to_do(now):
                    continue
                for workflow in store.due_workflows(now):
                    if workflow.schedule is not None:
                        store.start_run(
                            workflow, "schedule", workflow.schedule.timezone, due=now
                        )
                for run in store.running():
                    advance(profile, run.id)
                    busy = True
        except Exception:
            _LOG.warning("workflow_round_failed profile=%s", profile["id"], exc_info=True)
    return busy


def _run(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            busy = tick()
        except Exception:
            _LOG.warning("workflow_round_failed", exc_info=True)
            busy = False
        _wake.wait(BUSY_SECONDS if busy else IDLE_SECONDS)
        _wake.clear()


def start_workflow_runner() -> None:
    """Start the thread once per process. Not under pytest, where it would outlive its test."""

    if _started.is_set() or os.environ.get("PYTEST_CURRENT_TEST") is not None:
        return
    _started.set()
    threading.Thread(
        target=_run, args=(threading.Event(),), name="neo-workflows", daemon=True
    ).start()
