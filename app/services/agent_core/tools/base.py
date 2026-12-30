"""What an agent tool is.

Every tool is a thin adapter over a service Neo already has. No tool implements
a capability itself -- that is what keeps this package from becoming a second
copy of the file, git, search and sandbox layers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from app.services.agent_core.types import Evidence, ToolResult
from app.services.computer.policy import Ruling
from app.services.disclosure import Label

# How dangerous an action is, independent of which service implements it. The
# permission resolver maps this onto the mode overlay; the six values line up
# with the categories already used by the connector tool registry.
RiskClass = Literal[
    "read",
    "workspace_write",
    "command",
    "external_write",
    "delivery",
    # The person's own apps. "careful" is a step that may send, delete, buy, install or
    # change a setting; ``computer/policy.py`` tells the two apart for each call.
    "computer",
    "computer_careful",
    "forbidden",
]

#: Maps onto ``app.services.tools.types.ToolCategory`` so agent tools and
#: connector tools classify identically and share one approval story.
CATEGORY_FOR_RISK: dict[str, str] = {
    "read": "read_only",
    "workspace_write": "workspace_write_approval_required",
    "command": "workspace_write_approval_required",
    "external_write": "external_write_approval_required",
    "delivery": "external_write_approval_required",
    "computer": "external_write_approval_required",
    "computer_careful": "external_write_approval_required",
    "forbidden": "dangerous_disabled",
}


@dataclass
class ToolContext:
    """Everything a tool may touch, passed explicitly rather than looked up."""

    session_id: str
    project_id: str | None = None
    repo_id: str | None = None
    task_id: str | None = None
    mode: str = "normal"
    extras: dict[str, Any] = field(default_factory=dict)
    source_label: Label = field(default_factory=lambda: Label.unknown("unlabelled_tool_input"))


class ToolHandler(Protocol):
    def __call__(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult | str: ...


@dataclass(frozen=True)
class AgentTool:
    name: str
    description: str
    parameters: dict[str, Any]
    risk: RiskClass
    handler: Callable[[dict[str, Any], ToolContext], Any]
    #: Argument keys holding a workspace-relative path, checked against the
    #: agent definition's allowed/forbidden file patterns before execution.
    path_arguments: tuple[str, ...] = ()
    #: A short sentence shown in the approval card, so the user reads intent
    #: rather than raw JSON.
    summary: Callable[[dict[str, Any]], str] | None = None
    #: Tools that cannot work without a managed repository are withheld from
    #: sessions that have none, rather than being offered and then failing.
    requires_repo: bool = False
    #: Where this tool came from. A connector-bridged tool re-fetches its
    #: definition by ``origin_id`` on every call rather than closing over it,
    #: so a toggle in Settings takes effect on the next run with nothing to
    #: invalidate.
    source: Literal["built_in", "connector"] = "built_in"
    origin_id: str | None = None
    #: Directory creation is outside the file snapshot journal.
    supports_undo: bool = True
    #: For a tool whose calls differ in how much they can do: what this one amounts to.
    rule: Callable[[dict[str, Any]], Ruling] | None = None
    #: Where a call acts, when a permission is given for a place instead of a path.
    place: Callable[[dict[str, Any]], str] | None = None
    #: Where a call would carry what the run has read, or nothing.
    sends_to: Callable[[dict[str, Any], frozenset[str]], str] | None = None

    @property
    def category(self) -> str:
        return CATEGORY_FOR_RISK[self.risk]

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def describe(self, arguments: dict[str, Any]) -> str:
        if self.summary is None:
            return self.name
        try:
            return self.summary(arguments)
        except Exception:
            return self.name

    def as_registry_dict(self) -> dict[str, Any]:
        """Shape ``tools.permissions.ensure_tool_allowed`` already understands."""

        return {
            "id": f"agent.{self.name}",
            "name": self.name,
            "category": self.category,
            "enabled": self.risk != "forbidden",
            "metadata": {"executor": f"agent.{self.name}"},
        }


def ok(call_id: str, name: str, content: str, evidence: Evidence | None = None) -> ToolResult:
    return ToolResult(call_id=call_id, name=name, content=content, evidence=evidence)


def error(call_id: str, name: str, message: str) -> ToolResult:
    return ToolResult(call_id=call_id, name=name, status="error", content=message, error=message)
