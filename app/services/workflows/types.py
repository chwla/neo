"""What a workflow is: a few steps in plain words, run in order, by click or by the clock."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

StepKind = Literal["ask", "web", "app", "project", "note", "pause"]
RunStatus = Literal["running", "waiting", "done", "failed", "stopped"]
Trigger = Literal["click", "schedule"]

MAX_STEPS = 12
#: Why a run ended whose chat is gone.
CHAT_DELETED = "The conversation was deleted."


class Step(BaseModel):
    """One thing to do. What it says is what the person wrote; what came before is in the
    conversation already, so no step needs to name it."""

    kind: StepKind
    text: str = Field(default="", max_length=4000)
    #: The folder a ``project`` step works in.
    repo_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def says_what_to_do(self) -> Step:
        self.text = self.text.strip()
        if self.kind in {"ask", "web", "app", "project"} and not self.text:
            raise ValueError("step_needs_text")
        return self


class Schedule(BaseModel):
    """When a workflow runs by itself. ``days`` are 0 for Monday to 6 for Sunday."""

    days: list[int] = Field(min_length=1, max_length=7)
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(default="UTC", max_length=80)

    @field_validator("days")
    @classmethod
    def real_days(cls, value: list[int]) -> list[int]:
        if any(day not in range(7) for day in value):
            raise ValueError("unknown_day")
        return sorted(set(value))

    @field_validator("timezone")
    @classmethod
    def real_timezone(cls, value: str) -> str:
        try:
            return ZoneInfo(value).key
        except Exception as exc:
            raise ValueError("unknown_timezone") from exc


class WorkflowDraft(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)
    schedule: Schedule | None = None

    @field_validator("name")
    @classmethod
    def named(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("workflow_needs_a_name")
        return value.strip()


class Workflow(WorkflowDraft):
    id: str
    created_at: datetime
    updated_at: datetime
    next_run_at: datetime | None = None


class Run(BaseModel):
    """One time a workflow ran. The steps are copied, so changing the workflow does not
    change what an earlier run says it did."""

    id: str
    workflow_id: str
    name: str
    steps: list[Step]
    trigger: Trigger
    status: RunStatus
    #: The step being done, or the one it stopped at.
    step: int = 0
    #: What the current step started: ``generation:ID`` or ``session:ID``.
    working: str | None = None
    #: Why it waits or why it failed, in words for the person.
    message: str | None = None
    #: How often this step was tried again after it failed.
    attempt: int = 0
    chat_id: int | None = None
    #: The last thing Neo answered in this run, so that it can be read where the run is shown.
    answer: str | None = None
    #: Where the person is, for "today".
    timezone: str = "UTC"
    created_at: datetime
    completed_at: datetime | None = None
