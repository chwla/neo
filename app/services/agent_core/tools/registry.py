"""Assembling the tool set for a session and dispatching calls.

The registry is where "which tools exist" and "which tools may run" are kept
apart. It only withholds a tool when offering it would be pointless -- there is
no repository, or the resolver denies it outright in every mode. Everything else
is advertised and gated at call time, so the model can discover that it needs
approval rather than silently lacking a capability.
"""

from __future__ import annotations

import time
from typing import Any

from app.services.agent_core import copies
from app.services.agent_core.permissions import PRIVATE_READ_TOOLS, PermissionResolver
from app.services.agent_core.tools import (
    calendar,
    checkpoint,
    computer,
    deliver,
    files,
    gallery,
    knowledge,
    shell,
    todo,
)
from app.services.agent_core.tools import (
    skills as skills_tool,
)
from app.services.agent_core.tools.base import AgentTool, ToolContext
from app.services.agent_core.types import PermissionMode, ToolCall, ToolResult
from app.services.agent_core.workspace import is_live
from app.services.computer import service as computer_service
from app.services.disclosure import Label, join, public, to_json

#: Tools that make no sense once the workspace is the user's own folder, mapped
#: to what the agent should understand instead. ``deliver_changes`` moved work
#: out of the managed copy, and there is no copy to move it out of. Checkpoints
#: committed inside that copy, and ``git/safety.py`` refuses -- correctly -- to
#: run git in the user's repository, so Neo never creates commits there.
LIVE_WITHHELD = {
    "deliver_changes": (
        "This workspace is the user's own folder, so your edits are already in it. "
        "There is nothing to deliver."
    ),
    "create_checkpoint": (
        "Neo does not create commits in the user's own repository. "
        "The run is journalled instead, and the user can undo it."
    ),
}

#: Output beyond this is elided in the middle: the head shows what happened and
#: the tail usually holds the error, while the middle is rarely load bearing.
MAX_TOOL_OUTPUT = 16_000


def default_tools() -> list[AgentTool]:
    return [
        *files.TOOLS,
        *shell.TOOLS,
        *knowledge.TOOLS,
        *todo.TOOLS,
        *checkpoint.TOOLS,
        *deliver.TOOLS,
        *calendar.TOOLS,
        *computer.TOOLS,
        *gallery.TOOLS,
        *skills_tool.TOOLS,
    ]


#: The categories the per-chat Tools panel exposes. Toggling one off disables
#: every tool named here for that chat. Names absent here (todo_write,
#: create_checkpoint, deliver_changes, load_skill) are ungrouped: always
#: enabled, never shown in that panel. ``load_skill`` belongs with them because
#: the Skills panel already governs it -- a run with no skills turned on is not
#: offered the tool at all, which is a truer off switch than a second toggle.
TOOL_GROUPS: dict[str, list[str]] = {
    "shell": ["run_command", "run_tests"],
    "file_operations": [
        "read_file", "list_dir", "create_directory", "write_file", "edit_file", "delete_file"
    ],
    "search": ["glob", "grep", "find_symbol", "web_search", "web_fetch"],
    "memory": ["recall_memory"],
    "gallery": ["search_gallery", "view_image"],
    "computer": list(computer.NAMES),
    "calendar": [
        "list_calendar_events",
        "create_calendar_event",
        "update_calendar_event",
        "delete_calendar_event",
    ],
}

#: Reverse lookup: tool name -> its group key, or absent if ungrouped.
TOOL_TO_GROUP: dict[str, str] = {
    name: group for group, names in TOOL_GROUPS.items() for name in names
}


def effective_disabled_tools(disabled: set[str] | frozenset[str]) -> frozenset[str]:
    # Preserve a fully disabled File operations group saved before this tool existed.
    previous_file_tools = {"read_file", "list_dir", "write_file", "edit_file", "delete_file"}
    if previous_file_tools <= disabled:
        return frozenset(disabled | {"create_directory"})
    return frozenset(disabled)


def truncate_output(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-limit // 2 :]
    elided = len(text) - len(head) - len(tail)
    return f"{head}\n\n... [{elided} characters elided] ...\n\n{tail}"


class ToolRegistry:
    def __init__(self, tools: list[AgentTool] | None = None) -> None:
        self._tools = {
            tool.name: tool for tool in (tools if tools is not None else default_tools())
        }
        self.resolver = PermissionResolver()

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def all(self) -> list[AgentTool]:
        return list(self._tools.values())

    def unavailable_reason(
        self,
        tool: AgentTool,
        *,
        mode: PermissionMode,
        has_repo: bool,
        live: bool = False,
        disabled: frozenset[str] = frozenset(),
        skills: list[dict] | None = None,
    ) -> str | None:
        if tool.name in effective_disabled_tools(disabled):
            return "disabled"
        if tool.name == "load_skill" and not skills:
            return "no_skills"
        if tool.name in computer.NAMES and computer_service.blocked():
            return "computer_off"
        if tool.requires_repo and not has_repo:
            return "folder_required"
        if live and tool.name in LIVE_WITHHELD:
            return "live_folder"
        if self.resolver.resolve(tool=tool, arguments={}, mode=mode).outcome == "deny":
            return "not_permitted"
        return None

    def available(
        self,
        *,
        mode: PermissionMode,
        has_repo: bool,
        live: bool = False,
        disabled: frozenset[str] = frozenset(),
        skills: list[dict] | None = None,
    ) -> list[AgentTool]:
        return [
            tool for tool in self._tools.values()
            if self.unavailable_reason(
                tool, mode=mode, has_repo=has_repo, live=live, disabled=disabled, skills=skills
            ) is None
        ]

    def schemas(
        self,
        *,
        mode: PermissionMode,
        has_repo: bool,
        live: bool = False,
        disabled: frozenset[str] = frozenset(),
        skills: list[dict] | None = None,
    ) -> list[dict[str, Any]]:
        chosen = self.available(
            mode=mode, has_repo=has_repo, live=live, disabled=disabled, skills=skills
        )
        result = []
        for tool in chosen:
            schema = tool.schema()
            if tool.name == "load_skill":
                # The enum is the session's own skill list, so a disabled skill
                # is not merely unmentioned -- it is not a value the parameter
                # accepts. The handler refuses it a second time regardless.
                schema["function"]["parameters"] = skills_tool.schema_for(skills or [])
            result.append(schema)
        return result

    def execute(
        self, call: ToolCall, context: ToolContext, *, disabled: frozenset[str] = frozenset()
    ) -> ToolResult:
        """Attach server provenance to every outcome, including errors and denials.

        A connector or handler cannot declare its own output public. New tools
        default to UNKNOWN until their sources have been classified here.
        """
        tool = self.get(call.name)
        tags = PRIVATE_READ_TOOLS.get(call.name, ())
        if tool is not None and tool.source == "connector":
            source = Label.private(f"connector:{tool.origin_id or tool.name}")
        elif tags:
            source = Label.private(*tags)
        elif call.name in {item.name for item in default_tools()}:
            # Workspace restrictions are included in the explicit input label
            # by the session boundary before executing any tool.
            source = public(f"builtin:tool:{call.name}")
        else:
            source = Label.unknown("unclassified_tool")
        result = self._execute(call, context, disabled=disabled)
        if context.repo_id and (copy := copies.of_repo(context.repo_id)):
            result.content = copies.without_folder(copy, result.content)
            if result.error:
                result.error = copies.without_folder(copy, result.error)
            if result.evidence:
                result.evidence.detail = copies.without_folder(copy, result.evidence.detail)
        return result.model_copy(update={
            "source_label_json": to_json(join(context.source_label, source)),
        })

    def _execute(
        self, call: ToolCall, context: ToolContext, *, disabled: frozenset[str] = frozenset()
    ) -> ToolResult:
        """Run one call, turning any failure into a result the model can react to.

        Tool errors are returned rather than raised on purpose: "that path does
        not exist" is information the agent should use to try something else, and
        crashing the run would throw away everything done so far.
        """

        tool = self.get(call.name)
        if tool is None:
            return ToolResult(
                call_id=call.id,
                name=call.name,
                status="error",
                content=f"No tool named '{call.name}' is available.",
                error="unknown tool",
            )

        # Withholding a tool from the schema is advice; a model can still name
        # one it saw in an earlier turn, or that it invented. Refusing here as
        # well is what makes it a rule.
        if call.name in effective_disabled_tools(disabled):
            return ToolResult(
                call_id=call.id,
                name=call.name,
                status="denied",
                content="This tool has been turned off for this chat.",
                error="tool disabled for this chat",
            )

        if call.name in LIVE_WITHHELD and is_live(context.repo_id):
            return ToolResult(
                call_id=call.id,
                name=call.name,
                status="error",
                content=LIVE_WITHHELD[call.name],
                error="not available for a live workspace",
            )

        started = time.perf_counter()
        context.extras["call_id"] = call.id
        context.extras["disabled"] = effective_disabled_tools(disabled)
        try:
            outcome = tool.handler(call.arguments, context)
        except Exception as exc:
            return ToolResult(
                call_id=call.id,
                name=call.name,
                status="error",
                content=f"{type(exc).__name__}: {exc}",
                error=str(exc),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

        duration = int((time.perf_counter() - started) * 1000)
        if isinstance(outcome, ToolResult):
            return outcome.model_copy(
                update={
                    "call_id": call.id,
                    "name": call.name,
                    "content": truncate_output(outcome.content),
                    "duration_ms": outcome.duration_ms or duration,
                }
            )
        return ToolResult(
            call_id=call.id,
            name=call.name,
            status="ok",
            content=truncate_output(str(outcome)),
            duration_ms=duration,
        )
