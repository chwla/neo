"""Session lifecycle: create, read, decide, cancel, deliver, export.

The API layer talks to this; it owns nothing itself beyond composing the store,
the worker and the permission model into the operations a caller needs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from app.services import pages, waiting
from app.services.agent_core import copies, delivery, journal, store, worker
from app.services.agent_core.permissions import EGRESS_TOOLS, grant_matches, personal
from app.services.agent_core.types import (
    TERMINAL_STATUSES,
    AgentSession,
    Budgets,
    Executor,
    Grant,
    PermissionMode,
    ToolCall,
)
from app.services.computer.service import COMPUTER
from app.services.disclosure import Label, public, to_json
from app.services.isolation import launch, safe_fs
from app.services.repos import store as repos_store

MAX_OBJECTIVE = 20_000


class AgentCoreValidationError(ValueError):
    pass


class AgentCoreConflict(AgentCoreValidationError):
    """The request is well formed but the run is no longer in a state to take it."""


class SessionCreate(BaseModel):
    #: What the user typed for this run. Omitted when ``use_task_objective`` asks
    #: the server to use the linked task's own text instead.
    objective: str | None = Field(default=None, min_length=1, max_length=MAX_OBJECTIVE)
    #: Use the linked task's text as the objective. The server loads it, with the
    #: task's provenance; the browser does not send it back as if it were typed.
    #: Typed text and stored text are different things to disclose, and only the
    #: server can tell them apart once both are just strings in a request.
    use_task_objective: bool = False
    mode: PermissionMode = "normal"
    project_id: str | None = None
    repo_id: str | None = None
    task_id: str | None = None
    chat_id: int | None = None
    anchor_message_id: int | None = None
    agent_definition_id: str | None = None
    disabled_tools: list[str] = Field(default_factory=list)
    #: The skills this run may load, already resolved against the chat's
    #: toggles. Snapshotted for the same reason the tool denylist is: what a run
    #: was allowed to use is part of the record of that run.
    skills: list[dict[str, Any]] = Field(default_factory=list)
    executor: Executor = "neo"
    #: Which model to ask the external engine for, ``{executor: model}``. Copied
    #: onto the session rather than read from the chat at run time, for the same
    #: reason ``agent_definition_snapshot`` is: a run is a record of what was
    #: asked for, and changing the chip afterwards must not rewrite it.
    external_models: dict[str, str] = Field(default_factory=dict)
    #: And which reasoning effort, same shape and same reason.
    external_efforts: dict[str, str] = Field(default_factory=dict)
    #: An ordered chain of executor steps to run as this one session. Empty for
    #: an ordinary single-executor turn.
    handoff: dict[str, Any] | None = None
    client_request_id: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _one_objective_source(self) -> SessionCreate:
        if self.use_task_objective:
            if self.objective is not None:
                raise ValueError("Send either an objective or use_task_objective, not both.")
            if not self.task_id:
                raise ValueError("use_task_objective needs a task_id.")
        elif self.objective is None:
            raise ValueError("An objective is required.")
        return self


class ApprovalDecision(BaseModel):
    decision: str = Field(pattern="^(allow_once|allow_always|allow_place|reject)$")
    #: Only meaningful with allow_always: the constraint the user is agreeing to.
    predicate: dict[str, Any] | None = None


class SessionUpdate(BaseModel):
    mode: PermissionMode


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=10_000)


class DeliverRequest(BaseModel):
    mode: str = Field(default="patch", pattern="^(patch|working_tree)$")
    files: list[str] | None = None


def _budgets_for(executor: str, handoff: dict | None) -> Budgets:
    """Ceilings sized for who is actually doing the work.

    The 1200-second default is tuned for Neo's own loop against a local model.
    An external CLI is a whole coding agent of its own and routinely runs
    longer, so a session budget left at the default would kill a healthy run
    partway through -- and a chain, being several such runs in series, needs
    room for all of them. The per-process timeout is separate and lives in
    the external CLI's own process handling; this is only the session-level ceiling.
    """

    from app.core.config import get_settings
    from app.services.agent_core.types import EXTERNAL_EXECUTORS

    if executor not in EXTERNAL_EXECUTORS and not handoff:
        return _own_loop_budgets()
    per_step = int(get_settings().external_agent_timeout_seconds)
    # The automatic choice may move on twice before Neo itself takes over.
    automatic = 3 if (handoff or {}).get("auto") else 1
    steps = max(automatic, len((handoff or {}).get("steps") or []))
    # Slack for the orchestration around each step (snapshotting, context
    # building) so the ceiling is never the thing that ends a healthy chain.
    total = min(86_400, int(per_step * steps * 1.2) + 300)
    return Budgets(max_seconds=total)


def _own_loop_budgets() -> Budgets:
    """Neo's own loop: the default ceilings, with room for the model's pace on this machine.

    The 20-minute default is forty turns at half a minute each. A CPU-only machine measured
    at four minutes a turn would hit it after five, mid-task, so the ceiling grows to fit the
    turn allowance at the measured pace (bounded by ``model_pace``). Where turns are quick,
    or the model has no history yet, the default stands.
    """

    from app.services.provider_runtime import pace as model_pace
    from app.services.provider_runtime.router import select

    defaults = Budgets()
    try:
        model = select("chat", "agent")["model"]
        measured = model_pace.measured(model, "agent")
    except Exception:  # routing is resolved again, and reported, when the run starts
        return defaults
    seconds = model_pace.scaled_ceiling(
        defaults.max_seconds, measured, calls=defaults.max_iterations
    )
    return Budgets(max_seconds=int(seconds))


def _order(session: AgentSession, calls: list[dict]) -> str:
    """What an app said to AI assistants in this run, for the person to read."""

    if session.completed_at is None or not any(
        call["tool_name"].startswith("computer_") for call in calls
    ):
        return ""
    said = store.list_events(session.id, limit=5000)
    return next((str(event["order"]) for event in reversed(said) if event.get("order")), "")


def _title(objective: str) -> str:
    first = objective.strip().splitlines()[0].strip()
    return (first[:117] + "...") if len(first) > 120 else first or "Agent session"


def _session(row: dict) -> AgentSession:
    return AgentSession(**{**row, "budgets": Budgets(**(row.get("budgets") or {}))})


def _canonical_skills(requested: list[dict]) -> list[dict]:
    """The requested skills, as the library has them -- never as the request said.

    A skill entry carries the directory its ``SKILL.md`` is read from, both by the
    agent's ``load_skill`` and into an external engine's prompt. Taking that path
    from a request let it aim the agent at any ``SKILL.md`` on disk. Each entry is
    therefore looked up by slug among installed skills and replaced with the
    library's own row; anything not installed, or installed outside the library's
    directory, is dropped.
    """

    from pathlib import Path

    from app.services.skills import library
    from app.services.skills import store as skills_store

    root = library.skills_root().resolve()
    canonical: list[dict] = []
    seen: set[str] = set()
    for entry in requested or []:
        if not isinstance(entry, dict):
            continue
        slug = str(entry.get("slug") or "").strip()
        if not slug or slug in seen:
            continue
        row = skills_store.get_skill_by_slug(slug)
        if row is None:
            continue
        directory = Path(row["directory"]).expanduser().resolve()
        if root not in directory.parents:
            continue
        seen.add(slug)
        canonical.append({
            "slug": row["slug"],
            "name": row["name"],
            "description": row["description"],
            "directory": str(directory),
        })
    return canonical


def _task_objective(task_id: str) -> tuple[str, Label]:
    """The task's own text, and its provenance, loaded by the server."""

    from app.services.tasks.labels import task_label
    from app.services.tasks.service import TasksService

    task = TasksService().get_task(task_id) if task_id else None
    if task is None:
        raise AgentCoreValidationError("That task no longer exists.")
    # Both: "Book the ferry" alone lacks the details, "Two adults, two bikes" alone the task.
    parts = [(part or "").strip() for part in (task.title, task.description)]
    return "\n\n".join(filter(None, parts)), task_label(task.id)


def _egress_tags_for(label: Label) -> list[str]:
    """The run's starting restriction, in the shape ``AgentLoop._egress`` reads."""

    if label.is_unknown():
        return ["unknown_context"]
    if label.is_private():
        return sorted(label.tags)
    return []


class AgentCoreService:
    def create(
        self, payload: SessionCreate, *, start: bool = True, chat_copy: str | None = None,
        ask_if_busy: bool = False,
    ) -> AgentSession:
        """Create a run, and by default hand it a worker.

        ``start=False`` writes the session and leaves it ``queued`` for the
        concurrency cap to release.  The row is identical either way, so nothing
        downstream has to know which happened -- the turn is simply waiting, and
        the same pump that starts a waiting plain turn starts this one.
        """

        # Only the chat turn starter can supply chat_copy. A request can name even
        # the owning chat, so chat_id alone is not authority to use its copy.
        owned = copies.of_chat(payload.chat_id)
        if chat_copy and (owned or {}).get("id") != chat_copy:
            raise copies.CopyError(copies.COPY_CHANGED, code="changed")
        if chat_copy or owned:
            if (
                not owned or not payload.anchor_message_id
                or owned["id"] != chat_copy or owned["state"] != "ready"
                or owned["folder_repo_id"] != payload.repo_id
            ):
                raise AgentCoreValidationError("Start this task from the chat with the copy.")
        if not chat_copy and payload.repo_id and not repos_store.get_repo(payload.repo_id):
            raise AgentCoreValidationError("That folder is not available.")
        objective_label: Label | None = None
        if payload.use_task_objective:
            objective, objective_label = _task_objective(payload.task_id or "")
            if not objective_label.is_public() and (
                payload.executor != "neo" or payload.handoff
            ):
                # An external engine receives its objective outright. A private
                # task's text reaching one needs an approval of that exact text,
                # which this path does not have, so it stops here with the reason.
                raise AgentCoreValidationError(
                    "This task's text is private Neo data, so it cannot be sent to an "
                    "external engine as the objective. Type the objective you want the "
                    "engine to receive, or run the task with Neo's own agent."
                )
        else:
            objective = (payload.objective or "").strip()
        if not objective:
            raise AgentCoreValidationError("An objective is required.")
        # A run without a repository is allowed: the registry withholds the tools
        # that need one, leaving search, fetch, recall and the checklist. Refusing
        # instead would make the agent unreachable in any conversation that is not
        # about a folder, which is the opposite of one thread doing both.

        refusal = store.conversation_refusal(payload.chat_id, payload.anchor_message_id)
        if refusal:
            raise AgentCoreValidationError(refusal)
        skills = _canonical_skills(payload.skills)

        if payload.client_request_id:
            # Idempotent submit: a retried POST must not start a second run.
            existing = store.get_session_by_request(payload.client_request_id)
            if existing:
                if existing["chat_id"] != payload.chat_id and (
                    payload.chat_id or copies.of_repo(existing["repo_id"])
                ):
                    raise AgentCoreValidationError("This message belongs to another chat.")
                return _session(existing)

        snapshot = None
        if payload.agent_definition_id:
            try:
                from app.services.agent_framework.service import AgentDefinitionService

                snapshot = (
                    AgentDefinitionService()
                    .resolve_for_run(payload.agent_definition_id)
                    .model_dump()
                )
            except Exception:
                snapshot = None

        # Every run is a turn of a conversation. A caller that has one -- the
        # composer -- passes it in; a task or the CLI does not, so one is opened
        # here. Without this a run could still be created that no chat contains,
        # which is precisely the orphan the unified thread removed.
        chat_id, anchor_message_id = payload.chat_id, payload.anchor_message_id
        if not chat_id:
            try:
                chat_id, anchor_message_id = store.create_chat_for_session(
                    objective, _title(objective), objective_label=objective_label
                )
            except Exception:
                # A run is still better than no run; it simply will not be
                # reachable from the sidebar until the chat store recovers.
                chat_id, anchor_message_id = None, None

        now = store.now_iso()
        session_id = store.new_id()
        if anchor_message_id and not payload.anchor_message_id:
            store.set_anchor_session(anchor_message_id, session_id)
        disabled = list(payload.disabled_tools)
        if chat_copy:
            from app.services.agent_core.tools.registry import TOOL_GROUPS

            disabled.extend(["deliver_changes", "create_checkpoint", *TOOL_GROUPS["computer"]])
            if not launch.sandbox_available():
                disabled.extend(TOOL_GROUPS["shell"])
        row = store.insert_session(
            {
                "id": session_id,
                "objective": objective[:MAX_OBJECTIVE],
                "title": _title(objective),
                "status": "queued",
                "mode": payload.mode,
                "project_id": payload.project_id,
                "repo_id": chat_copy or payload.repo_id,
                "chat_copy": chat_copy,
                "ask_if_busy": ask_if_busy,
                "task_id": payload.task_id,
                "chat_id": chat_id,
                "anchor_message_id": anchor_message_id,
                "agent_definition_id": payload.agent_definition_id,
                "agent_definition_snapshot": snapshot,
                "disabled_tools": disabled,
                "skills": skills,
                "executor": payload.executor,
                "external_models": payload.external_models,
                "external_efforts": payload.external_efforts,
                "handoff": payload.handoff,
                "budgets": _budgets_for(payload.executor, payload.handoff).model_dump(),
                "client_request_id": payload.client_request_id,
                "created_at": now,
                "updated_at": now,
            }
        )
        # Recorded for every new run, and before any worker can pick it up, so the
        # first model turn and first tool call both see it. Explicit even for typed
        # text: a NULL then only ever means a run created before this was recorded,
        # which is the case that has to be read conservatively.
        stored_label = objective_label or public(f"user_input:{row['id']}")
        updates: dict[str, Any] = {"objective_label_json": to_json(stored_label)}
        if objective_label is not None:
            updates["egress_tags"] = _egress_tags_for(objective_label)
        row = store.update_session(row["id"], updates) or row
        if start:
            worker.start(row["id"])
        return _session(row)

    def get(self, session_id: str) -> AgentSession:
        row = store.get_session(session_id)
        if row is None:
            raise LookupError("Agent session not found.")
        return _session(row)

    def detail(self, session_id: str) -> dict:
        session = self.get(session_id)
        approval = store.pending_approval(session_id)
        if approval is not None:
            approval = {**approval, "summary": self._describe(approval)}
        calls = store.list_tool_calls(session_id)
        summary = self._delivery_summary(session)
        if summary is not None:
            summary["pages"] = pages.choices(session, summary, calls)
        return {
            "session": session.model_dump(),
            "messages": [
                message
                for message in store.list_messages(session_id)
                if message["role"] != "system"
            ],
            "tool_calls": calls,
            "order": _order(session, calls),
            "pending_approval": approval,
            "grants": store.list_grants(session_id),
            "delivery": summary,
        }

    @staticmethod
    def _describe(approval: dict) -> str:
        from app.services.agent_core.tools.registry import ToolRegistry

        tool = ToolRegistry().get(approval["tool_name"])
        return tool.describe(approval["arguments"]) if tool else approval["tool_name"]

    @staticmethod
    def _delivery_summary(session: AgentSession) -> dict | None:
        """What the run changed, and what the user can still do about it.

        The two workspace kinds answer "what changed" from different sources --
        a live run from its journal, a managed one from the import baseline --
        but they answer in the same shape, so the UI branches on ``mode`` alone
        and never infers the kind from a path.
        """

        if not session.repo_id or session.status != "completed":
            return None
        external_meta = (session.external_meta or {}).get(session.executor) or {}
        if external_meta.get("scoped_workspace"):
            return {
                "mode": "private_scoped",
                "deliverable": [],
                "blocked": [
                    {
                        "path": "*",
                        "reason": "Review the changes from this private task before using them.",
                    }
                ],
            }
        try:
            if copies.of_repo(session.repo_id):
                # Its changes are the whole copy's and looked at there. Only its pages are its own.
                return {"mode": repos_store.COPY, "deliverable": [], "blocked": []}
            repo = repos_store.get_repo(session.repo_id)
            if repo is None:
                return None
            if repo.get("access") == repos_store.LIVE:
                if not journal.undo_available():
                    # No safe read here either, so no diff: the journal still knows
                    # which files the run touched, and the panel says why it cannot
                    # offer an undo rather than showing nothing at all.
                    return {
                        "mode": delivery.LIVE,
                        "root": repo["original_path"],
                        "deliverable": [
                            {"path": record["relative_path"], "status": "modified"}
                            for record in store.list_file_snapshots(session.id)
                        ],
                        "blocked": [],
                        "undoable": False,
                        "undo_unavailable_reason": safe_fs.PLATFORM_UNSUPPORTED_MESSAGE,
                    }
                plan = journal.session_changes(session.id, session.repo_id)
                return {
                    "mode": delivery.LIVE,
                    "root": repo["original_path"],
                    "deliverable": [
                        {"path": change.relative_path, "status": change.status}
                        for change in plan.changes
                    ],
                    "blocked": [],
                    "undoable": bool(plan.changes),
                    "undo_unavailable_reason": None,
                }
            plan = delivery.plan_delivery(session.repo_id)
        except Exception:
            return None
        return {
            "mode": plan.mode,
            "deliverable": [
                {"path": change.relative_path, "status": change.status}
                for change in plan.deliverable
            ],
            "blocked": [
                {"path": change.relative_path, "reason": change.reason} for change in plan.blocked
            ],
        }

    def list(self, *, limit: int = 25, task_id: str | None = None) -> list[AgentSession]:
        return [
            _session(row)
            for row in store.list_sessions(limit=max(1, min(limit, 100)), task_id=task_id)
        ]

    def events(self, session_id: str, after: int = 0, limit: int = 500) -> list[dict]:
        self.get(session_id)
        return store.list_events(session_id, after=after, limit=limit)

    def cancel(self, session_id: str) -> AgentSession:
        self.get(session_id)
        store.cancel_session(session_id)
        COMPUTER.stop(session_id)
        # The worker notices at its next check, which may be a model call away.
        # Its turn slot is given back now, so stopping a run frees room at once.
        worker.release_slot(session_id)
        return self.get(session_id)

    def set_mode(self, session_id: str, payload: SessionUpdate) -> AgentSession:
        session = self.get(session_id)
        if session.status in TERMINAL_STATUSES:
            raise AgentCoreValidationError("This run has already finished.")
        store.update_session(session_id, {"mode": payload.mode})
        return self.get(session_id)

    def add_message(self, session_id: str, payload: MessageCreate) -> AgentSession:
        """Steer a run mid-flight.

        The run reads the message before its next step, so a correction lands before the
        agent's next decision rather than after it. In a chat it waits in the chat's own list
        until then: a run that ends first leaves it there, and it goes out as the next message.
        """

        from app.services.agent_core.types import EXTERNAL_EXECUTORS

        session = self.get(session_id)
        if session.status in TERMINAL_STATUSES:
            raise AgentCoreValidationError("This run has already finished.")
        if session.executor in EXTERNAL_EXECUTORS:
            raise AgentCoreValidationError(
                "This one takes no message while it works. Queue it in the chat, or stop the run."
            )
        said = payload.content.strip()
        if session.chat_id is not None:
            message = {"prompt": said, "mode": "agent"}
            if session.repo_id:
                repo = repos_store.get_repo(
                    session.repo_id, include_deleted=True, include_copy=True,
                )
                if repo and repo["access"] == repos_store.COPY:
                    message["chat_copy"] = session.repo_id
            waiting.hand_to(waiting.add(session.chat_id, message), session_id)
        else:
            store.append_message(session_id, {
                "role": "user", "content": said,
                "source_label": public(f"user_input:{session_id}"),
            })
        # A session waiting on approval must not be restarted here: the loop would
        # resume without executing the approved call, silently dropping it. The
        # message is queued and the approval decision picks it up.
        if session.status == "running" and not worker.is_active(session_id):
            worker.start(session_id)
        return self.get(session_id)

    def decide(self, session_id: str, approval_id: str, payload: ApprovalDecision) -> AgentSession:
        session = self.get(session_id)  # 404s for an unknown session
        if session.status in TERMINAL_STATUSES:
            # Deciding an approval restarts the worker; on a run that was stopped
            # there is nothing left to resume, and saying "ok" would be untrue.
            raise AgentCoreConflict("This run has already finished.")
        approval = store.get_approval(approval_id)
        if approval is None or approval["session_id"] != session_id:
            raise LookupError("Approval not found.")
        if approval["status"] != "pending":
            raise AgentCoreValidationError("That approval has already been decided.")

        if payload.decision == "allow_place":
            self._always_there(approval)
        if payload.decision in {"allow_always", "allow_place"}:
            if not approval["grantable"]:
                raise AgentCoreValidationError(
                    "This action cannot be granted for the session; approve it individually."
                )
            self._create_grant(session_id, approval, payload.predicate)

        decided = store.decide_approval(approval_id, payload.decision != "reject")
        if decided is None:
            raise AgentCoreValidationError("That approval has already been decided.")

        from app.services.agent_core.types import EXTERNAL_EXECUTORS

        if session.executor in EXTERNAL_EXECUTORS:
            # The run is still going: its step is waiting for this (``computer/lend.py``).
            store.update_session(session_id, {"status": "running"})
        else:
            worker.start(session_id, approval_id=approval_id)
        return self.get(session_id)

    @staticmethod
    def _always_there(approval: dict) -> None:
        """Never ask again before ordinary steps in this app or on this website."""

        from app.services.agent_core.tools.registry import ToolRegistry
        from app.services.computer import choices

        tool = ToolRegistry().get(approval["tool_name"])
        place = tool.place(approval["arguments"]) if tool is not None and tool.place else ""
        if not place or not approval["grantable"]:
            raise AgentCoreValidationError("This can only be allowed for one of your apps.")
        host, _, app = place.rpartition(" in ")
        if site := choices.site(host):
            choices.keep_rule(site, "always", kind="site")
        else:
            choices.keep_rule(app or place, "always")

    @staticmethod
    def _create_grant(session_id: str, approval: dict, predicate: dict | None) -> None:
        """Record a session grant, refusing one that would not cover this very call.

        A predicate that does not match the arguments in front of the user is
        either a mistake or an attempt to widen the grant, and both are caught by
        checking it against the call being approved.
        """

        from app.services.agent_core.tools.registry import ToolRegistry

        tool = ToolRegistry().get(approval["tool_name"])
        if tool is None:
            raise AgentCoreValidationError("Unknown tool.")
        chosen = predicate or {"kind": "exact_arguments", "value": approval["arguments"]}
        if tool.place is not None:
            chosen = {"kind": "place", "value": tool.place(approval["arguments"])}
        elif chosen.get("kind") == "files":
            # What the run had read when the person said yes is Neo's to say, not the caller's. It
            # counts only if that question was about it: the one for a new folder is not.
            told = approval["tool_name"] in EGRESS_TOOLS
            read = (store.get_session(session_id) or {}).get("egress_tags") or [] if told else []
            value = str(chosen.get("value") or "")
            chosen = {"kind": "files", "value": value, "seen": personal(read)}
        grant = Grant(
            id=store.new_id(),
            session_id=session_id,
            tool_name=approval["tool_name"],
            predicate=chosen,
            created_at=store.now_iso(),
        )
        if not grant_matches(grant, tool, approval["arguments"]):
            if chosen.get("kind") == "path_prefix" and not str(chosen.get("value") or ""):
                # An empty prefix matches nothing by design, so the generic
                # message would blame the user's scope for a missing one.
                raise AgentCoreValidationError(
                    "A path scope is required. This file sits at the repository root, "
                    "so grant the whole repository or type a folder to narrow it to."
                )
            raise AgentCoreValidationError("That grant would not cover the action being approved.")
        store.insert_grant(grant.model_dump())

    def deliver(self, session_id: str, payload: DeliverRequest) -> dict:
        session = self.get(session_id)
        if copies.of_repo(session.repo_id):
            raise AgentCoreValidationError(copies.PERSON_ONLY)
        if ((session.external_meta or {}).get(session.executor) or {}).get("scoped_workspace"):
            raise AgentCoreValidationError(
                "This run received private context. Automatic delivery is unavailable "
                "until its changes are reviewed for disclosure."
            )
        if not session.repo_id:
            raise AgentCoreValidationError("This session has no repository.")
        if payload.mode == "working_tree":
            from app.core.config import active_profile_storage_dir
            from app.services.disclosure.artifacts import ArtifactLabels

            storage = active_profile_storage_dir.get()
            if (
                storage
                and ArtifactLabels(Path(storage) / "artifact-labels.json")
                .get(f"repo:{session.repo_id}")
                .is_private()
            ):
                raise AgentCoreValidationError(
                    "This workspace contains reviewed private context. "
                    "Use the scoped run's reviewed delivery instead."
                )
        repo = repos_store.get_repo(session.repo_id)
        if repo is not None and repo.get("access") == repos_store.LIVE:
            # A live run has nothing to move, but "show me what changed" is still
            # a real question, so the diff is served from the journal and only
            # the write-back mode is refused.
            plan = journal.session_changes(session_id, session.repo_id)
            if payload.mode != "patch":
                raise AgentCoreValidationError(
                    "This workspace is your own folder, so these changes are already in it."
                )
            return {
                "mode": "patch",
                "patch": delivery.build_patch(plan, payload.files),
                "summary": delivery.summarize(plan),
                "delivery_mode": delivery.LIVE,
            }
        plan = delivery.plan_delivery(session.repo_id)
        if payload.mode == "patch":
            return {
                "mode": "patch",
                "patch": delivery.build_patch(plan, payload.files),
                "summary": delivery.summarize(plan),
                "delivery_mode": plan.mode,
            }
        # `write_to_working_tree` refuses this too; raising here turns it into a
        # 400 with an actionable message rather than a generic workspace error.
        if not plan.writable:
            raise AgentCoreValidationError(
                "This workspace has no folder on this machine to write into."
            )
        result = delivery.write_to_working_tree(plan, payload.files)
        return {
            "mode": "working_tree",
            "summary": delivery.summarize(plan),
            "delivery_mode": plan.mode,
            **result,
        }

    def undo(self, session_id: str) -> dict:
        """Reverse what this run wrote into the user's folder."""

        session = self.get(session_id)
        if copies.of_repo(session.repo_id):
            raise AgentCoreValidationError(copies.PERSON_ONLY)
        if ((session.external_meta or {}).get(session.executor) or {}).get("scoped_workspace"):
            raise AgentCoreValidationError(
                "This run used a separate private copy; the original folder was not changed."
            )
        if not session.repo_id:
            raise AgentCoreValidationError("This session has no repository.")
        repo = repos_store.get_repo(session.repo_id)
        if repo is None or repo.get("access") != repos_store.LIVE:
            raise AgentCoreValidationError(
                "Only a run against a folder on this machine can be undone."
            )
        if not journal.undo_available():
            raise AgentCoreValidationError(safe_fs.PLATFORM_UNSUPPORTED_MESSAGE)
        with copies.folder_held(session.repo_id):
            return journal.undo(session_id, session.repo_id)

    def clone_for_fork(
        self, session_id: str, *, chat_id: int, anchor_message_id: int
    ) -> AgentSession:
        """Copy a finished run into a new chat's transcript.

        Ordinary runs retain their snapshots for the drift-checked undo. A fork
        with a separate copy keeps the trace but cannot use the old workspace,
        engine thread or undo journal.

        Events, approvals and grants are deliberately left behind -- a finished
        session no worker will ever resume again has no use for them, and the
        trace replays from ``tool_calls`` alone once there are no live events
        (see ``AgentTurn.traceEntries`` on the frontend).
        """

        original = self.get(session_id)
        isolated = copies.of_chat(chat_id) or copies.of_repo(original.repo_id)
        new_id = store.new_id()
        store.insert_session(
            {
                "id": new_id,
                "objective": original.objective,
                "title": original.title,
                "mode": original.mode,
                "project_id": original.project_id,
                "repo_id": None if isolated else original.repo_id,
                "status": original.status,
                "task_id": original.task_id,
                "agent_definition_id": original.agent_definition_id,
                "agent_definition_snapshot": original.agent_definition_snapshot,
                "disabled_tools": original.disabled_tools,
                "skills": original.skills,
                "executor": original.executor,
                "external_models": original.external_models,
                "external_efforts": original.external_efforts,
                "external_session_id": None if isolated else original.external_session_id,
                "external_meta": {} if isolated else original.external_meta,
                "handoff": original.handoff,
                "chat_id": chat_id,
                "anchor_message_id": anchor_message_id,
                "todo": [item.model_dump() for item in original.todo],
                "evidence": [item.model_dump() for item in original.evidence],
                "budgets": original.budgets.model_dump(),
                "client_request_id": None,
                "created_at": original.created_at,
                "updated_at": original.created_at,
            }
        )
        # These details of a finished run have no columns in the insert.
        store.update_session(
            new_id,
            {
                "status": original.status,
                "stop_reason": original.stop_reason,
                "iterations": original.iterations,
                "tool_call_count": original.tool_call_count,
                "consecutive_errors": original.consecutive_errors,
                "adjudications": original.adjudications,
                "summary": original.summary,
                "error": original.error,
                "started_at": original.started_at,
                "completed_at": original.completed_at,
            },
        )
        for row in store.list_tool_calls(session_id):
            store.record_tool_call(
                new_id,
                {
                    "call_id": row["call_id"],
                    "name": row["tool_name"],
                    "arguments": row["arguments"],
                    "status": row["status"],
                    "content": row["content"],
                    "error": row["error"],
                    "duration_ms": row["duration_ms"],
                },
            )
        if isolated:
            return self.get(new_id)
        for row in store.list_file_snapshots(session_id):
            store.insert_file_snapshot(
                {
                    "id": store.new_id(),
                    "session_id": new_id,
                    "repo_id": row["repo_id"],
                    "relative_path": row["relative_path"],
                    "existed_before": row["existed_before"],
                    "before_text": row["before_text"],
                    "before_newline": row["before_newline"],
                    "after_sha256": row["after_sha256"],
                    "created_at": row["created_at"],
                }
            )
        return self.get(new_id)

    def export(self, session_id: str, target: str) -> dict:
        """Promote a finished run into Tasks or a Note, only when asked."""

        session = self.get(session_id)
        from pathlib import Path

        from app.core.config import active_profile_storage_dir
        from app.services.disclosure.artifacts import ArtifactLabels
        from app.services.disclosure.labels import Label

        storage = active_profile_storage_dir.get()
        if not storage:
            raise AgentCoreValidationError("profile_scope_required_for_export")
        labels = ArtifactLabels(Path(storage) / "artifact-labels.json")
        source_tags = {"agent_output", *session.egress_tags}
        for engine_meta in session.external_meta.values():
            if isinstance(engine_meta, dict):
                source_tags.update(str(tag) for tag in engine_meta.get("disclosure_tags") or [])
        output_label = Label.private(*sorted(source_tags))
        body = session.summary or "The run produced no summary."
        if target == "note":
            from app.services.notes.service import NotesService
            from app.services.notes.types import NoteCreate

            note = NotesService().create_note(
                NoteCreate(
                    title=session.title,
                    body=f"{session.objective}\n\n---\n\n{body}",
                    tags=["agent", "session-output"],
                    source_type="agent_run",
                    source_id=session.id,
                )
            )
            labels.raise_label(f"note:{note.id}", output_label)
            return {
                "target": "note",
                "note": note.model_dump() if hasattr(note, "model_dump") else note,
            }

        from app.services.tasks import TaskCreate, TasksService

        service = TasksService()
        parent = service.create_task(
            TaskCreate(
                title=session.title,
                description=f"{session.objective}\n\n{body}",
                status="done" if session.stop_reason == "verified_complete" else "doing",
                project_id=session.project_id,
                tags=["agent", "session-export"],
            )
        )
        labels.raise_label(f"task:{parent.id}", output_label)
        created = [parent]
        for item in session.todo:
            task = service.create_task(
                TaskCreate(
                    title=item.title,
                    status="done" if item.status == "completed" else "todo",
                    project_id=session.project_id,
                    parent_task_id=parent.id,
                    tags=["agent", "session-export"],
                )
            )
            labels.raise_label(f"task:{task.id}", output_label)
            created.append(task)
        return {"target": "tasks", "tasks": [task.model_dump() for task in created]}


__all__ = [
    "AgentCoreService",
    "AgentCoreValidationError",
    "ApprovalDecision",
    "DeliverRequest",
    "MessageCreate",
    "SessionCreate",
    "SessionUpdate",
    "ToolCall",
]
